"""PostToolUse handler: shrink big Bash output AFTER the tool ran (verified live: Claude Code applies ``updatedToolOutput`` with no extra turn,
see the hooks reference) and mask secrets in what the model will see.

Why after, not before: rewriting the command (PreToolUse ``updatedInput``) is invisible to the model, which then thrashes (D4: 7 turns), and Auto
Mode may deny hook-edited calls. Output replacement is transparent: a one-line ``[kerno:...]`` header says what happened and names the unfold command.

Two regimes (observed live):
* raw output < ~30K chars: the model sees our text in full.
* raw output >= ~30K chars: Claude Code saves the full output to a file (``tool_response.persistedOutputPath``) and shows the model only the first ~2 KB
  of whatever text the hook returned. So the header goes FIRST (it would be cut off at the end), the text becomes a compact digest (critical lines + tail),
  and the store gets the FULL file, not the 30K-truncated stdout the hook receives.

Never lost: the ``EXIT_CODE=N`` line the shell wrapper appends (D3), critical lines (error/FAIL/Traceback...). Small outputs with no secret-looking
token return without importing ``re``.
"""

from __future__ import annotations

import os
import sys
import time

from kerno import config

DEFAULT_MIN_CHARS = 2500
CODE_READ_LIMIT = 30000          # about what Claude Code itself shows; a deliberate read below this reaches the model whole
_READERS = ("cat", "sed", "head", "tail", "grep", "egrep", "rg", "awk", "nl", "type", "get-content", "select-string", "gc", "sls")
_GIT_READERS = ("show", "diff", "blame", "grep")
_NEUTRAL = ("cd", "echo", "printf", "wc", "sort", "uniq", "cut", "tr", "true", "set-location", "select-object")


def _read_limit() -> int:
    try:
        value = int(os.environ.get("KERNO_CODE_READ_FOLD_BYTES", "0"))
    except ValueError:
        return CODE_READ_LIMIT
    return value if value > 0 else CODE_READ_LIMIT


def is_code_read(command: str) -> bool:
    """True when every part of the command only reads or reshapes text and at least one part is a reader. A test run piped into ``tail`` is not
    a code read (its first part runs something), and neither is reading a ``.log`` file. Quoted separators are not parsed: that errs towards folding."""
    if ".log" in command.lower():
        return False
    text = command.replace("2>&1", " ")
    for separator in ("&&", "||", ";", "\n"):
        text = text.replace(separator, "|")
    found = False
    for part in text.split("|"):
        words = part.split()
        while words and "=" in words[0] and not words[0].startswith("-"):
            words = words[1:]                                        # leading VAR=value
        if not words:
            continue
        name = words[0].strip("\"'").replace("\\", "/").rsplit("/", 1)[-1].lower()
        if name == "git":
            rest = words[1:]
            while rest and rest[0].startswith("-"):
                rest = rest[2:] if rest[0] in ("-C", "-c") else rest[1:]
            if not rest or rest[0] not in _GIT_READERS:
                return False
            found = True
        elif name in _READERS:
            found = True
        elif name not in _NEUTRAL:
            return False
    return found
PREVIEW_BUDGET = 1800                  # the harness shows ~2 KB of a persisted output; stay under it so the whole digest is visible
MAX_FILE_BYTES = 20 * 1024 * 1024
_SECRET_HINTS = ("sk-", "aiza", "ghp_", "gho_", "ghu_", "ghs_", "ghr_", "github_pat_", "gsk_", "akia", "asia", "xox", "eyj", "private key", "bearer ",
                 "basic ", "://", "password", "passwd", "secret", "token", "api_key", "apikey", "api-key", "credential")


def _min_chars() -> int:
    try:
        return max(500, int(os.environ.get("KERNO_COMPRESS_MIN", DEFAULT_MIN_CHARS)))
    except ValueError:
        return DEFAULT_MIN_CHARS


def _exit_code_line(text: str) -> str:
    for line in reversed(text.splitlines()[-6:]):
        if line.startswith("EXIT_CODE="):
            return line
    return ""


def _is_kerno_command(command: str) -> bool:
    """``kerno run`` / ``kerno query`` output is already folded (and capped): never fold it again."""
    low = command.lower()
    return ("kerno" in low) and any(mark in low for mark in (" query", " run ", " run--", " search", " map", " sym ", " doctor", " spec ", " audit", " budget", " rules ", " scout", " critique", " eye ", " distill", " worktree-info", " session ", " impact", " demo"))


def _read_persisted(path):
    """Full raw output Claude Code saved for oversized results; None if absent or unreadable."""
    try:
        if not path or not os.path.isfile(path) or os.path.getsize(path) > MAX_FILE_BYTES:
            return None
        with open(path, "rb") as fh:
            return fh.read().decode("utf-8", errors="replace")
    except OSError:
        return None


