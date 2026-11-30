"""Context pressure meter and a spam-free compaction nudge.

* Window size, first match wins: ``KERNO_CONTEXT_WINDOW`` (or ``KERNO_WINDOW_TOKENS``); ``CLAUDE_CODE_DISABLE_1M_CONTEXT`` -> 200,000; observed context
  above 200,000 or ``[1m]`` in the configured model -> 1,000,000; the transcript's model id is one Claude Code runs at 1M without a suffix (Fable and
  Mythos, Sonnet 5+, Haiku 5.5+, Opus 4.7+) -> 1,000,000; else 200,000. The model rule matters after a compaction, when usage alone looks like 200K.
* Observed context: ``context_tokens`` when the payload carries it, else the last assistant ``usage`` in the tail of the session transcript (input +
  cache creation + cache read + output). No usage -> no percentage is claimed and nothing is said.
* Thresholds: suggest at 70%, firm at 75%, of whichever window applies.
* Focus note: on a window of 1M or more, ONE calm line per session when context is seen just past 200,000 tokens (200K..250K, about 20%);
  models that run at 200K never see it.
* Nudge: at most once per threshold per session and window regime, returned as PostToolUse ``additionalContext`` (one calm line with the real percentage
  and both numbers). The "suggest" nudge is HELD until a phase boundary so it never lands in the middle of editing code: the first Edit/Write after an
  exploration streak (3+ Read/Grep/Glob), or a ``kerno run`` that went fail -> pass (``mark_boundary``). The firm nudge is never held. State lives in
  ``<KERNO_HOME>/pressure/<session>.json``; compaction, /clear and SessionEnd forget it, and a drop below 35% of the window re-arms it.

Imports stay light (no ``re``/``json``/``pathlib``): this runs after every tool call.
"""

from __future__ import annotations

import os

BASE_WINDOW = 200_000
BIG_WINDOW = 1_000_000
THRESHOLDS = (70, 75)
REARM_BELOW = 35
QUIET_BELOW = (THRESHOLDS[0] - 10) * BASE_WINDOW // 100        # under this no window can be near a threshold: nothing else is looked at
FOCUS_TOKENS = 200_000
FOCUS_UNTIL = 250_000          # a note about crossing the mark; a session first seen far beyond it is left alone
READ_TOOLS = ("Read", "Grep", "Glob")
EDIT_TOOLS = ("Edit", "Write", "NotebookEdit", "MultiEdit")
EXPLORATION_STREAK = 3
TAIL_BYTES = (65_536, 262_144)                                 # the small tail almost always holds the last usage line


def _env_window() -> int:
    for name in ("KERNO_CONTEXT_WINDOW", "KERNO_WINDOW_TOKENS"):
        try:
            value = int(os.environ.get(name, "0"))
        except ValueError:
            continue
        if value > 0:
            return value
    return 0


def native_1m(model) -> bool:
    """Model ids Claude Code runs with a 1M window without a ``[1m]`` suffix (code.claude.com/docs/en/model-config, read 2026-11-30)."""
    if not isinstance(model, str) or "claude-" not in model:
        return False
    parts = model.split("claude-", 1)[1].split("[")[0].split("-")
    if parts[0] in ("fable", "mythos"):
        return True
    numbers = []
    for part in parts[1:3]:
        if not (part.isdigit() and len(part) <= 2):            # a date suffix is not a minor version
            break
        numbers.append(int(part))
    if not numbers:
        return False
    version = (numbers[0], numbers[1] if len(numbers) > 1 else 0)
    first = {"sonnet": (5, 0), "haiku": (5, 5), "opus": (4, 7)}.get(parts[0])
    return first is not None and version >= first


