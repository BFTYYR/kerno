"""``kerno run -- <command>``: run, keep the exit code, redact, fold, store the raw output for later unfolding.

Why this exists next to the PostToolUse hook: a command that exits non-zero fires ``PostToolUseFailure`` in Claude Code, which cannot replace the
output (docs/KANITLAR.md D7); the harness only truncates it to ~10 KB in the middle. ``kerno run`` folds INSIDE the command, so a failing
``pytest`` run reaches the model as a short summary (plus the failure details) with its exit code intact, and the full log stays queryable.

Every run is recorded (also short ones): the exit code is the evidence behind ``kerno.instincts`` (fail -> fix -> pass of the same command).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from typing import List, Optional

from kerno import config
from kerno.shield import redactor

DEFAULT_TIMEOUT = 600
DEFAULT_MAX_CHARS = 2500
TIMEOUT_EXIT = 124            # same convention as coreutils `timeout`
_CMD_UNSAFE = set('&|<>^%"\r\n')
RAW_CAP = 50 * 1024 * 1024    # bytes read from the child; beyond this the rest is dropped


class Recorded:
    """Outcome of one recorded run."""
    __slots__ = ("code", "raw", "summary", "run_id", "kind", "folded", "raw_bytes", "summary_bytes", "duration_ms")

    def __init__(self, code, raw, summary, run_id, kind, folded, raw_bytes, summary_bytes, duration_ms):
        self.code, self.raw, self.summary, self.run_id, self.kind = code, raw, summary, run_id, kind
        self.folded, self.raw_bytes, self.summary_bytes, self.duration_ms = folded, raw_bytes, summary_bytes, duration_ms


def resolve(argv: List[str]) -> List[str]:
    """Resolve the executable (Windows .cmd/.bat shims need ``cmd.exe /c``; unsafe metacharacters are refused, never escaped)."""
    exe = shutil.which(argv[0]) or argv[0]
    if os.name == "nt" and exe.lower().endswith((".cmd", ".bat")):
        if any(ch in _CMD_UNSAFE for part in argv[1:] for ch in part):
            raise ValueError("arguments contain cmd.exe metacharacters; run it with --shell instead")
        return [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/c", exe] + argv[1:]
    return [exe] + argv[1:]


def _kill_tree(proc: "subprocess.Popen") -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=10)
    else:
        import signal
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except OSError:
            proc.kill()


def execute(argv: Optional[List[str]] = None, shell_command: Optional[str] = None, timeout: float = DEFAULT_TIMEOUT, cwd: Optional[str] = None,
            extra_env: Optional[dict] = None):
    """Run the command; returns ``(exit_code, merged_output_text, duration_ms)``. stdout and stderr are merged in order."""
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8", LC_ALL=os.environ.get("LC_ALL", "C.UTF-8"))
    env.update(extra_env or {})
    kwargs = {"stdout": subprocess.PIPE, "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL, "env": env, "cwd": cwd}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    started = time.perf_counter()
    try:
        if shell_command is not None:
            proc = subprocess.Popen(shell_command, shell=True, **kwargs)  # kerno: ignore (explicit --shell flag: the user supplied one command string)
        else:
            proc = subprocess.Popen(resolve(argv), **kwargs)
    except (FileNotFoundError, PermissionError, ValueError, NotADirectoryError) as exc:
        return 127, "kerno run: cannot start %r: %s\n" % ((argv or [shell_command])[0], exc), 0.0
    timed_out = False
    try:
        data, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_tree(proc)
        data, _ = proc.communicate()
    text = data[:RAW_CAP].decode("utf-8", errors="replace")
    code = TIMEOUT_EXIT if timed_out else proc.returncode
    if timed_out:
        text += "\n[kerno run: timed out after %ss; process tree killed]" % timeout
    return code, text, (time.perf_counter() - started) * 1000


def _prove(cwd, command_norm: str, code: int, started_at: float) -> bool:
    """A test or lint command that passed is evidence; one that failed withdraws it and counts against a rule that was meant to prevent that."""
    try:
        from kerno import evidence, project
        from kerno.instincts import engine
        if code not in engine.IGNORED_EXITS and code != 0:
            engine.recurrence(project.resolve(cwd).repo_id, command_norm)
        if not evidence.is_proving_command(command_norm):
            return False
        if code != 0:
            return evidence.record_red(cwd)
        evidence.record_tests(cwd, command_norm)
        return evidence.record_green(cwd, command_norm, started_at)
    except Exception:
        return False        # bookkeeping must never change an exit code


def run_recorded(argv: Optional[List[str]] = None, shell_command: Optional[str] = None, timeout: float = DEFAULT_TIMEOUT,
                 max_chars: int = DEFAULT_MAX_CHARS, cwd: Optional[str] = None, path: Optional[str] = None, prove: bool = True) -> Recorded:
    """Execute, redact, fold when big, store the run (always) and let the instinct engine look at fail -> pass pairs. Does not print."""
    import time
    started_at = time.time()
    code, raw, duration = execute(argv, shell_command, timeout, cwd)
    raw = redactor.redact(raw)                      # redact first: both the printed and the stored text
    shown = shell_command if shell_command is not None else " ".join(argv or [])
    raw_bytes = len(raw.encode("utf-8", "replace"))
    summary, kind, folded = raw, "plain", False
    if len(raw) > max_chars:
        from kerno.runner import summarizers
        result = summarizers.compress(raw, shown, frame=False)
        summary, kind, folded = (result.text if result.compressed else raw), result.kind, result.compressed
    from kerno.instincts import engine
    from kerno.runner import store
    norm = engine.norm_command(shown)
    run_id = store.save_run(shown, code, raw, len(summary.encode("utf-8", "replace")), kind, duration_ms=duration, cwd=cwd, path=path, command_norm=norm)
    if run_id is not None and "instinct_observer" not in config.disabled():
        from kerno import pressure
        engine.after_run(store.project_id(cwd), run_id, norm, code, path, scope=pressure.scope_of(cwd))
        if prove:
            _prove(cwd, norm, code, started_at)
    return Recorded(code, raw, summary, run_id, kind, folded, raw_bytes, len(summary.encode("utf-8", "replace")), duration)


def run(argv: Optional[List[str]] = None, shell_command: Optional[str] = None, timeout: float = DEFAULT_TIMEOUT,
        max_chars: int = DEFAULT_MAX_CHARS, cli: str = "kerno", path: Optional[str] = None) -> int:
    rec = run_recorded(argv, shell_command, timeout, max_chars, path=path)
    if len(rec.raw) <= max_chars:
        sys.stdout.write(rec.raw if rec.raw.endswith("\n") or not rec.raw else rec.raw + "\n")
        return rec.code
    if rec.run_id is None:
        sys.stdout.write(rec.summary + "\n[kerno run: store unavailable, full output not saved | exit=%s]\n" % rec.code)
        return rec.code
    footer = "[kerno run #%d | exit=%s | %d -> %d bytes | unfold: %s query \"<term>\" --id %d  or  --id %d --lines A-B]" % (
        rec.run_id, rec.code, rec.raw_bytes, rec.summary_bytes, cli, rec.run_id, rec.run_id)
    sys.stdout.write(rec.summary + "\n" + footer + "\n")
    return rec.code
