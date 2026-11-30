"""SessionStart / PreCompact / SessionEnd handlers (contract verified live, docs/ARCHITECTURE.md):

* SessionStart stdin: ``source`` = startup|resume|clear|compact|fork (+ ``context_tokens`` etc. on resume). PLAIN stdout reaches the model.
* PreCompact stdin: ``trigger`` (manual|auto), ``custom_instructions``. PLAIN stdout becomes compaction-summary instructions.
* SessionEnd stdin: ``reason``. The default budget is 1.5 s for ALL SessionEnd hooks, so this one self-limits to ``SESSION_END_BUDGET`` seconds
  (git calls are time-boxed against that deadline) and does only light work.
"""

from __future__ import annotations

import os
import sys
import time

from kerno import project
from kerno.memory import capsule, gather

SESSION_END_BUDGET = 1.0


def _cwd(payload: dict):
    cwd = payload.get("cwd")
    return cwd if isinstance(cwd, str) and cwd else os.getcwd()


def _telemetry(component: str, action: str, started: float, injected: int = 0) -> bool:
    try:
        from kerno import db
        return db.record_telemetry(component, action, injected_chars=injected, duration_ms=(time.perf_counter() - started) * 1000)
    except Exception:
        return False


def session_start(payload: dict) -> int:
    started = time.perf_counter()
    source = payload.get("source")
    if source == "clear":
        _reset_pressure(payload)              # the user asked for a clean slate: inject nothing, forget the pressure state
        return 0
    if source not in ("startup", "resume", "fork", "compact"):
        return 0
    if source in ("startup", "compact"):
        _reset_pressure(payload)
    owner = project.resolve(_cwd(payload))
    from kerno import hookconfig
    text = build_start_text(owner, source, hookconfig.cli_prefix())
    if not text:
        return 0
    sys.stdout.write(text)
    _telemetry("session_start", "inject", started, len(text))
    _count_injection(owner, source, text)
    return 0


def _count_injection(owner, source: str, text: str) -> bool:
    if source == "resume":
        return False
    try:
        from kerno.instincts import engine
        shown = [r for r in engine.approved_rules(owner.repo_id) if "- " + r in text]
        return bool(shown) and engine.count_injection(shown, owner.repo_id) > 0
    except Exception:
        return False


def build_start_text(owner, source: str, cli: str) -> str:
    """Exactly what SessionStart injects for ``source``; no side effects (``kerno budget`` measures it with this). Never longer than START_CAP."""
    rules = spec = ""
    if source != "resume":                  # a resumed conversation already holds the rules and spec it started with; candidates never reach a session
        from kerno.instincts import engine
        from kerno.memory import specs
        rules = engine.render_session(engine.approved_rules(owner.repo_id))
        spec = specs.render_active(owner.repo_id, cli, branch=owner.branch)
    if source == "compact":
        spec = continuity(owner, cli, spec)
    room = capsule.START_CAP - sum(len(part) + 2 for part in (rules, spec) if part)
    text = ""
    if source == "compact":
        data = capsule.read(owner.id, "pre_compact")
        if data and time.time() - float(data.get("at", 0)) <= capsule.SNAPSHOT_MAX_AGE:
            text = capsule.render_snapshot(data, cli, limit=room)
    else:
        data = capsule.read(owner.id, "session_end")
        if data:
            text = capsule.render_start(data, cli, resume=(source == "resume"), limit=room)
    return "\n\n".join(part for part in (spec, text, rules) if part)[:capsule.START_CAP]


CONTINUITY_CAP = 1200          # active spec + state of the proof, handed back after a compaction
SUBAGENT_CAP = 600


def proof_line(owner, cli: str) -> str:
    """One line on the last verification of this branch; "" when there is nothing to say."""
    try:
        from kerno import evidence, gate
        if not owner.in_git:
            return ""
        state = evidence.state(owner.root)
        unproven = gate.verdict(owner.root)
        green = state["last_green_verify_at"]
        if not green and not unproven:
            return ""
        last = "last passing check `%s` %s ago" % (state["last_green_command"][:80], capsule._age(time.time() - green)) if green else "no passing check on record"
        now = "since then: %s (%s verify)" % (unproven[1][:300], cli) if unproven else "nothing unverified since"
        return "[kerno state] Verification: %s; %s." % (last, now)
    except Exception:
        return ""


