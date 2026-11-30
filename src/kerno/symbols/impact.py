"""``kerno impact <file_or_symbol>``: who depends on this, which lines mention it, which tests to run. Static only; nothing is imported or executed.

Imports are cached per file (``file_imports``, keyed by mtime and size). Resolution is best effort and conservative: an import that cannot be mapped to a
file of this repository is ignored, and dynamic imports are invisible. Treat the result as a lower bound.
"""

from __future__ import annotations

import ast
import json
import os
import re
import sys
import time
from typing import Dict, List, Optional

from kerno import db, project
from kerno.shield import redactor
from kerno.symbols import indexer

MAX_FILES = 4000
_JS_IMPORT = re.compile(r"""(?:\bimport\s+(?:[\w*${}\s,]+?\sfrom\s+)?|\bexport\s+[\w*${}\s,]+?\sfrom\s+|\brequire\s*\(\s*|\bimport\s*\(\s*)['"]([^'"\n]+)['"]""")
_GO_BLOCK = re.compile(r"^import\s*\((.*?)^\)", re.MULTILINE | re.DOTALL)
_GO_SINGLE = re.compile(r'^import\s+(?:[\w.]+\s+)?"([^"]+)"', re.MULTILINE)
_RUST_USE = re.compile(r"^\s*(?:pub\s+)?use\s+((?:crate|super|self)(?:::\w+)+)", re.MULTILINE)
_RUST_MOD = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?mod\s+(\w+)\s*;", re.MULTILINE)
_JS_TRY = ("", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", "/index.ts", "/index.tsx", "/index.js")


def is_test(rel: str) -> bool:
    low = "/" + rel.lower()
    base = low.rsplit("/", 1)[-1]
    return ("/tests/" in low or "/test/" in low or "/__tests__/" in low or base.startswith("test_") or base.endswith(("_test.py", "_test.go", "_test.rs"))
            or ".test." in base or ".spec." in base)


def extract(lang: str, source: str) -> List[str]:
    """Raw import specifications. Python: ``module`` or ``.relative`` / ``module:name``."""
    if lang == "py":
        out = []
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Import):
                out += [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = "." * node.level + (node.module or "")
                out.append(base)
                out += ["%s:%s" % (base, alias.name) for alias in node.names if alias.name != "*"]
        return out
    if lang == "js":
        return _JS_IMPORT.findall(source)
    if lang == "go":
        found = _GO_SINGLE.findall(source)
        for block in _GO_BLOCK.findall(source):
            found += re.findall(r'"([^"]+)"', block)
        return found
    return _RUST_USE.findall(source) + ["mod:" + name for name in _RUST_MOD.findall(source)]


def _load_imports(repo_id: str, root: str, path=None) -> Dict[str, list]:
    conn = db.connect(path)
    try:
        known = {r[0]: (r[1], r[2], r[3]) for r in conn.execute("SELECT rel_path, mtime_ns, file_size, imports_json FROM file_imports WHERE repo_id=?", (repo_id,))}
        result, fresh = {}, []
        for count, (rel, absolute) in enumerate(indexer.iter_source_files(root)):
            if count >= MAX_FILES:
                break
            try:
                info = os.stat(absolute)
            except OSError:
                continue
            cached = known.get(rel)
            if cached and cached[0] == info.st_mtime_ns and cached[1] == info.st_size:
                result[rel] = json.loads(cached[2])
                continue
            imports = []
            if info.st_size <= indexer.MAX_FILE_BYTES:
                try:
                    with open(absolute, "r", encoding="utf-8", errors="replace") as fh:
                        source = fh.read()
                    imports = [] if indexer.looks_minified(source) else extract(indexer.lang_of(rel), source)
                except (OSError, SyntaxError, ValueError, RecursionError, MemoryError):
                    imports = []
            result[rel] = imports
            fresh.append((repo_id, rel, info.st_mtime_ns, info.st_size, json.dumps(imports[:300])))
        gone = [(repo_id, rel) for rel in set(known) - set(result)]
        if fresh or gone:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.executemany("INSERT OR REPLACE INTO file_imports(repo_id, rel_path, mtime_ns, file_size, imports_json) VALUES (?,?,?,?,?)", fresh)
                conn.executemany("DELETE FROM file_imports WHERE repo_id=? AND rel_path=?", gone)
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
    finally:
        conn.close()
    return result


def _py_modules(files) -> Dict[str, str]:
    """Dotted module name -> file, with and without a leading ``src/`` or ``lib/``."""
    out = {}
    for rel in files:
        if not rel.endswith(".py"):
            continue
        parts = rel[:-3].split("/")
        if parts[-1] == "__init__":
            parts = parts[:-1]
        for start in range(len(parts)):
            if start == 0 or parts[start - 1] in ("src", "lib"):
                out.setdefault(".".join(parts[start:]), rel)
    return out


def _resolve(rel: str, spec: str, files: set, modules: Dict[str, str], by_dir: Dict[str, list], go_module: str) -> List[str]:
    folder = rel.rsplit("/", 1)[0] if "/" in rel else ""
    if rel.endswith(".py"):
        base, _, name = spec.partition(":")
        level = len(base) - len(base.lstrip("."))
        if level:
            parts = folder.split("/") if folder else []
            parts = parts[:len(parts) - (level - 1)] if level > 1 else parts
            base = ".".join(parts + ([base[level:]] if base[level:] else []))
        candidates = ([base + "." + name] if name else []) + ([base] if not name else [])
        found = [modules[c] for c in candidates if c in modules]
        if not found and name and base in modules:
            found = [modules[base]]
        if not found and folder and not level:                      # a sibling imported by bare name (scripts, test helpers)
            sibling = "%s/%s.py" % (folder, base.replace(".", "/"))
            found = [sibling] if sibling in files else []
        return found
    if rel.endswith(indexer.JS_EXT):
        if not spec.startswith("."):
            return []
        target = os.path.normpath(os.path.join(folder, spec)).replace("\\", "/")
        stem = target.rsplit(".", 1)[0] if target.endswith((".js", ".jsx", ".mjs")) else None
        for candidate in [target + e for e in _JS_TRY] + ([stem + e for e in _JS_TRY] if stem else []):
            if candidate in files:
                return [candidate]
        return []
    if rel.endswith(".go"):
        if go_module and (spec == go_module or spec.startswith(go_module + "/")):
            return [f for f in by_dir.get(spec[len(go_module):].lstrip("/"), []) if f.endswith(".go")]
        return []
    if spec.startswith("mod:"):
        name = spec[4:]
        stem = rel.rsplit("/", 1)[-1][:-3]
        base = folder if stem in ("mod", "lib", "main") else (folder + "/" + stem).lstrip("/")
        return [c for c in ((base + "/" + name + ".rs").lstrip("/"), (base + "/" + name + "/mod.rs").lstrip("/")) if c in files]
    parts = spec.split("::")
    crate_src = rel.split("src/", 1)[0] + "src" if "src/" in rel else folder
    base = crate_src if parts[0] == "crate" else folder if parts[0] == "self" else (folder.rsplit("/", 1)[0] if "/" in folder else "")
    rest = parts[1:]
    while rest:                                                       # the last segments may name items inside a module file
        for candidate in ((base + "/" + "/".join(rest) + ".rs").lstrip("/"), (base + "/" + "/".join(rest) + "/mod.rs").lstrip("/")):
            if candidate in files:
                return [candidate]
        rest = rest[:-1]
    return []


def graph(repo_id: str, root: str, path=None) -> Dict[str, set]:
    """file -> the files that import it."""
    imports = _load_imports(repo_id, root, path)
    files = set(imports)
    modules = _py_modules(files)
    by_dir: Dict[str, list] = {}
    for rel in files:
        by_dir.setdefault(rel.rsplit("/", 1)[0] if "/" in rel else "", []).append(rel)
    go_module = ""
    try:
        with open(os.path.join(root, "go.mod"), encoding="utf-8", errors="replace") as fh:
            match = re.search(r"^module\s+(\S+)", fh.read(), re.MULTILINE)
        go_module = match.group(1) if match else ""
    except OSError:
        go_module = ""
    reverse: Dict[str, set] = {rel: set() for rel in files}
    for rel, specs in imports.items():
        for spec in specs:
            for target in _resolve(rel, spec, files, modules, by_dir, go_module):
                if target != rel:
                    reverse[target].add(rel)
    for folder, members in by_dir.items():                            # a Go test sees its package without importing it
        sources = [f for f in members if f.endswith(".go") and not f.endswith("_test.go")]
        for test in (f for f in members if f.endswith("_test.go")):
            for source in sources:
                reverse[source].add(test)
    return reverse


def _walk(reverse: Dict[str, set], start: List[str], depth: int) -> Dict[str, int]:
    seen, frontier = {f: 0 for f in start}, list(start)
    for level in range(1, depth + 1):
        following = []
        for node in frontier:
            for user in sorted(reverse.get(node, ())):
                if user not in seen:
                    seen[user] = level
                    following.append(user)
        frontier = following
        if not frontier:
            break
    return seen


def _references(root: str, files: List[str], names: List[str], limit: int) -> List[str]:
    pattern = re.compile(r"(?<![\w$])(?:%s)(?![\w$])" % "|".join(re.escape(n) for n in names))
    out: List[str] = []
    for rel in files:
        try:
            with open(os.path.join(root, rel), "r", encoding="utf-8", errors="replace") as fh:
                hits = 0
                for number, line in enumerate(fh, 1):
                    if pattern.search(line):
                        out.append("%s:%d  %s" % (rel, number, redactor.redact(line.strip())[:110]))
                        hits += 1
                        if hits == 3 or len(out) >= limit:
                            break
        except OSError:
            continue
        if len(out) >= limit:
            break
    return out


def analyze(targets: List[str], depth: int = 2, cwd: Optional[str] = None, path=None, max_references: int = 20) -> dict:
    """``targets``: repository files and/or symbol names."""
    started = time.perf_counter()
    owner = project.resolve(cwd)
    root = owner.root if owner.in_git else os.path.realpath(cwd or os.getcwd())
    reverse = graph(owner.repo_id, root, path)
    known = {os.path.normcase(f): f for f in reverse}
    files, symbols, unknown = [], [], []
    for target in targets:
        absolute = target if os.path.isabs(target) else os.path.join(cwd or os.getcwd(), target)
        candidates = [target.replace("\\", "/")]
        if os.path.exists(absolute):
            candidates.insert(0, os.path.relpath(os.path.realpath(absolute), os.path.realpath(root)).replace("\\", "/"))
        match = next((known[os.path.normcase(c)] for c in candidates if os.path.normcase(c) in known), None)
        if match:
            files.append(match)
            continue
        indexer.scan(owner.repo_id, root, "", path)
        conn = db.connect(path)
        try:
            found = [r[0] for r in conn.execute("SELECT DISTINCT rel_path FROM repo_symbols WHERE repo_id=? AND name=? ORDER BY rel_path LIMIT 10", (owner.repo_id, target))]
        finally:
            conn.close()
        if found:
            symbols.append(target)
            files += found
        else:
            unknown.append(target)
    files = list(dict.fromkeys(files))
    reach = _walk(reverse, files, depth)
    dependents = sorted((f for f, level in reach.items() if level), key=lambda f: (reach[f], f))
    everything = _walk(reverse, files, 25)                            # tests may sit several imports away
    stems = {f.rsplit("/", 1)[-1].rsplit(".", 1)[0] for f in files} - {"__init__", "index", "mod", "lib", "main"}
    named = [f for f in reverse if is_test(f) and any(f.rsplit("/", 1)[-1].startswith(("test_%s." % s, "%s_test." % s, "%s.test." % s, "%s.spec." % s)) for s in stems)]
    tests = sorted(set([f for f in everything if is_test(f)] + named), key=lambda f: (everything.get(f, 99), f))
    names = symbols or sorted(stems)
    references = _references(root, [f for f in dependents if f in reverse], names, max_references) if names else []
    return {"targets": files, "symbols": symbols, "unknown": unknown, "root": root,
            "blast_radius": [{"file": f, "depth": reach[f]} for f in dependents], "references": references, "affected_tests": tests,
            "ms": round((time.perf_counter() - started) * 1000, 1)}


def render(report: dict, limit: int = 3000) -> str:
    if not report["targets"]:
        return "kerno impact: %s is not a source file or symbol of this repository." % ", ".join(report["unknown"] or ["that"])
    lines = ["kerno impact | %s | %d dependent file(s), %d test file(s) | %.0f ms" % (
        ", ".join(report["targets"][:4]), len(report["blast_radius"]), len(report["affected_tests"]), report["ms"])]
    for item in report["blast_radius"][:25]:
        lines.append("  depth %d  %s" % (item["depth"], item["file"]))
    if not report["blast_radius"]:
        lines.append("  no file of this repository imports it (dynamic imports are not visible)")
    if report["references"]:
        lines.append("references:")
        lines += ["  " + r for r in report["references"]]
    lines.append("affected tests: " + (", ".join(report["affected_tests"][:15]) or "none found: add one before changing behaviour"))
    if report["unknown"]:
        lines.append("unknown: " + ", ".join(report["unknown"]))
    text = "\n".join(lines)
    return text if len(text) <= limit else text[:limit - 20].rstrip() + "\n[... capped ...]"


def main(argv) -> int:
    import argparse
    from kerno import platform_io
    platform_io.setup_utf8()
    parser = argparse.ArgumentParser(prog="kerno impact")
    parser.add_argument("target", nargs="+")
    parser.add_argument("--depth", type=int, default=2)
    parser.add_argument("--json", action="store_true")
    ns = parser.parse_args(argv)
    report = analyze(ns.target, min(max(ns.depth, 1), 6))
    if ns.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(render(report), file=sys.stdout)
    return 0 if report["targets"] else 1
