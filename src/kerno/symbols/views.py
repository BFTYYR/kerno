"""``kerno map`` and ``kerno sym``: compact, capped views over the symbol index. No LLM; ranking is plain arithmetic on what the AST showed."""

from __future__ import annotations

import os
import re
from typing import List, Optional

from kerno import db, project
from kerno.runner import search
from kerno.shield import redactor
from kerno.symbols import indexer

MAP_MAX = 3500
SYM_MAX = 3000
_ENTRY_NAMES = ("__main__", "main", "app", "index", "cli", "server", "manage", "setup", "__init__")


def _prepare(cwd: Optional[str], scope: str, path: Optional[str]):
    owner = project.resolve(cwd)
    root = owner.root if owner.in_git else os.path.realpath(cwd or os.getcwd())
    stats = indexer.scan(owner.repo_id, root, scope, path)
    return owner, root, stats


def _score(rel: str, count: int) -> float:
    name = rel.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    score = float(count)
    if name in _ENTRY_NAMES:
        score += 4
    if rel.count("/") == 0:
        score += 1
    if name.startswith("test_") or "/tests/" in "/" + rel or name.endswith(".test") or name.endswith(".spec"):
        score *= 0.3
    return score


def _cap(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 24].rstrip() + "\n[... capped ...]"


def build_map(cwd: Optional[str] = None, scope: str = "", max_chars: int = MAP_MAX, path: Optional[str] = None) -> str:
    owner, root, stats = _prepare(cwd, scope, path)
    prefix = scope.strip("/").replace("\\", "/")
    like = (prefix + "/%") if prefix else "%"
    conn = db.connect(path)
    try:
        rows = conn.execute("SELECT rel_path, kind, name, signature FROM repo_symbols WHERE repo_id=? AND rel_path LIKE ? ORDER BY rel_path, line_start", (owner.repo_id, like)).fetchall()
        total_files = conn.execute("SELECT COUNT(*) FROM repo_files WHERE repo_id=? AND rel_path LIKE ?", (owner.repo_id, like)).fetchone()[0]
    finally:
        conn.close()
    per_file = {}
    for rel, kind, name, signature in rows:
        per_file.setdefault(rel, []).append((kind, name, signature))
    entries = []
    for rel, syms in per_file.items():
        tops = [s for s in syms if s[0] != "method"]
        methods = {}
        for kind, name, signature in syms:
            if kind == "method":
                methods.setdefault(signature.split(".", 1)[0], []).append(name)
        parts = []
        for kind, name, _sig in tops:
            label = ("class " + name) if kind in ("class", "js_class") else name
            if kind == "class" and rel.endswith((".go", ".rs")):
                label = _sig if _sig.startswith(("struct ", "interface ", "enum ", "trait ", "union ", "impl ")) else name
            if kind == "class" and methods.get(name):
                shown = methods[name][:4]
                label += "(" + ",".join(shown) + (",+%d" % (len(methods[name]) - 4) if len(methods[name]) > 4 else "") + ")"
            parts.append(label)
        entries.append((_score(rel, len(tops)), rel, "; ".join(parts[:10]) + ("; +%d" % (len(parts) - 10) if len(parts) > 10 else "")))
    entries.sort(key=lambda e: (-e[0], e[1]))
    header = "kerno map | %s | %d files, %d symbols%s" % (owner.label, total_files, len(rows), (" | scope " + prefix) if prefix else "")
    lines, used, shown = [header], len(header) + 1, []
    for _score_value, rel, body in entries:
        line = "%s: %s" % (rel, body)
        if used + len(line) + 1 > max_chars - 60:
            continue
        shown.append((rel, line))
        used += len(line) + 1
    shown.sort()                                                  # the kept files, as a stable path-ordered listing
    lines += [line for _rel, line in shown]
    hidden = len(entries) - len(shown)
    if hidden > 0:
        lines.append("(+%d more files with symbols; narrow with --scope <dir>)" % hidden)
    if not entries:
        lines.append("no Python/JS/TS/Go/Rust symbols found here")
    return _cap("\n".join(lines), max_chars)


_WORD = re.compile(r"[\w$]+", re.UNICODE)


def _tokens(term: str) -> List[str]:
    return [t for t in _WORD.findall(term) if t]


def _fts(tokens: List[str], joiner: str) -> str:
    return (" %s " % joiner).join('"%s"*' % t.replace('"', "") for t in tokens)


def _rerank(rows, tokens):
    """BM25 order is the base; exact/prefix name matches rise, test files sink, a file named like the query rises. Stable and deterministic."""
    low = [t.lower() for t in tokens]

    def penalty(item):
        index, row = item
        rel, kind, name = row[0], row[1], row[2].lower()
        score = float(index)
        if name in low:
            score -= 100
        elif any(name.startswith(t) for t in low):
            score -= 30
        elif any(t in name for t in low):
            score -= 10
        base = rel.rsplit("/", 1)[-1].rsplit(".", 1)[0].lower()
        if base in low:
            score -= 15
        if base.startswith("test_") or "/tests/" in "/" + rel:
            score += 20
        if kind == "method":
            score += 2
        return score
    return [row for _i, row in sorted(enumerate(rows), key=lambda item: (penalty(item), item[0]))]