def _settings(cwd) -> dict:
    """``model`` and the 1M switch from the environment and the user and project settings files (nearest wins)."""
    from kerno import fastjson
    found = {"model": os.environ.get("ANTHROPIC_MODEL", ""), "disable": os.environ.get("CLAUDE_CODE_DISABLE_1M_CONTEXT", "")}
    config_dir = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
    paths = [os.path.join(cwd, ".claude", name) for name in ("settings.local.json", "settings.json")] if cwd else []
    for path in paths + [os.path.join(config_dir, "settings.json")]:
        try:
            with open(path, "rb") as fh:
                data = fastjson.loads(fh.read(1_000_000).decode("utf-8", errors="replace"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        env = data.get("env") if isinstance(data.get("env"), dict) else {}
        found["model"] = found["model"] or str(data.get("model") or env.get("ANTHROPIC_MODEL") or "")
        found["disable"] = found["disable"] or str(env.get("CLAUDE_CODE_DISABLE_1M_CONTEXT") or "")
    return found


def window_tokens(observed=None, model=None, cwd=None) -> int:
    override = _env_window()
    if override:
        return override
    settings = _settings(cwd)
    if settings["disable"].strip().lower() not in ("", "0", "false"):
        return BASE_WINDOW
    if (observed or 0) > BASE_WINDOW or "[1m]" in (settings["model"] + str(model or "")).lower() or native_1m(model or settings["model"]):
        return BIG_WINDOW
    return BASE_WINDOW


def thresholds_for(window: int):
    return THRESHOLDS


def _usage_total(usage) -> int:
    total = 0
    for key in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens"):
        value = usage.get(key)
        if isinstance(value, int):
            total += value
    return total


def _last_usage(path: str):
    """(tokens, model) of the last main-chain assistant message, reading only the end of the file."""
    from kerno import fastjson
    for tail_bytes in TAIL_BYTES:
        try:
            with open(path, "rb") as fh:
                fh.seek(0, os.SEEK_END)
                size = fh.tell()
                fh.seek(max(0, size - tail_bytes))
                tail = fh.read().decode("utf-8", errors="replace")
        except OSError:
            return None, None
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
                    return total, message.get("model")
        if size <= tail_bytes:
            break
    return None, None


def observed(payload: dict):
    """(tokens or None, model id or None)."""
    direct = payload.get("context_tokens")
    model = payload.get("model") if isinstance(payload.get("model"), str) else None
    if isinstance(direct, int) and direct > 0:
        return direct, model
    path = payload.get("transcript_path")
    if not isinstance(path, str) or not path:
        return None, model
    total, seen_model = _last_usage(path)
    return total, seen_model or model


def observed_tokens(payload: dict):
    return observed(payload)[0]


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


def message(percent: int, tokens: int, window: int, critical: bool = False) -> str:
    where = "[kerno] Context is at ~%d%% (%s of %s tokens)." % (percent, _fmt(tokens), _fmt(window))
    if critical:
        return where + " Wrap up the current step, then /compact to keep the same task or /clear to start a new one."
    return where + " This is a good boundary (a step finished): run /compact before starting something new."


def _kind(tool) -> str:
    return "read" if tool in READ_TOOLS else ("edit" if tool in EDIT_TOOLS else "other")


def focus_note(tokens: int, window: int, session_id) -> str:
    """The one-time note for long contexts on a big window, else "". The marker file outlives compaction, so it is said once per session."""
    if not FOCUS_TOKENS <= tokens < FOCUS_UNTIL or window < BIG_WINDOW or tokens * 100 >= THRESHOLDS[0] * window:
        return ""
    marker = _state_path(session_id)[:-len(".json")] + ".focus"
    if os.path.exists(marker):
        return ""
    from kerno import platform_io
    try:
        platform_io.atomic_write_text(marker, "1")
    except OSError:
        return ""
    return "[kerno] Context ~%s / %s (%d%%) \u2014 consider /clear or kerno session save before switching tasks." % (
        _fmt(tokens), _fmt(window).replace(".0M", "M"), tokens * 100 // window)


def advise(payload: dict):
    """One calm line at the right moment, else None. Never raises. See the module docstring for the phase-boundary rule."""
    tokens, model = observed(payload)
    if not tokens:
        return None
    session_id = payload.get("session_id")
    if session_id and tokens < QUIET_BELOW:
        idle = _load(session_id)
        if not idle.get("pending") and not idle.get("fired"):
            return None                                    # hot path: no settings or project lookup far from any threshold
    cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) else None
    window = window_tokens(tokens, model, cwd)
    levels = thresholds_for(window)
    percent = tokens * 100 / window
    scope = scope_of(cwd)
    session_id = session_id or ("wt-" + scope)
    note = focus_note(tokens, window, session_id)
    if note:
        return note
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
            message_out = message(int(percent), tokens, window, critical)
            fired = sorted(set(fired) | {t for t in levels if t <= top})
            pending = 0
        else:
            pending = top                                  # held until a phase boundary (or the critical level)
    elif pending and boundary and pending not in fired:
        message_out = message(int(percent), tokens, window, False)
        fired = sorted(set(fired) | {t for t in levels if t <= pending})
        pending = 0
    _save(session_id, {"window": window, "fired": fired, "pending": pending, "reads": reads, "kind": kind, "seen": stamp or int(state.get("seen", 0))})
    return message_out
