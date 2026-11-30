"""Stop hook: "done" without proof. Contract (hooks reference, read for v1.5.0): stdin carries ``stop_hook_active`` and ``background_tasks``;
``{"decision": "block", "reason": ...}`` keeps the turn going as a block, ``hookSpecificOutput.additionalContext`` as calm feedback.

It speaks only when THIS session edited code and the commit gate says that code has no fresh proof, at most once per (repository, branch, set of
edited files) and never while the agent is already continuing because of a Stop hook. ``standard`` reminds, ``strict`` blocks that one time.
"""

from __future__ import annotations

import os
import sys

from kerno import config

MAX_REPOSITORIES = 3


def handle(payload: dict) -> int:
    if payload.get("stop_hook_active"):
        return 0                                            # already continuing because of a Stop hook: never add to a loop
    if config.profile() == "minimal" or "evidence_gate" in config.disabled() or "stop_gate" in config.disabled():
        return 0
    session = str(payload.get("session_id") or "")
    if not session or _proof_is_running(payload):
        return 0
    findings = _unproven(session)
    if not findings:
        return 0
    if os.environ.get("KERNO_ALLOW_UNVERIFIED") == "1":
        _telemetry("stop_gate_bypass")
        return 0
    from kerno.hooks import pre_tool
    import json
    kind, reason, root = findings[0]
    more = " (and %d more repositories)" % (len(findings) - 1) if len(findings) > 1 else ""
    text = "[kerno] %s: %s%s. Before saying this is done, run `%s`." % (kind, reason, more, pre_tool.fix_command(kind))
    if config.profile() == "strict":
        _telemetry("stop_gate_block")
        sys.stdout.write(json.dumps({"decision": "block", "reason": text}))
    else:
        _telemetry("stop_gate_warn")
        sys.stdout.write(json.dumps({"hookSpecificOutput": {"hookEventName": "Stop", "additionalContext": text}}))
    return 0


def _proof_is_running(payload: dict) -> bool:
    """A test run still going in the background will report on its own; reminding now would be noise."""
    from kerno import evidence
    for task in payload.get("background_tasks") or []:
        if isinstance(task, dict) and task.get("status") == "running" and evidence.is_proving_command(str(task.get("command") or "")):
            return True
    return False


def _unproven(session: str) -> list:
    """(kind, reason, root) for every repository this session edited that has no fresh proof and was not yet mentioned. Marks them as mentioned."""
    path = os.path.join(config.home_str(), "kerno.sqlite")
    if not os.path.isfile(path):
        return []
    import sqlite3
    try:
        conn = sqlite3.connect(path, timeout=0.5, isolation_level=None)
        try:
            rows = conn.execute("SELECT repo_id, branch, root, rel_path FROM session_edits WHERE session_id=? ORDER BY edited_at DESC LIMIT 200",
                                (session,)).fetchall()
            if not rows:
                return []                                   # questions and documents only: nothing to prove
            from hashlib import sha1
            from kerno import gate, project
            groups: dict = {}
            for repo_id, branch, root, rel in rows:
                groups.setdefault((repo_id, branch, root), []).append(rel)
            found = []
            for (repo_id, branch, root), files in list(groups.items())[:MAX_REPOSITORIES]:
                if not os.path.isdir(root) or project.resolve(root, use_cache=False).branch != branch:
                    continue
                verdict = gate.verdict(root)
                if not verdict:
                    continue
                digest = sha1("\x00".join([repo_id, branch] + sorted(files)).encode("utf-8", "replace")).hexdigest()
                import time
                fresh = conn.execute("INSERT OR IGNORE INTO stop_seen(session_id, digest, created_at) VALUES (?,?,?)", (session, digest, time.time()))
                if fresh.rowcount:
                    found.append((verdict[0], verdict[1], root))
            return found
        finally:
            conn.close()
    except sqlite3.Error:
        return []                                           # no table yet or a busy database: stay quiet


def _telemetry(action: str) -> bool:
    try:
        from kerno import db
        return db.record_telemetry("stop", action)
    except Exception:
        return False
