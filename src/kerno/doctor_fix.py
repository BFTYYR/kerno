"""``kerno doctor --fix [--dry-run]``: the only part of doctor that writes. Four narrow repairs, nothing else:

1. a Kerno hook whose interpreter or script path no longer exists is rewritten (that handler only; backup first);
2. candidate instincts that were never confirmed (confidence still at the candidate value) and have been idle for 90+ days are archived;
3. stored command runs beyond the newest ``store.KEEP_RUNS`` are pruned;
4. SQLite ``PRAGMA wal_checkpoint(TRUNCATE)``.
"""

from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import Dict, List, Optional

from kerno import config, db, hookconfig, installer, platform_io
from kerno.instincts import engine
from kerno.runner import store

IDLE_DAYS = 90
_QUOTED = re.compile(r'"([^"]+)"')
_EVENT_ARGS = {"SessionStart": "session-start", "PreToolUse": "pre-tool", "PostToolUse": "post-tool", "PreCompact": "pre-compact", "SessionEnd": "session-end"}


def _broken(command: str) -> bool:
    return any(("/" in p or "\\" in p) and not os.path.exists(os.path.expandvars(p)) for p in _QUOTED.findall(command))


def repair_hooks(target: Optional[str], dry_run: bool) -> List[str]:
    done: List[str] = []
    seen = set()
    for base in (Path(target).expanduser() if target else Path.cwd(), Path.home()):
        for local in (False, True):
            path = installer.settings_path("project", str(base), local)
            if not path.exists() or str(path.resolve()) in seen:
                continue
            seen.add(str(path.resolve()))
            try:
                settings, newline = installer.load(path)
            except installer.InstallError as exc:
                done.append("(skipped) %s" % exc)
                continue
            changed = []
            hooks = settings.get("hooks")
            for event, groups in (hooks.items() if isinstance(hooks, dict) else []):
                for group in groups if isinstance(groups, list) else []:
                    for handler in (group.get("hooks") or []) if isinstance(group, dict) else []:
                        if event not in _EVENT_ARGS or not installer.is_kerno(handler) or not _broken(str(handler.get("command", ""))):
                            continue
                        old = str(handler["command"])
                        profile = next((p for p in ("minimal", "strict") if "--profile=" + p in old), None)
                        handler["command"] = hookconfig.hook_command(_EVENT_ARGS[event], profile=profile)
                        changed.append(event)
            if changed:
                if not dry_run:
                    installer._backup(path)
                    platform_io.atomic_write_bytes(path, installer._serialize(settings, newline))
                done.append("hook path(s) in %s: %s" % (path, ", ".join(changed)))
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
        busy = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
        report["wal_checkpoint"] = "busy (another process holds the database; run it again later)" if busy else "done"
    finally:
        conn.close()
    return report


def render(report: Dict) -> str:
    would = "would " if report["dry_run"] else ""
    lines = ["kerno doctor --fix%s" % (" --dry-run (nothing written)" if report["dry_run"] else "")]
    lines += ["  %srepair %s" % (would, item) for item in report["hooks"]] or ["  hooks: every Kerno hook path exists"]
    ids = ", ".join("#%d" % i for i in report["archived"][:20])
    lines.append("  %sarchive %d stale candidate instinct(s)%s" % (would, len(report["archived"]), ": " + ids if ids else ""))
    lines.append("  %sprune %d stored command run(s) beyond the newest %d" % (would, report["pruned_runs"], store.KEEP_RUNS))
    lines.append("  wal checkpoint: %s" % report["wal_checkpoint"])
    return "\n".join(lines)
