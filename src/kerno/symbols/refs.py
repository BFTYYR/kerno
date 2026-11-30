"""Layers A and B of the impact graph: what imports cannot show.

A. Automatic: string constants that name a file of THIS repository (a script run with ``subprocess``, a template, a schema, a config), including paths
   assembled with ``os.path.join`` or ``/``. Nothing is executed; a string that matches no real file produces no edge.
B. Declared: ``.kerno/impact.json``: ``{"rules": [{"watch": "templates/**/*.html", "tests": ["tests/test_ui*.py"]}]}``. A broken file warns and is ignored.
"""

from __future__ import annotations

import ast
import json
import os
import re
from typing import Dict, List, Optional

TARGET_EXT = (".py", ".js", ".ts", ".mjs", ".cjs", ".json", ".html", ".css", ".sql", ".yml", ".yaml", ".toml", ".sh", ".ps1")
ASSET_EXT = (".json", ".html", ".css", ".sql", ".yml", ".yaml", ".toml", ".sh", ".ps1")
SOURCE_ONLY = (".sh", ".ps1")
# a bare name this common identifies nothing
COMMON = frozenset({"__init__.py", "__main__.py", "main.py", "app.py", "index.js", "index.html", "settings.json", "package.json", "config.json", "data.json",
                    "setup.py", "conftest.py", "utils.py", "test.py"})
_QUOTED = re.compile(r"""['"]([\w@./\\\-]{3,200}\.(?:py|jsx?|tsx?|mjs|cjs|json|html|css|sql|ya?ml|toml|sh|ps1))['"]""")
_SHELL_WORD = re.compile(r"""(?<![\w./\-])([\w./\-]+/[\w.\-]+\.(?:py|js|json|sh|ps1|sql|toml))(?![\w])""")
MAX_REFS = 120


def _is_candidate(text) -> bool:
    return isinstance(text, str) and 3 <= len(text) <= 200 and "\n" not in text and text.lower().endswith(TARGET_EXT)


def _joined(parts) -> str:
    """The trailing run of string constants of a path being assembled: ``join(ROOT, "benchmarks", "x.py")`` -> ``benchmarks/x.py``."""
    tail: List[str] = []
    for node in reversed(parts):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            tail.insert(0, node.value)
        else:
            break
    return "/".join(tail)


def _slash_parts(node) -> list:
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        return _slash_parts(node.left) + [node.right]
    return [node]


def python_refs(tree) -> List[str]:
    found: List[str] = []
    for node in ast.walk(tree):
        value = None
        if isinstance(node, ast.Constant):
            value = node.value
        elif isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")) in ("join", "joinpath") and node.args:
            value = _joined(node.args)
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            value = _joined(_slash_parts(node))
        if _is_candidate(value):
            found.append(value)
    return list(dict.fromkeys(found))[:MAX_REFS]


def text_refs(source: str, shell: bool = False) -> List[str]:
    found = _QUOTED.findall(source) + (_SHELL_WORD.findall(source) if shell else [])
    return list(dict.fromkeys(found))[:MAX_REFS]


def basenames(files) -> Dict[str, List[str]]:
    out: Dict[str, List[str]] = {}
    for rel in files:
        out.setdefault(rel.rsplit("/", 1)[-1], []).append(rel)
    return out


def resolve(source: str, ref: str, files: set, by_name: Dict[str, List[str]]) -> List[str]:
    """The one repository file ``ref`` names, or nothing: ambiguity produces no edge."""
    text = ref.replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    text = text.lstrip("/")
    folder = source.rsplit("/", 1)[0] + "/" if "/" in source else ""
    for candidate in (text, folder + text):
        if candidate in files:
            return [candidate] if candidate != source else []
    name = text.rsplit("/", 1)[-1]
    matches = [f for f in by_name.get(name, ()) if "/" not in text or f.endswith("/" + text)]
    if len(matches) == 1 and (("/" in text) or name not in COMMON) and matches[0] != source:
        return matches
    return []


def declared(root: str) -> tuple:
    """(rules, warning). Rules are (watch pattern, [test patterns])."""
    path = os.path.join(root, ".kerno", "impact.json")
    if not os.path.isfile(path):
        return [], ""
    try:
        with open(path, encoding="utf-8-sig") as fh:
            data = json.load(fh)
        rules = [(str(r["watch"]), [str(t) for t in r["tests"]]) for r in data["rules"]]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return [], ".kerno/impact.json is ignored (%s)" % type(exc).__name__
    return rules, ""


def declared_tests(rules, targets: List[str], files, pattern_regex) -> List[str]:
    found: List[str] = []
    for watch, tests in rules:
        watcher = pattern_regex(watch)
        if watcher is None or not any(watcher.match(t) for t in targets):
            continue
        for wanted in tests:
            matcher = pattern_regex(wanted)
            found += [f for f in files if matcher is not None and matcher.match(f)]
    return sorted(set(found))


def reference_specs(rel: str, source: str, tree: Optional[object] = None) -> List[str]:
    if rel.endswith(".py") and tree is not None:
        return ["ref:" + r for r in python_refs(tree)]
    return ["ref:" + r for r in text_refs(source, rel.endswith(SOURCE_ONLY))]
