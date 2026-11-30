"""Context pressure meter and a spam-free compaction nudge.

* Window size: ``KERNO_WINDOW_TOKENS`` if set; else 200,000; once the OBSERVED context exceeds 200,000 the window is 1,000,000 (a 200K assumption on a
  1M session would shout "100%" for hundreds of thousands of tokens).
* Observed context: ``context_tokens`` when the payload carries it (SessionStart on resume does), else the last assistant ``usage`` found in the tail of
  the session transcript (input + cache creation + cache read + output; verified against ``context_tokens``: 32,600 vs 31-35K).
* Thresholds are locked per window regime: 200K -> suggest at 55% (~110K), critical at 75% (~150K); 1M -> suggest at 35% (~350K), critical at 55% (~550K).
  A 1M session does not wait for 650K.
* Nudge: at most once per threshold per session and window regime, returned as PostToolUse ``additionalContext`` (one calm line). The "suggest" nudge is
  HELD until a phase boundary so it never lands in the middle of editing code: the first Edit/Write after an exploration streak (3+ Read/Grep/Glob),
  or a ``kerno run`` that went fail -> pass (``mark_boundary``). The "critical" nudge is never held. State lives in ``<KERNO_HOME>/pressure/<session>.json``;
  compaction, /clear and SessionEnd forget it, and a drop below 35% of the window re-arms it.

Imports stay light (no ``re``/``json``/``pathlib``): this runs after every tool call.
"""

from __future__ import annotations

import os

BASE_WINDOW = 200_000
BIG_WINDOW = 1_000_000
THRESHOLDS_200K = (55, 75)
THRESHOLDS_1M = (35, 55)
THRESHOLDS = THRESHOLDS_200K            # kept for callers that import the old name
REARM_BELOW = 35
READ_TOOLS = ("Read", "Grep", "Glob")
EDIT_TOOLS = ("Edit", "Write", "NotebookEdit", "MultiEdit")
EXPLORATION_STREAK = 3
TAIL_BYTES = 262_144


def window_tokens(observed=None) -> int:
    try:
        override = int(os.environ.get("KERNO_WINDOW_TOKENS", "0"))
    except ValueError:
        override = 0
    if override > 0:
        return override
    return BIG_WINDOW if (observed or 0) > BASE_WINDOW else BASE_WINDOW


def thresholds_for(window: int):
    return THRESHOLDS_1M if window > 400_000 else THRESHOLDS_200K


def _usage_total(usage) -> int:
    total = 0
    for key in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens"):
        value = usage.get(key)
        if isinstance(value, int):
            total += value
    return total


def observed_tokens(payload: dict):
    direct = payload.get("context_tokens")
    if isinstance(direct, int) and direct > 0:
        return direct
    path = payload.get("transcript_path")
    if not isinstance(path, str) or not path:
        return None
    from kerno import fastjson
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - TAIL_BYTES))
            tail = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return None
    for line in reversed(tail.splitlines()):
        if '"usage"' not in line or '"isSidechain":true' in line.replace(" ", ""):
            continue
        try:
            record = fastjson.loads(line)
        except ValueError:
            continue
        message = record.get("message") if isinstance(record, dict) else None
        if isinstance(message, dict) and record.get("type") == "assistant" and isinstance(message.get("usage"), dict):
            total = _usage_total(message["usage"])
            if total > 0:
                return total
    return None


def _state_path(session_id) -> str:
    from kerno import config
    safe = "".join(ch if (ch.isascii() and (ch.isalnum() or ch in "-_")) else "_" for ch in str(session_id))[:80]
    return os.path.join(config.home_str(), "pressure", safe + ".json")


def _load(session_id) -> dict:
    from kerno import fastjson
    try:
        with open(_state_path(session_id), "rb") as fh:
            state = fastjson.loads(fh.read().decode("utf-8", errors="replace"))
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def _save(session_id, state: dict) -> bool:
    from kerno import platform_io
    try:
        platform_io.atomic_write_text(_state_path(session_id), _dumps(state))
        return True
    except OSError:
        return False


def _dumps(state: dict) -> str:
    return '{"window": %d, "fired": [%s], "pending": %d, "reads": %d, "kind": "%s", "seen": %d}' % (
        int(state.get("window", 0)), ", ".join(str(int(t)) for t in state.get("fired", [])), int(state.get("pending", 0)), int(state.get("reads", 0)),
        "edit" if state.get("kind") == "edit" else ("read" if state.get("kind") == "read" else "other"), int(state.get("seen", 0)))


