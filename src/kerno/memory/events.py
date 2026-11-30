"""Searchable session events (``kerno query --scope events``): what happened at PreCompact / SessionEnd / ``kerno session save``, per repository.

Every text is redacted before it is stored. ``repo_id`` isolates: a search never returns another repository's events.
"""

from __future__ import annotations

import time
from typing import List, Optional

from kerno import db
from kerno.shield import redactor

SUMMARY_MAX = 700
FILES_MAX = 400
KEEP_EVENTS = 500                    # per repository


def record(repo_id: str, kind: str, summary: str, files: str = "", session_id: str = "", path: Optional[str] = None) -> bool:
    """Best effort (never raises): an indexing problem must not break a hook."""
    try:
        text = " ".join(redactor.redact(summary).split())[:SUMMARY_MAX]
        if not text:
            return False
        conn = db.connect(path)
        try:
            conn.execute("INSERT INTO session_events(repo_id, created_at, kind, session_id, summary, files) VALUES (?,?,?,?,?,?)",
                         (repo_id, time.time(), kind, str(session_id)[:80], text, " ".join(redactor.redact(files).split())[:FILES_MAX]))
            conn.execute("DELETE FROM session_events WHERE repo_id=? AND id NOT IN (SELECT id FROM session_events WHERE repo_id=? ORDER BY id DESC LIMIT ?)",
                         (repo_id, repo_id, KEEP_EVENTS))
        finally:
            conn.close()
        return True
    except Exception:
        return False


def search(repo_id: str, term: str, limit: int = 8, path: Optional[str] = None, max_chars: int = 4000) -> str:
    import re
    tokens = [t.replace('"', "") for t in re.findall(r"[\w.\-/:]+", term)]
    if not tokens:
        return "kerno query --scope events: empty search term."
    conn = db.connect(path)
    try:
        rows: List[tuple] = []
        for joiner in ("AND", "OR"):
            expression = (" %s " % joiner).join('"%s"' % t for t in tokens)
            rows = conn.execute(
                "SELECT e.created_at, e.kind, e.summary, e.files FROM session_events_fts f JOIN session_events e ON e.id=f.rowid "
                "WHERE session_events_fts MATCH ? AND e.repo_id=? ORDER BY bm25(session_events_fts), e.id DESC LIMIT ?", (expression, repo_id, limit)).fetchall()
            if rows:
                break
    finally:
        conn.close()
    if not rows:
        return "kerno query --scope events: nothing recorded for this repository matches %r." % term
    lines = []
    for created, kind, summary, files in rows:
        lines.append("[%s] %s: %s%s" % (time.strftime("%Y-%m-%d %H:%M", time.localtime(created)), kind, summary, (" | files: " + files) if files else ""))
    text = "\n".join(lines)
    return text if len(text) <= max_chars else text[:max_chars - 40].rstrip() + "\n[... capped ...]"
