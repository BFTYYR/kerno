"""PreToolUse handler. Output contract (verified against the Claude Code hooks reference):
  * deny  -> stderr reason + exit code 2 (blocks the call, even if other hooks say allow)
  * ask   -> JSON ``hookSpecificOutput.permissionDecision = "ask"`` on stdout, exit 0
  * pass  -> no output, exit 0
This module NEVER emits ``updatedInput``: in Auto Mode a hook-edited call is denied after the classifier reviewed it and costs an extra turn.
"""

from __future__ import annotations

import sys

from kerno import config
from kerno.shield import guard


def handle(payload: dict) -> int:
    verdict = guard.evaluate(str(payload.get("tool_name") or ""), payload.get("tool_input") or {}, config.profile(), config.disabled())
    if verdict is None:
        return 0
    _telemetry("pre_tool", "redirect" if verdict.avoided else verdict.kind, verdict.avoided)
    if verdict.kind == "deny":
        if not verdict.avoided and "instinct_observer" not in config.disabled():      # a redirect is guidance, not a lesson about something dangerous
            _remember_block(payload, verdict.reason)
        sys.stderr.write(verdict.reason + "\n")
        return 2
    import json     # only on the rare ask path
    sys.stdout.write(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "ask", "permissionDecisionReason": verdict.reason}}))
    return 0


def _remember_block(payload: dict, reason: str) -> bool:
    """The same block twice becomes a candidate instinct (``guard_block``). Deny path only, best effort."""
    try:
        from kerno import project
        from kerno.instincts import engine
        cwd = payload.get("cwd")
        engine.record_guard_block(project.resolve(cwd if isinstance(cwd, str) and cwd else None).repo_id, reason)
        return True
    except Exception:
        return False


def _denial_penalty_tokens(kind: str) -> int:
    """A hook-caused refusal costs the model roughly one wasted turn. Default 8,000 tokens (``KERNO_DENIAL_PENALTY``); only hard denials are charged."""
    if kind != "deny":
        return 0
    import os
    try:
        return max(0, int(os.environ.get("KERNO_DENIAL_PENALTY", "8000")))
    except ValueError:
        return 8000


def _telemetry(component: str, action: str, avoided: int = 0) -> bool:
    """``redirect`` rows carry the size of the file that was kept out of the context in ``bytes_in`` and cost nothing; only a real ``deny`` is charged."""
    try:
        from kerno import db
        return db.record_telemetry(component, action, bytes_in=avoided, denial_penalty=_denial_penalty_tokens(action))
    except Exception:
        return False            # telemetry is best effort and must never change the verdict
