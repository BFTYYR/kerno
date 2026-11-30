"""Fold/unfold store: raw command output (redacted) in line-numbered chunks, searchable with FTS5 BM25.

Every byte written here passes ``redactor.redact`` first. The store keeps the last ``KEEP_RUNS`` runs and at most ``KEEP_BYTES`` of raw output.
"""

from __future__ import annotations

from typing import List, Optional, Tuple

from kerno import db
from kerno.shield import redactor

CHUNK_LINES = 20
KEEP_RUNS = 50
KEEP_BYTES = 25 * 1024 * 1024
MAX_RAW_CHARS = 20 * 1024 * 1024          # a runaway log must not fill the disk: the middle is dropped beyond this


def project_id(cwd: Optional[str] = None) -> str:
    """Repository id (shared by every linked worktree of one repo; the directory outside git); see ``kerno.project``. Runs and instincts are keyed by it."""
    from kerno import project
    return project.resolve(cwd).repo_id


def save_run(command: str, exit_code: Optional[int], raw: str, summary_bytes: int, summarizer: str, *, duration_ms: float = 0.0,
             source: str = "run", cwd: Optional[str] = None, path: Optional[str] = None, command_norm: str = "") -> Optional[int]:
    """Persist one run; returns its id, or None if the store is unavailable (callers must treat the store as best effort)."""
    try:
        clean = redactor.redact(raw)
        if len(clean) > MAX_RAW_CHARS:
            half = MAX_RAW_CHARS // 2
            clean = clean[:half] + "\n[... middle dropped: output exceeded %d MB ...]\n" % (MAX_RAW_CHARS // (1024 * 1024)) + clean[-half:]
        lines = clean.splitlines() or [""]
        conn = db.connect(path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                import time
                from kerno import project
                owner = project.resolve(cwd)
                cur = conn.execute(
                    "INSERT INTO command_runs(project_id, project_label, created_at, command_summary, exit_code, raw_bytes, summary_bytes, duration_ms,"
                    " summarizer, source, command_norm) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (owner.repo_id, owner.label + ("/" + owner.branch if owner.branch else ""), time.time(), redactor.redact(command)[:200], exit_code,
                     len(clean.encode("utf-8", "replace")), int(summary_bytes), float(duration_ms), summarizer, source, redactor.redact(command_norm)[:200]))
                run_id = cur.lastrowid
                rows = []
                for index, start in enumerate(range(0, len(lines), CHUNK_LINES)):
                    block = lines[start:start + CHUNK_LINES]
                    rows.append((run_id, index, start + 1, start + len(block), "\n".join(block)))
                conn.executemany("INSERT INTO output_chunks(run_id, chunk_index, line_start, line_end, content) VALUES (?,?,?,?,?)", rows)
                _prune(conn)
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()
        return run_id
    except Exception:
        return None


def _prune(conn) -> None:
    conn.execute("DELETE FROM command_runs WHERE id NOT IN (SELECT id FROM command_runs ORDER BY id DESC LIMIT ?)", (KEEP_RUNS,))
    while True:
        total = conn.execute("SELECT COALESCE(SUM(raw_bytes), 0) FROM command_runs").fetchone()[0]
        count = conn.execute("SELECT COUNT(*) FROM command_runs").fetchone()[0]
        if total <= KEEP_BYTES or count <= 1:
            return
        conn.execute("DELETE FROM command_runs WHERE id = (SELECT MIN(id) FROM command_runs)")


def get_lines(run_id: int, first: int, last: int, path: Optional[str] = None, project: Optional[str] = None) -> Tuple[bool, List[Tuple[int, str]]]:
    """(run visible, [(line number, text)]) for the inclusive 1-based range. ``project`` restricts to that project (None = all projects)."""
    conn = db.connect(path)
    try:
        owner = conn.execute("SELECT project_id FROM command_runs WHERE id=?", (run_id,)).fetchone()
        if owner is None or (project is not None and owner[0] != project):
            return False, []
        out: List[Tuple[int, str]] = []
        for start, content in conn.execute(
                "SELECT line_start, content FROM output_chunks WHERE run_id=? AND line_end>=? AND line_start<=? ORDER BY chunk_index", (run_id, first, last)):
            for offset, text in enumerate(content.split("\n")):
                number = start + offset
                if first <= number <= last:
                    out.append((number, text))
        return True, out
    finally:
        conn.close()