def _digest(header: str, raw: str, summarizers) -> str:
    """Compact text for the ~2 KB preview regime: header, size line, critical lines, tail (EXIT_CODE lives in the tail)."""
    lines = raw.splitlines()
    critical, seen = [], set()
    for line in lines:
        key = line.strip()
        if key and key not in seen and summarizers.CRIT.search(line) and not summarizers._ZERO.search(line):
            seen.add(key)
            critical.append(line.strip()[:150])
    parts = [header, "[%d lines, %d bytes total; the middle is not shown]" % (len(lines), len(raw.encode("utf-8", "replace")))]
    if critical:
        parts.append("[critical lines]")
        parts.extend(critical[:10])
        if len(critical) > 10:
            parts.append("[... %d more critical lines: unfold ...]" % (len(critical) - 10))
    parts.append("[tail]")
    parts.extend(line[:150] for line in lines[-6:])
    text = "\n".join(parts)
    return text if len(text) <= PREVIEW_BUDGET else text[:PREVIEW_BUDGET - 3] + "..."


def shrink(stdout: str, command: str, min_chars: int, cwd=None, persisted_path=None):
    """Return the replacement stdout, or None to leave the output alone."""
    persisted_raw = _read_persisted(persisted_path)
    raw = persisted_raw if persisted_raw is not None else stdout
    big = len(raw) >= min_chars or persisted_raw is not None
    low = stdout.lower()
    if _is_kerno_command(command) or (not big and not any(hint in low for hint in _SECRET_HINTS)):
        return None
    from kerno.runner import summarizers
    if persisted_raw is None and len(raw) < _read_limit() and is_code_read(command):
        clean = summarizers.redactor.redact(stdout)                   # secrets are still masked; not one line is dropped
        return None if clean == stdout else "[kerno: secrets masked, nothing else changed]\n" + clean
    result = summarizers.compress(raw, command, frame=False, raw_hint="{UNFOLD}")
    if not result.compressed:
        return None
    body, _, note = result.text.rpartition("\n")          # compress() appends its one-line note last; the header goes first
    if not note.startswith("[kerno:"):
        body, note = result.text, ""
    if big:
        note = note.replace("{UNFOLD}", _unfold_hint(raw, command, result, cwd))
    else:
        note = note.replace(" · unfold: {UNFOLD}", "")        # redaction-only change: nothing was hidden, nothing to unfold
    text = (note + "\n" + body) if note else body
    if persisted_raw is not None and len(text) > PREVIEW_BUDGET:
        text = _digest(note, summarizers.redactor.redact(raw), summarizers)
    exit_line = _exit_code_line(raw)
    if exit_line and exit_line not in text:
        text = text + "\n" + exit_line
    if text == stdout or ("***REDACTED***" not in text and len(text.encode("utf-8", "replace")) >= len(stdout.encode("utf-8", "replace"))):
        return None                      # never make an output longer unless it hides a secret (observed live: a 373-byte output grew to 446 with our header)
    return _true_size(text)


def _true_size(text: str) -> str:
    """The header reports raw->shown bytes; after a digest the shown size changed, so make the header say what the model actually received."""
    first, sep, rest = text.partition("\n")
    head, arrow, tail = first.partition("->")
    number, space, after = tail.partition(" bytes")
    if not (arrow and space and number.isdigit()):
        return text
    size = len(text.encode("utf-8", "replace"))
    for _ in range(4):                                  # the number is part of the text it measures: iterate to a fixed point
        candidate = head + "->" + str(size) + " bytes" + after + sep + rest
        measured = len(candidate.encode("utf-8", "replace"))
        if measured == size:
            return candidate
        size = measured
    return candidate


def _unfold_hint(raw, command, result, cwd) -> str:
    """Store the raw output (redacted) and return the command that brings hidden lines back; a store failure degrades to a plain note."""
    from kerno.runner import store
    run_id = store.save_run(command, None, raw, result.out_bytes, result.kind, source="hook", cwd=cwd)
    if run_id is None:
        return "full output not saved"
    from kerno import hookconfig
    return '%s query "<term>" --id %d (or --lines A-B)' % (hookconfig.cli_prefix(), run_id)


