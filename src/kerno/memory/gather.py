"""Cheap, bounded facts about the working tree and the last failures. Every git call is time-boxed (``project.git``); nothing here raises.

A git subprocess costs ~140 ms on the Windows test machine, so ``snapshot_facts`` runs its three calls in parallel threads.
"""

from __future__ import annotations

from typing import List, Optional

from kerno import project


def status_lines(cwd: str, limit: int = 15) -> List[str]:
    # --no-optional-locks: a lifecycle hook must never take the index lock away from the user's own git commands
    out = project.git(["--no-optional-locks", "status", "--short"], cwd)
    if not out:
        return []
    lines = [line.rstrip()[:120] for line in out.splitlines() if line.strip()]
    return lines[:limit] + (["(+%d more)" % (len(lines) - limit)] if len(lines) > limit else [])


def recent_commits(cwd: str, n: int = 5) -> List[str]:
    out = project.git(["log", "-%d" % n, "--format=%h %s"], cwd)
    return [line[:100] for line in (out or "").splitlines() if line.strip()][:n]


def diffstat(cwd: str) -> str:
    """``git diff --shortstat`` for tracked changes (one line)."""
    return ((project.git(["--no-optional-locks", "diff", "--shortstat", "HEAD"], cwd) or "").strip())[:120]


def snapshot_facts(cwd: str):
    """(status lines, recent commits, diffstat), the three git calls in parallel."""
    import threading
    box = {}
    jobs = {"status": lambda: status_lines(cwd), "commits": lambda: recent_commits(cwd), "diff": lambda: diffstat(cwd)}
    threads = [threading.Thread(target=lambda k=key, f=fn: box.__setitem__(k, f()), daemon=True) for key, fn in jobs.items()]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(2.0)
    return box.get("status", []), box.get("commits", []), box.get("diff", "")


def failed_runs(project_id: str, n: int = 3, path: Optional[str] = None) -> List[dict]:
    """The latest ``kerno run`` commands of THIS project that exited non-zero."""
    try:
        from kerno import db
        conn = db.connect(path)
        try:
            rows = conn.execute(
                "SELECT id, exit_code, command_summary FROM command_runs WHERE project_id=? AND source='run' AND exit_code IS NOT NULL AND exit_code != 0 "
                "ORDER BY id DESC LIMIT ?", (project_id, n)).fetchall()
        finally:
            conn.close()
        return [{"id": r[0], "exit": r[1], "cmd": r[2]} for r in rows]
    except Exception:
        return []            # memory is best effort: a store problem must not block a lifecycle hook