def find_symbols(term: str, limit: int = 15, cwd: Optional[str] = None, path: Optional[str] = None, max_chars: int = SYM_MAX) -> str:
    tokens = _tokens(term)
    if not tokens:
        return "kerno sym: give a name or a few words (e.g. kerno sym installer)"
    owner, root, _stats = _prepare(cwd, "", path)
    conn = db.connect(path)
    try:
        rows = []
        for joiner in ("AND", "OR"):
            rows = conn.execute(
                "SELECT s.rel_path, s.kind, s.name, s.signature, s.line_start, s.line_end, s.doc_first_line FROM repo_symbols_fts f JOIN repo_symbols s ON s.id=f.rowid "
                "WHERE repo_symbols_fts MATCH ? AND s.repo_id=? ORDER BY bm25(repo_symbols_fts, 10.0, 3.0, 2.0, 1.0), s.rel_path, s.line_start LIMIT ?",
                (_fts(tokens, joiner), owner.repo_id, limit * 6)).fetchall()
            rows = _rerank(rows, tokens)[:limit]
            if rows:
                break
        if not rows:
            rows = conn.execute("SELECT rel_path, kind, name, signature, line_start, line_end, doc_first_line FROM repo_symbols WHERE repo_id=? AND name LIKE ? "
                                "ORDER BY rel_path, line_start LIMIT ?", (owner.repo_id, "%" + tokens[0] + "%", limit)).fetchall()
        files = [r[0] for r in conn.execute("SELECT rel_path FROM repo_files WHERE repo_id=? AND skipped='' ORDER BY rel_path LIMIT 600", (owner.repo_id,))]
    finally:
        conn.close()
    if not rows:
        return "kerno sym: no symbol matches %r (the index covers Python, JS, TS, Go and Rust files; try fewer or different words)." % term
    out = ["kerno sym %r | %s | %d match(es)" % (term, owner.label, len(rows))]
    for rel, kind, name, signature, start, end, doc in rows:
        line = "%s:%d-%d  %s  %s" % (rel, start, end, kind, signature) + ("  -- " + doc if doc else "")
        out.append(redactor.redact(line)[:260])
        refs = _references(root, files, name, rel, start)
        if refs:
            out.append("    refs: " + " | ".join(refs))
    return _cap("\n".join(out), max_chars)


def _references(root: str, files: List[str], name: str, def_rel: str, def_line: int, want: int = 4) -> List[str]:
    """A few call/usage sites, found with a word-boundary scan of already-indexed files. Bounded: 600 files, 4 hits."""
    if len(name) < 3:
        return []
    pattern = re.compile(r"(?<![\w$])" + re.escape(name) + r"(?![\w$])")
    hits: List[str] = []
    for rel in files:
        absolute = os.path.join(root, rel)
        try:
            if os.path.getsize(absolute) > indexer.MAX_FILE_BYTES:
                continue
            fallback = None
            with open(absolute, "r", encoding="utf-8", errors="replace") as fh:
                for number, text in enumerate(fh, 1):
                    if pattern.search(text) and not (rel == def_rel and number == def_line):
                        if text.lstrip().startswith(("import ", "from ", "#", "//")):
                            fallback = fallback or number          # an import or a comment is a weak "usage": keep looking for a real call
                            continue
                        hits.append("%s:%d" % (rel, number))
                        fallback = None
                        break                                    # one site per file keeps the list varied
                else:
                    if fallback:
                        hits.append("%s:%d" % (rel, fallback))
        except OSError:
            continue
        if len(hits) >= want:
            break
    return hits


def query_file(file_path: str, term: str, cwd: Optional[str] = None, max_chars: int = search.MAX_OUT, context: int = 2) -> str:
    """Matching lines of ONE (possibly huge) file, +/- ``context`` lines, redacted, capped. Streams the file; secret-looking file names are refused."""
    base = cwd or os.getcwd()
    absolute = file_path if os.path.isabs(file_path) else os.path.join(base, file_path)
    if redactor.mentions_secret_file(" " + file_path):
        return "kerno query --file: %s looks like a secret file; Kerno will not read it." % file_path
    tokens = [t.lower() for t in _WORD.findall(term)]
    if not tokens:
        return "kerno query --file: empty search term."
    if not os.path.isfile(absolute):
        return "kerno query --file: %s is not a file." % file_path
    from collections import deque
    before: deque = deque(maxlen=context)
    results: List[str] = []
    pending_after = 0
    total = 0
    matches = 0
    last_printed = 0
    try:
        with open(absolute, "r", encoding="utf-8", errors="replace") as fh:
            for number, raw in enumerate(fh, 1):
                total = number
                text = raw.rstrip("\r\n")
                low = text.lower()
                hit = any(t in low for t in tokens)
                if hit:
                    matches += 1
                    if results and number - len(before) > last_printed + 1:
                        results.append("--")
                    for prev_no, prev_text in before:
                        if prev_no > last_printed:
                            results.append("%d: %s" % (prev_no, prev_text[:220]))
                            last_printed = prev_no
                    results.append("%d> %s" % (number, text[:220]))
                    last_printed = number
                    pending_after = context
                elif pending_after > 0:
                    results.append("%d: %s" % (number, text[:220]))
                    last_printed = number
                    pending_after -= 1
                before.append((number, text))
                if sum(len(r) + 1 for r in results) > max_chars * 2:
                    break                                            # far more than can be shown: stop streaming
    except OSError as exc:
        return "kerno query --file: cannot read %s (%s)." % (file_path, type(exc).__name__)
    if not matches:
        return "kerno query --file: no line of %s matches %r (%d lines read)." % (file_path, term, total)
    body = redactor.redact("\n".join(results))
    head = "kerno query --file %s %r: %d matching line(s), %d lines read (> marks a match)\n" % (file_path, term, matches, total)
    return _cap(head + body, max_chars)
