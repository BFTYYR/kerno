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
        return _evidence(payload)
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


_COMMIT_HINTS = ("commit", "gh pr")


def _evidence(payload: dict) -> int:
    """``standard`` adds one line of context, ``strict`` blocks. The command is never rewritten."""
    if payload.get("tool_name") not in ("Bash", "PowerShell") or config.profile() == "minimal" or "evidence_gate" in config.disabled():
        return 0
    tool_input = payload.get("tool_input")
    found = commit_gate(payload, str(tool_input.get("command") or "")) if isinstance(tool_input, dict) else None
    if found is None:
        return 0
    kind, reason, fix = found
    if config.profile() == "strict":
        _telemetry("pre_tool", "evidence_block")
        sys.stderr.write("Kerno %s: %s. Run `%s` and commit after it passes.\n" % (kind, reason, fix))
        return 2
    _telemetry("pre_tool", "evidence_warn")
    import json
    sys.stdout.write(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext":
                     "[kerno] %s: %s. Before saying this is done, run `%s`." % (kind, reason, fix)}}))
    return 0


def commit_gate(payload: dict, command: str):
    """(reason, command to run) when a commit / pull request is about to happen on unverified code, else None. Cheap unless the words appear."""
    start = payload.get("cwd")
    if not any(hint in command for hint in _COMMIT_HINTS) or not isinstance(start, str) or not start:
        return None                       # without a working directory there is no repository to judge (Claude Code always sends one)
    import os
    import re
    visible = re.sub(r"""(?s)"(?:\\.|[^"\\])*"|'[^']*'""", '""', command)
    bypass = os.environ.get("KERNO_ALLOW_UNVERIFIED") == "1"
    inline = re.sub(r"""(?<![\w])(?:export\s+)?KERNO_ALLOW_UNVERIFIED=(?:1|"")\s*(?:;|&&)?\s*|\$env:KERNO_ALLOW_UNVERIFIED\s*=\s*(?:1|"")\s*;\s*""", "", visible)
    if inline != visible:
        bypass, visible = True, inline
    found = re.search(r"(?:^|[;&|(\n]\s*)(?:git(?:\.exe)?\s+(?:(?:-[Cc]\s+\S+|--?[\w-]+(?:=\S+)?)\s+)*commit(?![-\w])|gh\s+pr\s+create\b)", visible)
    if not found:
        return None
    before = visible[:found.start() + 1]
    if re.search(r'(?:kerno[\w.]*|"")\s+verify\b[^;|\n]*&&\s*$', before):
        return None                       # `kerno verify ... && git commit`: the commit only happens if verification passes
    cwd = start
    chdir = re.search(r'git(?:\.exe)?\s+-C\s+(?:"([^"]+)"|(\S+))', command)
    if chdir:
        target = chdir.group(1) or chdir.group(2)
        cwd = target if os.path.isabs(target) else os.path.join(cwd, target)
    from kerno import gate
    found_reason = gate.verdict(cwd)
    if not found_reason:
        return None
    if bypass:
        _telemetry("pre_tool", "evidence_bypass")        # counted so the field report can show how often the gate is stepped around
        return None
    kind, reason = found_reason
    return kind, reason, fix_command(kind)


def fix_command(kind: str) -> str:
    """The command that produces the missing proof, spelled so that it works without PATH."""
    import os
    cli = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "..", "bin", "kerno_cli.py")
    program = '"%s" "%s"' % (sys.executable.replace("\\", "/"), os.path.normpath(cli).replace("\\", "/")) if os.path.exists(cli) else "kerno"
    run = "verify" if kind in ("UNVERIFIED_IMPACT", "UNMAPPED_CHANGE") else "verify --changed"
    return "%s %s" % (program, run)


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