def _fold(payload: dict):
    """(response, new stdout) when this Bash result should be replaced, else None."""
    response = payload.get("tool_response")
    if payload.get("tool_name") != "Bash" or not isinstance(response, dict) or not isinstance(response.get("stdout"), str):
        return None
    if response.get("isImage") or response.get("interrupted"):
        return None
    started = time.perf_counter()
    stdout = response["stdout"]
    tool_input = payload.get("tool_input")
    cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) else None
    persisted = response.get("persistedOutputPath") if isinstance(response.get("persistedOutputPath"), str) else None
    command = str((tool_input or {}).get("command") or "") if isinstance(tool_input, dict) else ""
    text = shrink(stdout, command, _min_chars(), cwd, persisted)
    if text is None:
        if persisted is None and _min_chars() <= len(stdout) < _read_limit() and is_code_read(command):
            _count_whole_read(len(stdout))
        return None
    from kerno.shield import redactor        # already loaded by shrink() whenever it compressed
    _telemetry(len(stdout.encode("utf-8", "replace")), len(text.encode("utf-8", "replace")), (time.perf_counter() - started) * 1000, text.count(redactor.MASK) - stdout.count(redactor.MASK))
    return response, text


def _count_whole_read(size: int) -> bool:
    """A big deliberate code read that reached the model whole: the field report weighs this against what folding saved."""
    try:
        from kerno import db
        return db.record_telemetry("post_tool", "code_read_whole", bytes_in=size)
    except Exception:
        return False


def handle(payload: dict) -> int:
    if config.profile() == "minimal":
        return 0
    off = config.disabled()
    if payload.get("tool_name") in ("Edit", "Write", "NotebookEdit", "MultiEdit") and "evidence_gate" not in off:
        _record_edit(payload)
    folded = None if "post_fold" in off else _fold(payload)
    advice = None if "compact_nudge" in off else _advice(payload)
    if config.profile() == "strict" and payload.get("tool_name") == "Grep" and "grep_nudge" not in off:
        hint = _grep_hint(payload)
        if hint:
            advice = (advice + "\n" + hint) if advice else hint
    if folded is None and advice is None:
        return 0
    output = {"hookEventName": "PostToolUse"}
    if folded is not None:
        output["updatedToolOutput"] = dict(folded[0], stdout=folded[1])
    if advice is not None:
        output["additionalContext"] = advice
    import json
    sys.stdout.write(json.dumps({"hookSpecificOutput": output}))
    return 0


def _grep_hint(payload: dict):
    """Strict profile only: once per session, after the SECOND broad Grep for a name, mention ``kerno sym``. A hint, never a block, no extra turn."""
    try:
        tool_input = payload.get("tool_input")
        if not isinstance(tool_input, dict) or tool_input.get("glob") or tool_input.get("type"):
            return None
        pattern = str(tool_input.get("pattern") or "")
        where = str(tool_input.get("path") or "")
        cwd = str(payload.get("cwd") or "")
        if where not in ("", ".") and os.path.normcase(os.path.normpath(where)) != os.path.normcase(os.path.normpath(cwd or ".")):
            return None                       # a narrowed search is fine
        if not (3 <= len(pattern) <= 60 and pattern.replace("_", "a").isalnum()):
            return None                       # only a plain identifier is something `sym` answers
        from kerno import pressure
        session = "".join(ch for ch in str(payload.get("session_id") or ("wt-" + pressure.scope_of(cwd or None))) if ch.isalnum() or ch in "-_")[:80]
        state = os.path.join(config.home_str(), "pressure", session + ".grep")
        try:
            with open(state, "rb") as fh:
                count = int(fh.read(8) or b"0")
        except (OSError, ValueError):
            count = 0
        if count >= 2:
            return None
        os.makedirs(os.path.dirname(state), exist_ok=True)
        with open(state, "w", encoding="ascii") as fh:
            fh.write(str(count + 1))
        if count != 1:
            return None
        from kerno import hookconfig
        return "[kerno] Tip: `%s sym %s` returns the definition, signature and call sites in one compact answer." % (hookconfig.cli_prefix(), pattern)
    except Exception:
        return None             # advisory only


def _record_edit(payload: dict) -> bool:
    try:
        from kerno import evidence
        tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
        cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) else None
        return evidence.record_edit(str(tool_input.get("file_path") or tool_input.get("notebook_path") or ""), cwd,
                                    session_id=str(payload.get("session_id") or ""))
    except Exception:
        return False        # evidence is best effort: it must never affect an edit


def _advice(payload: dict):
    """One calm compaction nudge, only when a pressure threshold was just crossed (see ``kerno.pressure``)."""
    try:
        from kerno import pressure
        return pressure.advise(payload)
    except Exception:
        return None             # advisory only: never let it affect a tool result


def _telemetry(bytes_in: int, bytes_out: int, duration_ms: float = 0.0, masked: int = 0) -> bool:
    """Numbers only. ``shield/redact`` rows carry the count of secrets masked by the fold in ``bytes_in``."""
    try:
        from kerno import db
        if masked > 0:
            db.record_telemetry("shield", "redact", bytes_in=masked)
        return db.record_telemetry("post_tool", "compress", bytes_in=bytes_in, bytes_out=bytes_out, duration_ms=duration_ms)
    except Exception:
        return False            # telemetry is best effort
