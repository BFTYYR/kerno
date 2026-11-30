"""Incremental symbol indexer. Zero execution: Python goes through ``ast.parse`` (the code is never imported or run), JS/TS through light regexes.

* Files over ``MAX_FILE_BYTES`` (256 KB) are recorded as skipped and never read into the parser.
* ``.git``, ``node_modules``, virtualenvs, caches, build output and ``.claude`` (Claude Code's own worktrees live inside the repo) are never walked.
* A file is re-read only when its ``mtime_ns`` or size changed; vanished files are dropped. Everything is keyed by ``repo_id``.
"""

from __future__ import annotations

import ast
import os
import re
from typing import Dict, List, Optional, Tuple

from kerno import db

MAX_FILE_BYTES = 256 * 1024
MAX_FILES = 20000
MINIFIED_AVG = 400          # average length of the first 20 lines above this = a bundle, not source anyone reads
EXCLUDE_DIRS = frozenset({".git", ".hg", ".svn", "node_modules", ".venv", "venv", "env", "__pycache__", "dist", "build", "target", ".tox", ".mypy_cache", ".ruff_cache",
                          ".pytest_cache", "site-packages", ".next", ".nuxt", "coverage", ".idea", ".vscode", ".claude", ".eggs"})
PY_EXT = (".py",)
JS_EXT = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs")
GO_EXT = (".go",)
RUST_EXT = (".rs",)

_JS_FUNC = re.compile(r"^[ \t]*(?:export\s+(?:default\s+)?)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)\s*(?:<[^>]*>)?\s*\(([^)]*)\)", re.MULTILINE)
_JS_CLASS = re.compile(r"^[ \t]*(?:export\s+(?:default\s+)?)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)(?:\s+extends\s+([\w$.]+))?", re.MULTILINE)
_JS_ARROW = re.compile(r"^[ \t]*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::[^=\n]+)?=\s*(?:async\s*)?(?:\(([^)]*)\)|[A-Za-z_$][\w$]*)\s*(?::[^=\n]+)?=>", re.MULTILINE)


def lang_of(name: str) -> str:
    if name.endswith(PY_EXT):
        return "py"
    if name.endswith(JS_EXT):
        return "js"
    if name.endswith(GO_EXT):
        return "go"
    if name.endswith(RUST_EXT):
        return "rs"
    return ""


def is_link(path: str) -> bool:
    """A symlink, or a Windows junction / reparse point (``os.walk(followlinks=False)`` alone walks into junctions before Python 3.12)."""
    try:
        info = os.lstat(path)
    except OSError:
        return True
    return os.path.islink(path) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def looks_minified(text: str) -> bool:
    head = text.split("\n", 20)[:20]
    return bool(head) and sum(len(line) for line in head) / len(head) > MINIFIED_AVG


def iter_source_files(root: str):
    """Yield (relative posix path, absolute path) for source files, pruning excluded directories in place."""
    count = 0
    for current, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in EXCLUDE_DIRS and not d.endswith(".egg-info") and not is_link(os.path.join(current, d)))
        for name in sorted(files):
            if not lang_of(name) or name.endswith(".d.ts"):
                continue
            absolute = os.path.join(current, name)
            yield os.path.relpath(absolute, root).replace(os.sep, "/"), absolute
            count += 1
            if count >= MAX_FILES:
                return


def _signature_py(node) -> str:
    try:
        args = ast.unparse(node.args)
    except Exception:                                      # ast.unparse can fail on exotic nodes: the signature is cosmetic
        args = "..."
    returns = ""
    if getattr(node, "returns", None) is not None:
        try:
            returns = " -> " + ast.unparse(node.returns)
        except Exception:
            returns = ""
    return ("%s(%s)%s" % (node.name, args, returns))[:200]


def _doc_first(node) -> str:
    doc = ast.get_docstring(node) or ""
    return doc.strip().split("\n", 1)[0][:140]


def parse_python(source: str) -> List[Tuple[str, str, str, int, int, str]]:
    """(kind, name, signature, line_start, line_end, doc) for top-level classes/functions and the methods of top-level classes."""
    tree = ast.parse(source)
    out = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            bases = []
            for base in node.bases:
                try:
                    bases.append(ast.unparse(base))
                except Exception:
                    bases.append("?")
            out.append(("class", node.name, ("%s(%s)" % (node.name, ", ".join(bases)))[:200], node.lineno, getattr(node, "end_lineno", node.lineno), _doc_first(node)))
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    sig = _signature_py(sub)
                    out.append(("method", sub.name, node.name + "." + sig, sub.lineno, getattr(sub, "end_lineno", sub.lineno), _doc_first(sub)))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.append(("async_def" if isinstance(node, ast.AsyncFunctionDef) else "def", node.name, _signature_py(node), node.lineno,
                        getattr(node, "end_lineno", node.lineno), _doc_first(node)))
    return out


