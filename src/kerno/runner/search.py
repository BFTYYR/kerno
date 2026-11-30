"""``kerno query``: unfold what a summary hid. BM25 over FTS5 chunks, or an exact line range. Output is hard-capped (default 4000 chars).

Isolation: pass ``project`` (the active canonical project id) and only that project's runs are searched or shown; a run id of another project reads
as "not found" (its existence is not revealed). ``project=None`` is the explicit ``--all-projects`` mode.
"""

from __future__ import annotations

import re
from typing import Optional

from kerno import db
from kerno.runner import store

MAX_OUT = 4000
LINE_CAP = 220
_TOKEN = re.compile(r"[\w.\-/:]+", re.UNICODE)


def _fts_expression(term: str, joiner: str) -> str:
    tokens = [t.replace('"', "") for t in _TOKEN.findall(term)]
    return (" %s " % joiner).join('"%s"' % t for t in tokens if t)


def _cap(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    note = "\n[... capped at %d chars; narrow the query ...]" % limit
    return text[:limit - len(note)].rstrip() + note


def _run_visible(conn, run_id: int, project: Optional[str]) -> bool:
    row = conn.execute("SELECT project_id FROM command_runs WHERE id=?", (run_id,)).fetchone()
    return row is not None and (project is None or row[0] == project)


def _search(conn, expression: str, run_id: Optional[int], limit: int, project: Optional[str]):
    sql = ("SELECT c.run_id, c.line_start, c.content FROM output_chunks_fts f JOIN output_chunks c ON c.id = f.rowid "
           "WHERE output_chunks_fts MATCH ?")
    args = [expression]
    if run_id is not None:
        sql += " AND c.run_id = ?"
        args.append(run_id)
    if project is not None:
        sql += " AND c.run_id IN (SELECT id FROM command_runs WHERE project_id = ?)"
        args.append(project)
    sql += " ORDER BY bm25(output_chunks_fts) LIMIT ?"
    args.append(limit)
    return conn.execute(sql, args).fetchall()


def query(term: str, run_id: Optional[int] = None, limit: int = 15, max_chars: int = MAX_OUT, path: Optional[str] = None,
          project: Optional[str] = None) -> str:
    tokens = [t.lower() for t in _TOKEN.findall(term)]
    if not tokens:
        return "kerno query: empty search term."
    conn = db.connect(path)
    try:
        if run_id is not None and not _run_visible(conn, run_id, project):
            return "kerno query: run #%d not found in this project (only the last %d runs are kept; --all-projects searches every project)." % (
                run_id, store.KEEP_RUNS)
        rows = (_search(conn, _fts_expression(term, "AND"), run_id, limit, project)
                or _search(conn, _fts_expression(term, "OR"), run_id, limit, project))
    finally:
        conn.close()
    if not rows:
        return "kerno query: no match%s. Try fewer or different words, or use --lines A-B." % (" in run #%d" % run_id if run_id is not None else "")
    out = []
    for rid, start, content in rows:
        hits = [(start + i, line) for i, line in enumerate(content.split("\n")) if any(t in line.lower() for t in tokens)] or \
               [(start, content.split("\n")[0])]
        for number, line in hits[:6]:
            out.append("#%d L%d: %s" % (rid, number, line[:LINE_CAP]))
    return _cap("\n".join(out), max_chars)


def lines_view(run_id: int, first: int, last: int, max_chars: int = MAX_OUT, path: Optional[str] = None, project: Optional[str] = None) -> str:
    if first < 1 or last < first:
        return "kerno query: --lines needs A-B with 1 <= A <= B."
    exists, rows = store.get_lines(run_id, first, last, path, project)
    if not exists:
        return "kerno query: run #%d not found in this project (only the last %d runs are kept; --all-projects searches every project)." % (
            run_id, store.KEEP_RUNS)
    if not rows:
        return "kerno query: run #%d has no lines %d-%d." % (run_id, first, last)
    return _cap("\n".join("L%d: %s" % (n, text[:LINE_CAP]) for n, text in rows), max_chars)
