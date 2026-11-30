"""``kerno impact <file_or_symbol>``: who depends on this, which lines mention it, which tests to run. Static only; nothing is imported or executed.

Imports are cached per file (``file_imports``, keyed by mtime and size) and the resolved edges are persisted (``import_edges``): a call with nothing
changed opens no source file. Resolution is best effort and conservative: an import that cannot be mapped to a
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
from kerno.symbols import indexer, refs

MAX_FILES = 12000
GRAPH_VERSION = "v3"        # bump when what is cached per file changes: everything is then re-read once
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


def extract(lang: str, source: str, tree=None) -> List[str]:
    """Raw import specifications. Python: ``module`` or ``.relative`` / ``module:name``."""
    if lang == "py":
        out = []
        for node in ast.walk(tree if tree is not None else ast.parse(source)):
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


def snapshot(root: str) -> Dict[str, tuple]:
    """rel path -> (mtime_ns, size) of every source file. ``os.scandir`` carries the stats on Windows, so nothing is stat'ed twice; junctions,
    symlinks and the usual build folders are skipped."""
    found: Dict[str, tuple] = {}
    stack = [(root, "")]
    while stack and len(found) < MAX_FILES:
        folder, prefix = stack.pop()
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    name = entry.name
                    if entry.is_dir(follow_symlinks=False):
                        if name in indexer.EXCLUDE_DIRS or name.endswith(".egg-info"):
                            continue
                        if os.name == "nt" and getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0) & 0x400:
                            continue                                   # junction: it can loop back into the tree
                        stack.append((entry.path, prefix + name + "/"))
                    elif (indexer.lang_of(name) or name.endswith(refs.ASSET_EXT)) and not name.endswith(".d.ts") and not entry.is_symlink():
                        info = entry.stat()
                        found[prefix + name] = (info.st_mtime_ns, info.st_size)
        except OSError:
            continue
    return found


def _parse(root: str, rel: str, size: int) -> list:
    lang = indexer.lang_of(rel)
    if size > indexer.MAX_FILE_BYTES or not (lang or rel.endswith(refs.SOURCE_ONLY)):
        return []
    try:
        with open(os.path.join(root, rel), "r", encoding="utf-8", errors="replace") as fh:
            source = fh.read()
        if indexer.looks_minified(source):
            return []
        tree = ast.parse(source) if lang == "py" else None
        found = extract(lang, source, tree)[:300] if lang else []
        return found + refs.reference_specs(rel, source, tree)
    except (OSError, SyntaxError, ValueError, RecursionError, MemoryError):
        return []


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


def _edges_for(sources, imports: Dict[str, list], files: set, root: str) -> list:
    """(importer, imported) pairs for the files in ``sources``; ``files`` is the whole repository."""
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
    edges = []
    by_name = refs.basenames(files)
    for rel in sources:
        for spec in imports.get(rel, ()):
            if spec.startswith("ref:"):
                edges += [(rel, target, "ref") for target in refs.resolve(rel, spec[4:], files, by_name)]
            elif indexer.lang_of(rel):
                edges += [(rel, target, "import") for target in _resolve(rel, spec, files, modules, by_dir, go_module) if target != rel]
        if rel.endswith("_test.go"):                                   # a Go test sees its package without importing it
            folder = rel.rsplit("/", 1)[0] if "/" in rel else ""
            edges += [(rel, t, "import") for t in by_dir.get(folder, []) if t.endswith(".go") and not t.endswith("_test.go")]
    return edges


def refresh(repo_id: str, root: str, path=None) -> dict:
    """Bring the cached imports and edges up to date. Only new or changed files are opened. Returns {files, parsed, removed, rebuilt}."""
    current = snapshot(root)
    conn = db.connect(path)
    try:
        cached = {r[0]: (r[1], r[2]) for r in conn.execute("SELECT rel_path, mtime_ns, file_size FROM file_imports WHERE repo_id=?", (repo_id,))}
        changed = [rel for rel, stamp in current.items() if cached.get(rel) != stamp]
        removed = [rel for rel in cached if rel not in current]
        built = conn.execute("SELECT 1 FROM import_edges WHERE repo_id=? AND source='' AND target=? LIMIT 1", (repo_id, GRAPH_VERSION)).fetchone() is not None
        if not built:
            cached, changed_all = {}, list(current)          # written by an older version: read everything once
            changed = changed_all
        result = {"files": len(current), "parsed": len(changed), "removed": len(removed), "rebuilt": False}
        if not changed and not removed and built:
            return result
        fresh = {rel: _parse(root, rel, current[rel][1]) for rel in changed}
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.executemany("INSERT OR REPLACE INTO file_imports(repo_id, rel_path, mtime_ns, file_size, imports_json) VALUES (?,?,?,?,?)",
                             [(repo_id, rel, current[rel][0], current[rel][1], json.dumps(fresh[rel])) for rel in changed])
            conn.executemany("DELETE FROM file_imports WHERE repo_id=? AND rel_path=?", [(repo_id, rel) for rel in removed])
            files = set(current)
            if not built or removed or any(rel not in cached for rel in changed):
                # the set of files changed: what an unchanged file's import resolves to may have changed too (no file is reopened for this)
                imports = {r[0]: json.loads(r[1]) for r in conn.execute("SELECT rel_path, imports_json FROM file_imports WHERE repo_id=?", (repo_id,))}
                conn.execute("DELETE FROM import_edges WHERE repo_id=?", (repo_id,))
                edges = _edges_for(files, imports, files, root) + [("", GRAPH_VERSION, "marker")]
                result["rebuilt"] = True
            else:
                conn.executemany("DELETE FROM import_edges WHERE repo_id=? AND source=?", [(repo_id, rel) for rel in changed])
                edges = _edges_for(changed, fresh, files, root)
            conn.executemany("INSERT INTO import_edges(repo_id, source, target, kind) VALUES (?,?,?,?)", [(repo_id, s, t, k) for s, t, k in set(edges)])
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        return result
    finally:
        conn.close()


def graph(repo_id: str, root: str, path=None, named: Optional[dict] = None) -> Dict[str, set]:
    """file -> the files that import it. ``named`` (if given) is filled with file -> files that name it in a string."""
    refresh(repo_id, root, path)
    conn = db.connect(path)
    try:
        reverse: Dict[str, set] = {r[0]: set() for r in conn.execute("SELECT rel_path FROM file_imports WHERE repo_id=?", (repo_id,))}
        for target, source, kind in conn.execute("SELECT target, source, kind FROM import_edges WHERE repo_id=? AND source<>''", (repo_id,)):
            if kind == "ref":
                reverse.setdefault(target, set())
                if named is not None:
                    named.setdefault(target, set()).add(source)
            else:
                reverse.setdefault(target, set()).add(source)
    finally:
        conn.close()
    return reverse


def is_warm(repo_id: str, path=None) -> bool:
    conn = db.connect(path)
    try:
        return conn.execute("SELECT 1 FROM import_edges WHERE repo_id=? AND source='' AND target=? LIMIT 1", (repo_id, GRAPH_VERSION)).fetchone() is not None
    finally:
        conn.close()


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
    named: dict = {}
    reverse = graph(owner.repo_id, root, path, named)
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
        if os.path.isfile(absolute) and not candidates[0].startswith(".."):
            files.append(candidates[0])              # not parsed (a document, say): declared rules may still link tests to it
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
    mentions = sorted({source for f in files for source in named.get(f, ())} - set(files))      # one hop, never chained
    reach = _walk(reverse, files, depth)
    for source, level in _walk(reverse, mentions, depth - 1).items():
        reach.setdefault(source, level + 1)
    dependents = sorted((f for f, level in reach.items() if level), key=lambda f: (reach[f], f))
    everything = _walk(reverse, files, 25)                            # tests may sit several imports away
    for source, level in _walk(reverse, mentions, 24).items():
        everything.setdefault(source, level + 1)
    stems = {f.rsplit("/", 1)[-1].rsplit(".", 1)[0] for f in files} - {"__init__", "index", "mod", "lib", "main"}
    named = [f for f in reverse if is_test(f) and any(f.rsplit("/", 1)[-1].startswith(("test_%s." % s, "%s_test." % s, "%s.test." % s, "%s.spec." % s)) for s in stems)]
    rules, warning = refs.declared(root)
    mapped = []
    if rules:
        from kerno.audit import _pattern_regex
        mapped = refs.declared_tests(rules, list(everything) + files, list(reverse), _pattern_regex)
    tests = sorted(set([f for f in everything if is_test(f)] + named + mapped), key=lambda f: (everything.get(f, 99), f))
    names = symbols or sorted(stems)
    references = _references(root, [f for f in dependents if f in reverse], names, max_references) if names else []
    return {"targets": files, "symbols": symbols, "unknown": unknown, "root": root,
            "blast_radius": [{"file": f, "depth": reach[f]} for f in dependents], "references": references, "affected_tests": tests,
            "warnings": [warning] if warning else [],
            "ms": round((time.perf_counter() - started) * 1000, 1)}


def render(report: dict, limit: int = 3000) -> str:
    if not report["targets"]:
        return "kerno impact: %s is not a file or symbol of this repository." % ", ".join(report["unknown"] or ["that"])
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
    lines += ["warning: " + w for w in report.get("warnings", [])]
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