def _js_block_end(lines: List[str], start: int) -> int:
    """Last line of the brace block that opens at ``start`` (1-based), by counting braces for at most 400 lines; the start line when none is found."""
    depth, seen = 0, False
    for offset, text in enumerate(lines[start - 1:start + 399]):
        for ch in text:
            if ch == "{":
                depth += 1
                seen = True
            elif ch == "}":
                depth -= 1
        if seen and depth <= 0:
            return start + offset
        if offset == 0 and not seen and ";" in text:
            return start
    return start


def _js_doc(lines: List[str], start: int) -> str:
    index = start - 2
    while index >= 0 and not lines[index].strip():
        index -= 1
    if index < 0:
        return ""
    text = lines[index].strip()
    if text.startswith("//"):
        return text[2:].strip()[:140]
    if text.endswith("*/"):
        for back in range(index, max(-1, index - 12), -1):
            body = lines[back].strip().lstrip("/*").strip()
            if body and not body.startswith("@") and body != "*/":
                return body.rstrip("*/").strip()[:140]
    return ""


def parse_js(source: str) -> List[Tuple[str, str, str, int, int, str]]:
    lines = source.split("\n")
    found = {}
    for match in _JS_FUNC.finditer(source):
        found[match.start()] = ("js_func", match.group(1), "function %s(%s)" % (match.group(1), " ".join(match.group(2).split())[:120]), match.start())
    for match in _JS_CLASS.finditer(source):
        extends = " extends " + match.group(2) if match.group(2) else ""
        found[match.start()] = ("js_class", match.group(1), "class %s%s" % (match.group(1), extends), match.start())
    for match in _JS_ARROW.finditer(source):
        found.setdefault(match.start(), ("js_func", match.group(1), "const %s = (%s) =>" % (match.group(1), " ".join((match.group(2) or "").split())[:120]), match.start()))
    out = []
    for offset in sorted(found):
        kind, name, signature, pos = found[offset]
        line = source.count("\n", 0, pos) + 1
        out.append((kind, name, signature[:200], line, _js_block_end(lines, line), _js_doc(lines, line)))
    return out


_GO_FUNC = re.compile(r"^func\s+(?:\(\s*(?:[A-Za-z_]\w*\s+)?\*?\s*([A-Za-z_]\w*)(?:\[[^\]]*\])?\s*\)\s*)?([A-Za-z_]\w*)\s*(?:\[[^\]]*\])?\s*\(([^)]*)")
_GO_TYPE = re.compile(r"^(?:type\s+|\s+)([A-Za-z_]\w*)(?:\[[^\]]*\])?\s+(struct|interface)\b")
_RUST_VIS = r"^\s*(?:pub(?:\s*\([^)]*\))?\s+)?"
_RUST_FN = re.compile(_RUST_VIS + r'(?:(?:default|const|async|unsafe|extern(?:\s+"[^"]*")?)\s+)*fn\s+([A-Za-z_]\w*)\s*(?:<[^()]*>)?\s*\(([^)]*)')
_RUST_TYPE = re.compile(_RUST_VIS + r"(?:unsafe\s+)?(struct|enum|trait|union)\s+([A-Za-z_]\w*)")
_RUST_IMPL = re.compile(r"^\s*(?:unsafe\s+)?impl\b(?:\s*<[^{]*?>)?\s+(?:!?([A-Za-z_][\w:]*)(?:<[^{]*?>)?\s+for\s+)?&?(?:[A-Za-z_]\w*::)*([A-Za-z_]\w*)")


def parse_go(source: str) -> List[Tuple[str, str, str, int, int, str]]:
    lines, out = source.split("\n"), []
    for number, line in enumerate(lines, 1):
        func, kind = _GO_FUNC.match(line), _GO_TYPE.match(line)
        if func:
            receiver, name, args = func.group(1), func.group(2), " ".join(func.group(3).split())[:120]
            signature = "%s.%s(%s)" % (receiver, name, args) if receiver else "%s(%s)" % (name, args)
            out.append(("method" if receiver else "def", name, signature[:200], number, _js_block_end(lines, number), _js_doc(lines, number)))
        elif kind:
            out.append(("class", kind.group(1), "%s %s" % (kind.group(2), kind.group(1)), number, _js_block_end(lines, number), _js_doc(lines, number)))
    return out