def continuity(owner, cli: str, spec: str) -> str:
    """Spec capsule plus proof line, never above CONTINUITY_CAP. Delivered by SessionStart(source=compact): PostCompact output reaches nobody."""
    proof = proof_line(owner, cli)[:CONTINUITY_CAP // 2]
    room = CONTINUITY_CAP - (len(proof) + 1 if proof else 0)
    if len(spec) > room:
        spec = spec[:room - 3] + "..."
    return "\n".join(part for part in (spec, proof) if part)


def subagent_start(payload: dict) -> int:
    """A subagent starts blind: give it the active spec, the proof rule and what was just edited. Silent without an active spec."""
    from kerno import config
    if config.profile() == "minimal":
        return 0
    started = time.perf_counter()
    owner = project.resolve(_cwd(payload))
    text = build_subagent_text(owner)
    if not text:
        return 0
    import json
    sys.stdout.write(json.dumps({"hookSpecificOutput": {"hookEventName": "SubagentStart", "additionalContext": text}}))
    _telemetry("subagent_start", "inject", started, len(text))
    return 0


def build_subagent_text(owner) -> str:
    from kerno import evidence, hookconfig
    from kerno.memory import specs
    spec = specs.active(owner.repo_id, branch=owner.branch)
    if spec is None:
        return ""
    cli = hookconfig.cli_prefix()
    rule = "Rule: do not call work done until the tests covering your change have passed (`%s verify`)." % cli
    if len(rule) > 220:
        rule = "Rule: do not call work done until the tests covering your change have passed."
    files = evidence.state(owner.root)["last_edited_files"][:4] if owner.in_git else []
    recent = ("Recently edited: " + ", ".join(files))[:150] if files else ""
    head = "[kerno] Active spec %s: " % spec["slug"][:40]
    room = SUBAGENT_CAP - len(head) - len(rule) - len(recent) - 2
    body = " ".join(spec["summary"].split())
    if len(body) > room:
        body = body[:max(0, room - 3)] + "..."
    return "\n".join(part for part in (head + body, rule, recent) if part)[:SUBAGENT_CAP]


def post_compact(payload: dict) -> int:
    """Claude Code gives PostCompact no way to add context (hooks reference): it only counts here. SessionStart(compact) does the hand-back."""
    started = time.perf_counter()
    _telemetry("post_compact", "seen", started)
    return 0


def pre_compact(payload: dict) -> int:
    started = time.perf_counter()
    cwd = _cwd(payload)
    owner = project.resolve(cwd)
    status, commits, diff = gather.snapshot_facts(cwd)
    data = {"kind": "pre_compact", "label": owner.label, "branch": owner.branch, "at": time.time(), "trigger": payload.get("trigger"),
            "status": status, "commits": commits, "diffstat": diff, "failures": gather.failed_runs(owner.repo_id)}
    data = capsule.redact_obj(data)
    capsule.write(owner.id, "pre_compact", data)
    from kerno import hookconfig
    text = capsule.compaction_instructions(data, hookconfig.cli_prefix())
    sys.stdout.write(text)
    _telemetry("pre_compact", "write", started, len(text))
    _record_event(owner, "pre_compact", payload, "Compaction (%s) on %s. Changed: %s. Recent commits: %s. Failing runs: %s." % (
        data.get("trigger") or "?", owner.branch or owner.label, "; ".join(str(s) for s in (data.get("status") or [])[:8]) or "nothing",
        "; ".join(str(c) for c in (data.get("commits") or [])[:3]) or "-",
        "; ".join("%s" % (f.get("cmd") if isinstance(f, dict) else f) for f in (data.get("failures") or [])[:2]) or "none"), data.get("status"))
    return 0


def session_end(payload: dict) -> int:
    started = time.perf_counter()
    project.DEADLINE = started + SESSION_END_BUDGET
    cwd = _cwd(payload)
    owner = project.resolve(cwd)
    import threading
    box = {}
    worker = threading.Thread(target=lambda: box.__setitem__("status", gather.status_lines(cwd)), daemon=True)
    worker.start()                                            # the git call (~140 ms on Windows) overlaps with the database read below
    failures = gather.failed_runs(owner.repo_id, 1)
    last = failures[0] if failures else None
    worker.join(max(0.05, project.DEADLINE - time.perf_counter()))
    data = {"kind": "session_end", "label": owner.label, "branch": owner.branch, "at": time.time(), "reason": payload.get("reason"),
            "status": box.get("status", []),
            "last_failure": ('#%s exit=%s %s' % (last["id"], last["exit"], str(last["cmd"])[:90])) if last else "",
            "duration_ms": round((time.perf_counter() - started) * 1000, 1)}
    capsule.write(owner.id, "session_end", data)
    _reset_pressure(payload, final=True)
    _telemetry("session_end", "write", started)
    _record_event(owner, "session_end", payload, "Session ended (%s) on %s. Uncommitted: %s. Last failing run: %s." % (
        payload.get("reason") or "?", owner.branch or owner.label, "; ".join(str(s) for s in (data.get("status") or [])[:8]) or "nothing", data.get("last_failure") or "none"), data.get("status"))
    _maintain(project.DEADLINE - time.perf_counter())
    return 0


def _maintain(seconds_left: float) -> bool:
    """Database hygiene when there is time for it. Fail-open: a busy or broken database only means "not this time"."""
    if seconds_left < 0.3:
        return False
    try:
        from kerno import db
        conn = db.connect()
        try:
            conn.execute("PRAGMA busy_timeout=100")        # never wait on another process inside the SessionEnd budget
            db.checkpoint_and_prune(conn)
        finally:
            conn.close()
        return True
    except Exception:
        return False


def _record_event(owner, kind: str, payload: dict, summary: str, status) -> bool:
    """Index the lifecycle summary for ``kerno query --scope events`` (repo_id isolated, redacted, best effort)."""
    try:
        from kerno.memory import events
        files = " ".join(str(s).split(" ", 1)[-1] for s in (status or [])[:12])
        return events.record(owner.repo_id, kind, summary, files, str(payload.get("session_id") or ""))
    except Exception:
        return False


def _reset_pressure(payload: dict, final: bool = False) -> bool:
    try:
        from kerno import pressure
        return pressure.forget(payload.get("session_id"))
    except Exception:
        return False