def scope_of(cwd) -> str:
    """Work tree + branch: the fallback key when there is no session id, and the reach of a ``kerno run`` boundary."""
    try:
        from kerno import project
        return project.resolve(cwd).id
    except (OSError, ValueError):
        return ""


def _boundary_path(scope: str = "") -> str:
    from kerno import config
    safe = "".join(ch if (ch.isascii() and (ch.isalnum() or ch in "-_")) else "_" for ch in scope)[:80]
    return os.path.join(config.home_str(), "pressure", "_boundary" + ("." + safe if safe else ""))


def mark_boundary(scope: str = "") -> bool:
    """Called by ``kerno run`` when a command went fail -> pass: a natural place to compact. ``scope`` limits it to one work tree + branch."""
    from kerno import platform_io
    import time
    try:
        platform_io.atomic_write_text(_boundary_path(scope), "%d" % int(time.time() * 1000))
        return True
    except OSError:
        return False


def _stamp_of(path: str) -> int:
    try:
        with open(path, "rb") as fh:
            return int(fh.read().strip() or 0)
    except (OSError, ValueError):
        return 0


def _boundary_stamp(scope: str = "") -> int:
    return max(_stamp_of(_boundary_path()), _stamp_of(_boundary_path(scope)) if scope else 0)


def forget(session_id) -> bool:
    if not session_id:
        return False
    try:
        os.unlink(_state_path(session_id))
        return True
    except OSError:
        return False


def _fmt(tokens: int) -> str:
    return "%.1fM" % (tokens / 1_000_000) if tokens >= 1_000_000 else "%dK" % round(tokens / 1000)


def message(threshold: int, observed: int, window: int, critical: bool = False) -> str:
    where = "[kerno] Context is at ~%d%% (%s of %s tokens)." % (threshold, _fmt(observed), _fmt(window))
    if critical:
        return where + " Wrap up the current step, then /compact to keep the same task or /clear to start a new one."
    return where + " This is a good boundary (a step finished): run /compact before starting something new."


def _kind(tool) -> str:
    return "read" if tool in READ_TOOLS else ("edit" if tool in EDIT_TOOLS else "other")


def advise(payload: dict):
    """One calm line at the right moment, else None. Never raises. See the module docstring for the phase-boundary rule."""
    observed = observed_tokens(payload)
    if not observed:
        return None
    window = window_tokens(observed)
    levels = thresholds_for(window)
    percent = observed * 100 / window
    session_id = payload.get("session_id")
    if session_id and percent < levels[0] - 10:
        idle = _load(session_id)
        if not idle.get("pending") and not idle.get("fired"):
            return None                                    # hot path: no project lookup (it imports subprocess) far from any threshold
    scope = scope_of(payload.get("cwd") if isinstance(payload.get("cwd"), str) else None)
    session_id = session_id or ("wt-" + scope)
    state = _load(session_id)
    same = state.get("window") == window
    fired = [t for t in state.get("fired", []) if isinstance(t, int)] if same else []
    if percent < REARM_BELOW and (fired or state.get("pending")):
        _save(session_id, {"window": window, "fired": [], "pending": 0, "reads": 0, "kind": "other", "seen": _boundary_stamp(scope)})
        return None
    if percent < levels[0] - 10 and not state.get("pending"):
        return None                                        # far from any threshold: no tracking, no file write on the hot path
    kind = _kind(payload.get("tool_name"))
    reads = int(state.get("reads", 0)) if same else 0
    previous = state.get("kind") if same else "other"
    boundary = kind == "edit" and previous != "edit" and reads >= EXPLORATION_STREAK
    stamp = _boundary_stamp(scope)
    if stamp and stamp != int(state.get("seen", 0)) and same:
        boundary = True
    reads = reads + 1 if kind == "read" else (reads if kind == "other" else 0)
    pending = int(state.get("pending", 0)) if same else 0
    crossed = [t for t in levels if percent >= t and t not in fired]
    message_out = None
    if crossed:
        top = max(crossed)
        critical = top == levels[-1]
        if critical or boundary:
            message_out = message(top, observed, window, critical)
            fired = sorted(set(fired) | {t for t in levels if t <= top})
            pending = 0
        else:
            pending = top                                  # held until a phase boundary (or the critical level)
    elif pending and boundary and pending not in fired:
        message_out = message(pending, observed, window, False)
        fired = sorted(set(fired) | {t for t in levels if t <= pending})
        pending = 0
    _save(session_id, {"window": window, "fired": fired, "pending": pending, "reads": reads, "kind": kind, "seen": stamp or int(state.get("seen", 0))})
    return message_out
