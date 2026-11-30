"""Single-process hook dispatcher: one registered command per event, fail-open on everything unexpected.

Fast path imports neither ``json`` nor ``re`` (see ``fastjson``); the guard (and its regexes) load only for events that need them.
Claude Code itself enforces the hook ``timeout`` and treats a timeout as non-blocking, so no in-process watchdog is needed.
Exit codes: 0 allow/no-op, 2 block (PreToolUse only; the Stop gate blocks through its JSON decision). Any internal error exits 0: Kerno must never wedge a session.
"""

from __future__ import annotations

import sys

EVENTS = ("pre-tool", "post-tool", "session-start", "pre-compact", "session-end", "user-prompt", "stop", "subagent-start", "post-compact")      # grows phase by phase; an event with no handler is not registered in hooks.json


def main(argv=None) -> int:
    argv = sys.argv if argv is None else argv
    event = argv[1] if len(argv) > 1 else ""
    for extra in argv[2:]:
        if extra in ("--profile=minimal", "--profile=strict"):       # written by `kerno install --profile`; standard needs no flag
            import os
            os.environ["KERNO_PROFILE"] = extra.split("=", 1)[1]
    try:
        from kerno import platform_io
        platform_io.setup_utf8()
        raw = sys.stdin.read()
        from kerno import fastjson
        payload = fastjson.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            return 0
        if event not in EVENTS:
            return 0
        _stamp(event)
        import time
        started = time.perf_counter()
        try:
            return _route(event, payload)
        finally:
            _count(event, payload, (time.perf_counter() - started) * 1000)
    except Exception as exc:
        _breadcrumb(event, exc)
        return 0


def _route(event: str, payload: dict) -> int:
    if event == "pre-tool":
        from kerno.hooks import pre_tool
        return pre_tool.handle(payload)
    if event in ("session-start", "pre-compact", "session-end", "subagent-start", "post-compact"):
        from kerno.hooks import lifecycle
        return getattr(lifecycle, event.replace("-", "_"))(payload)
    if event == "user-prompt":
        from kerno.hooks import prompt_router
        return prompt_router.handle(payload)
    if event == "stop":
        from kerno.hooks import stop
        return stop.handle(payload)
    from kerno.hooks import post_tool
    return post_tool.handle(payload)


def _count(event: str, payload: dict, ms: float) -> bool:
    """For ``kerno report --field``: one appended line, never a reason to fail."""
    try:
        from kerno import fieldlog, project
        cwd = payload.get("cwd")
        repo_id = project.resolve(cwd).repo_id if isinstance(cwd, str) and cwd and os_isdir(cwd) else ""
        return fieldlog.append("hook", event, ms, repo_id)
    except Exception:
        return False


def os_isdir(path: str) -> bool:
    import os
    return os.path.isdir(path)


def _stamp(event: str) -> bool:
    """``doctor`` shows when a hook last ran at all (the file's modification time). Cheap and best effort."""
    try:
        import os
        from kerno import config
        directory = config.home_str()
        os.makedirs(directory, exist_ok=True)
        with open(os.path.join(directory, "last_hook"), "w", encoding="ascii") as fh:
            fh.write(event)
        return True
    except OSError:
        return False


def _breadcrumb(event, exc) -> bool:
    """Fail-open must not be fail-silent: one line per internal error in ``<KERNO_HOME>/hook_errors.log`` (capped at 64 KB)."""
    try:
        import os
        import time
        from kerno import config
        directory = str(config.home())
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, "hook_errors.log")
        mode = "w" if os.path.exists(path) and os.path.getsize(path) > 65536 else "a"
        with open(path, mode, encoding="utf-8") as fh:
            fh.write("%d %s %s: %s\n" % (time.time(), event, type(exc).__name__, str(exc)[:200]))
        return True
    except Exception:
        return False            # a failing breadcrumb must never turn fail-open into a crash
