"""``kerno doctor --fix [--dry-run]``: the only part of doctor that writes. Four narrow repairs, nothing else:

1. Kerno's own hooks are repaired: dead interpreter or script path, version drift, duplicate registrations (see ``kerno.hookaudit``; backup first);
2. candidate instincts that were never confirmed (confidence still at the candidate value) and have been idle for 90+ days are archived;
3. stored command runs beyond the newest ``store.KEEP_RUNS`` are pruned;
4. ``db.checkpoint_and_prune``: trim old telemetry and session events, then truncate the WAL.
"""

from __future__ import annotations

import time
from typing import Dict, List, Optional

from kerno import config, db, hookaudit, installer, platform_io
from kerno.instincts import engine
from kerno.runner import store

IDLE_DAYS = 90


def repair_hooks(target: Optional[str], dry_run: bool) -> List[str]:
    """One line per settings file that has (or had) a repairable problem."""
    issues, changed = hookaudit.inspect(target, apply=True)
    if not dry_run:
        for path, (settings, newline) in changed.items():
            installer._backup(path)
            platform_io.atomic_write_bytes(path, installer._serialize(settings, newline))
    done = []
    for path in changed:
        mine = [i for i in issues if i["file"] == str(path)]
        done.append("hook(s) in %s: %s" % (path, "; ".join(sorted({"%s %s" % (i["kind"], i["event"]) for i in mine}))))
    done += ["(skipped) %s" % i["detail"] for i in issues if i["kind"] == "UNREADABLE"]
    return done


def _stale_candidates(conn, now: float) -> List[int]:
    rows = conn.execute("SELECT id FROM instincts WHERE status='candidate' AND confidence <= ? AND MAX(last_active_at, created_at) < ? ORDER BY id",
                        (engine.CONF_CANDIDATE + 1e-9, now - IDLE_DAYS * engine.DAY)).fetchall()
    return [r[0] for r in rows]


def fix(target: Optional[str] = None, dry_run: bool = False, now: Optional[float] = None) -> Dict:
    now = time.time() if now is None else now
    report = {"dry_run": dry_run, "hooks": repair_hooks(target, dry_run), "archived": [], "pruned_runs": 0, "wal_checkpoint": "no database yet"}
    if not config.db_path().exists():
        return report
    conn = db.connect()
    try:
        report["archived"] = _stale_candidates(conn, now)
        total = conn.execute("SELECT COUNT(*) FROM command_runs").fetchone()[0]
        report["pruned_runs"] = max(0, total - store.KEEP_RUNS)
        if dry_run:
            report["wal_checkpoint"] = "would run"
            return report
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.executemany("UPDATE instincts SET status='archived', updated_at=? WHERE id=?", [(now, i) for i in report["archived"]])
            store._prune(conn)
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        report["pruned_runs"] = total - conn.execute("SELECT COUNT(*) FROM command_runs").fetchone()[0]
        trimmed = db.checkpoint_and_prune(conn, now)
        report["trimmed"] = {k: v for k, v in trimmed.items() if k != "wal_busy"}
        busy = trimmed["wal_busy"]
        report["wal_checkpoint"] = "busy (another process holds the database; run it again later)" if busy else "done"
    finally:
        conn.close()
    return report


def render(report: Dict) -> str:
    would = "would " if report["dry_run"] else ""
    lines = ["kerno doctor --fix%s" % (" --dry-run (nothing written)" if report["dry_run"] else "")]
    lines += ["  %srepair %s" % (would, item) for item in report["hooks"]] or ["  hooks: no dead path, drift or duplicate"]
    ids = ", ".join("#%d" % i for i in report["archived"][:20])
    lines.append("  %sarchive %d stale candidate instinct(s)%s" % (would, len(report["archived"]), ": " + ids if ids else ""))
    lines.append("  %sprune %d stored command run(s) beyond the newest %d" % (would, report["pruned_runs"], store.KEEP_RUNS))
    lines.append("  wal checkpoint: %s" % report["wal_checkpoint"])
    return "\n".join(lines)
