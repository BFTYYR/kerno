"""Wiring audit (``ast`` only): code that nothing reaches is not done.

For a Kerno checkout: every module of the package is imported by another one (or is a declared entry point), every command and rule file is
registered, and every CLI branch calls something that exists. For any Python repository (``verify --wiring``): every changed or new module is imported
by some module or test, unless it is an entry point.
"""

from __future__ import annotations

import ast
import os
from typing import Dict, List, Optional

from kerno.verify import scanner

ENTRY_MODULES = ("kerno", "kerno.__main__", "kerno.hooks.entry")
_ENTRY_NAMES = ("__init__.py", "__main__.py", "setup.py", "conftest.py", "manage.py", "main.py", "app.py", "wsgi.py", "asgi.py")


def is_kerno_checkout(root: str) -> bool:
    return os.path.isfile(os.path.join(root, "src", "kerno", "installer.py")) and os.path.isfile(os.path.join(root, "src", "kerno", "__main__.py"))


def _parse(path: str) -> Optional[ast.AST]:
    text = scanner._read_text(path, scanner.AST_MAX_BYTES * 4)
    if text is None:
        return None
    try:
        return ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None


def _imports(tree, module: str, is_package: bool) -> set:
    """Absolute module names this tree imports; ``importlib.import_module("pkg." + x)`` marks the whole package ``pkg.*`` as reachable."""
    out = set()
    parts = module.split(".")
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                anchor = parts if is_package else parts[:-1]
                anchor = anchor[:len(anchor) - (node.level - 1)]
                base = ".".join(anchor + ([base] if base else []))
            out.add(base)
            out |= {base + "." + a.name for a in node.names}
        elif isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")) == "import_module" and node.args:
            first = node.args[0]
            literal = first.left if isinstance(first, ast.BinOp) else first
            if isinstance(literal, ast.Constant) and isinstance(literal.value, str):
                out.add(literal.value + "*" if literal.value.endswith(".") else literal.value)
    return out


def _package_modules(source: str) -> Dict[str, str]:
    found = {}
    for current, dirs, files in os.walk(os.path.join(source, "kerno")):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for name in files:
            if name.endswith(".py"):
                path = os.path.join(current, name)
                parts = os.path.relpath(path, source).replace("\\", "/")[:-3].split("/")
                found[".".join(parts[:-1] if parts[-1] == "__init__" else parts)] = path
    return found


def audit_kerno(root: str) -> List[scanner.Finding]:
    source = os.path.join(root, "src")
    modules = _package_modules(source)
    rel = {m: os.path.relpath(p, root).replace("\\", "/") for m, p in modules.items()}
    reached: set = set()
    trees = {}
    for module, path in modules.items():
        tree = _parse(path)
        if tree is None:
            continue
        trees[module] = tree
        reached |= {i for i in _imports(tree, module, path.endswith("__init__.py")) if i != module}
    found: List[scanner.Finding] = []
    for module in sorted(modules):
        wild = any(i.endswith(".*") and module.startswith(i[:-1]) for i in reached)
        if module not in reached and module not in ENTRY_MODULES and not wild:
            found.append(scanner.Finding("FAIL", rel[module], 1, "orphan-module", "nothing in the package imports %s" % module))
    found += _audit_assets(source, trees)
    found += _audit_cli(trees, modules, rel)
    return found


def _literal_tuple(tree, target: str) -> List[str]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == target for t in node.targets):
            return [c.value for c in ast.walk(node.value) if isinstance(c, ast.Constant) and isinstance(c.value, str)]
    return []


def _audit_assets(source: str, trees) -> List[scanner.Finding]:
    found: List[scanner.Finding] = []
    for folder, registry, variable, pattern in (("commands", "kerno.installer", "COMMAND_FILES", "kerno-%s.md"), ("rules", "kerno.rules", "NAMES", "%s.md")):
        directory = os.path.join(source, "kerno", folder)
        present = {n for n in os.listdir(directory) if n.endswith(".md")} if os.path.isdir(directory) else set()
        names = _literal_tuple(trees[registry], variable) if registry in trees else []
        declared = {pattern % n for n in names if n != pattern and not n.endswith(".md")}
        for missing in sorted(declared - present):
            found.append(scanner.Finding("FAIL", "src/kerno/%s/%s" % (folder, missing), 1, "missing-asset", "registered in %s but the file is missing" % variable))
        for extra in sorted(present - declared):
            found.append(scanner.Finding("FAIL", "src/kerno/%s/%s" % (folder, extra), 1, "unregistered-asset", "not registered in %s: it is never installed" % variable))
    commands = os.path.join(source, "kerno", "commands")
    bodies = ""
    for name in sorted(os.listdir(commands)) if os.path.isdir(commands) else []:
        with open(os.path.join(commands, name), encoding="utf-8", errors="replace") as handle:
            bodies += handle.read()
    for card in _literal_tuple(trees["kerno.rules"], "NAMES") if bodies and "kerno.rules" in trees else []:
        if "rules show %s" % card not in bodies:
            found.append(scanner.Finding("FAIL", "src/kerno/rules/%s.md" % card, 1, "dead-rule-card", "no slash command points to this card"))
    return found


def _defined(tree) -> set:
    return {n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}


def _audit_cli(trees, modules, rel) -> List[scanner.Finding]:
    """Every ``from kerno.x import y`` + ``y.func(...)`` in ``__main__`` must name a function that exists."""
    main = trees.get("kerno.__main__")
    if main is None:
        return []
    found: List[scanner.Finding] = []
    for function in [n for n in ast.walk(main) if isinstance(n, ast.FunctionDef)]:
        bound = {}
        for node in ast.walk(function):
            if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("kerno"):
                for alias in node.names:
                    full = node.module + "." + alias.name
                    if full in modules:
                        bound[alias.asname or alias.name] = full
        for node in ast.walk(function):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) and node.func.value.id in bound:
                target = bound[node.func.value.id]
                if target in trees and node.func.attr not in _defined(trees[target]):
                    found.append(scanner.Finding("FAIL", rel["kerno.__main__"], node.lineno, "unwired-command", "%s has no function %s" % (target, node.func.attr)))
    return found


def audit_changed(root: str, files: List[str]) -> List[scanner.Finding]:
    """For any Python repository: a changed or new module nobody imports (and that is not an entry point or a test) is an orphan."""
    from kerno.symbols import impact
    candidates = []
    for rel in files:
        base = rel.rsplit("/", 1)[-1]
        if not rel.endswith(".py") or base in _ENTRY_NAMES or impact.is_test(rel) or "/migrations/" in "/" + rel:
            continue
        text = scanner._read_text(os.path.join(root, rel), scanner.AST_MAX_BYTES)
        if text is None or "__main__" in text:
            continue
        candidates.append(rel)
    if not candidates:
        return []
    from kerno import project
    reverse = impact.graph(project.resolve(root).repo_id, root)
    return [scanner.Finding("FAIL", rel, 1, "orphan-module", "no module or test imports it") for rel in candidates if rel in reverse and not reverse[rel]]