def parse_rust(source: str) -> List[Tuple[str, str, str, int, int, str]]:
    lines, out = source.split("\n"), []
    owner, owner_end = "", 0
    for number, line in enumerate(lines, 1):
        func, kind, block = _RUST_FN.match(line), _RUST_TYPE.match(line), _RUST_IMPL.match(line)
        if block:
            owner, owner_end = block.group(2), _js_block_end(lines, number)
            label = "impl %s for %s" % (block.group(1), owner) if block.group(1) else "impl " + owner
            out.append(("class", owner, label[:200], number, owner_end, _js_doc(lines, number).lstrip("/ ")))
        elif kind:
            out.append(("class", kind.group(2), "%s %s" % (kind.group(1), kind.group(2)), number, _js_block_end(lines, number), _js_doc(lines, number).lstrip("/ ")))
        elif func:
            name, args = func.group(1), " ".join(func.group(2).split())[:120]
            inside = owner and number <= owner_end
            signature = "%s.%s(%s)" % (owner, name, args) if inside else "%s(%s)" % (name, args)
            out.append(("method" if inside else "def", name, signature[:200], number, _js_block_end(lines, number), _js_doc(lines, number).lstrip("/ ")))
    return out


def parse(lang: str, source: str):
    return {"py": parse_python, "js": parse_js, "go": parse_go, "rs": parse_rust}[lang](source)


def _read_text(path: str) -> Optional[str]:
    try:
        with open(path, "rb") as fh:
            return fh.read(MAX_FILE_BYTES + 1).decode("utf-8", errors="replace")
    except OSError:
        return None


def scan(repo_id: str, root: str, scope: str = "", path: Optional[str] = None) -> Dict[str, int]:
    """Bring the index of ``repo_id`` up to date with ``root``. Returns counts: files, scanned, skipped_large, unchanged, removed, symbols, errors."""
    stats = {"files": 0, "scanned": 0, "unchanged": 0, "skipped_large": 0, "removed": 0, "symbols": 0, "errors": 0}
    prefix = scope.strip("/").replace("\\", "/")
    conn = db.connect(path)
    try:
        known = {row[0]: (row[1], row[2]) for row in conn.execute("SELECT rel_path, mtime_ns, file_size FROM repo_files WHERE repo_id=?", (repo_id,))}
        seen = set()
        conn.execute("BEGIN IMMEDIATE")
        try:
            for rel, absolute in iter_source_files(root):
                seen.add(rel)
                stats["files"] += 1
                try:
                    info = os.stat(absolute)
                except OSError:
                    continue
                if known.get(rel) == (info.st_mtime_ns, info.st_size):
                    stats["unchanged"] += 1
                    continue
                conn.execute("DELETE FROM repo_symbols WHERE repo_id=? AND rel_path=?", (repo_id, rel))
                skipped, symbols = "", []
                if info.st_size > MAX_FILE_BYTES:
                    skipped = "too_large"
                    stats["skipped_large"] += 1
                else:
                    text = _read_text(absolute)
                    if looks_minified(text or ""):
                        skipped = "minified"
                    else:
                        try:
                            symbols = parse(lang_of(rel), text or "")
                        except (SyntaxError, ValueError, RecursionError, MemoryError):
                            skipped, symbols = "unparseable", []
                            stats["errors"] += 1
                conn.execute("INSERT OR REPLACE INTO repo_files(repo_id, rel_path, mtime_ns, file_size, lang, skipped) VALUES (?,?,?,?,?,?)",
                             (repo_id, rel, info.st_mtime_ns, info.st_size, lang_of(rel), skipped))
                conn.executemany("INSERT INTO repo_symbols(repo_id, rel_path, mtime_ns, file_size, kind, name, signature, line_start, line_end, doc_first_line) VALUES (?,?,?,?,?,?,?,?,?,?)",
                                 [(repo_id, rel, info.st_mtime_ns, info.st_size) + sym for sym in symbols])
                stats["scanned"] += 1
            for rel in set(known) - seen:
                conn.execute("DELETE FROM repo_symbols WHERE repo_id=? AND rel_path=?", (repo_id, rel))
                conn.execute("DELETE FROM repo_files WHERE repo_id=? AND rel_path=?", (repo_id, rel))
                stats["removed"] += 1
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        like = (prefix + "/%") if prefix else "%"
        stats["symbols"] = conn.execute("SELECT COUNT(*) FROM repo_symbols WHERE repo_id=? AND rel_path LIKE ?", (repo_id, like)).fetchone()[0]
    finally:
        conn.close()
    return stats
