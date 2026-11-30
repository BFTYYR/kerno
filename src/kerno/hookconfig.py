"""Build and validate the ``hooks`` block Kerno writes into a Claude Code settings file.

``COMMAND_HANDLER_KEYS`` mirrors the command-handler fields listed in the Claude Code hooks reference (fetched 2026-11-29). The validator is
deliberately strict (unknown key = error): unknown keys are what produces the red warning wall on startup. Update the constants, the JSON
schema in ``schemas/`` and the test together when the reference changes.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Dict, List, Optional

COMMAND_HANDLER_KEYS = ("type", "if", "command", "args", "timeout", "statusMessage", "once", "async", "asyncRewake", "shell", "onFailure")
MATCHER_GROUP_KEYS = ("matcher", "hooks")
TOP_LEVEL_KEYS = ("hooks",)
# One entry path for a source checkout and for pip / pipx installs. ``bin/kerno_hook.py`` remains as a thin wrapper for older installations.
PACKAGE_ENTRY = Path(__file__).resolve().parent / "hooks" / "entry.py"
ENTRY = PACKAGE_ENTRY
CLI_ENTRY = Path(__file__).resolve().parents[2] / "bin" / "kerno_cli.py"
TOOL_MATCHER = "Bash|PowerShell|Read|Edit|Write|NotebookEdit"
POST_MATCHER = "Bash|PowerShell|Read|Edit|Write|NotebookEdit|Grep|Glob"      # Bash: fold output; every listed tool: context-pressure nudge


def _slashes(path) -> str:
    """Forward slashes. ``as_posix`` alone leaves a Windows drive path untouched when this runs on Linux or macOS."""
    text = Path(path).as_posix()
    return text.replace("\\", "/") if text[1:3] == ":\\" else text


def hook_command(event: str, interpreter: Optional[str] = None, entry: Optional[Path] = None, profile: Optional[str] = None) -> str:
    """Plain string command (shell form). Forward slashes: backslashes are escape characters in Git Bash, and Windows Python accepts ``/``.
    ``-I -S``: isolated + no ``site`` import; Kerno is pure stdlib so it needs neither site-packages nor user site (and starts faster)."""
    py = _slashes(interpreter or sys.executable)
    script = _slashes(entry or ENTRY)
    suffix = " --profile=%s" % profile if profile in ("minimal", "strict") else ""        # standard is the default: no flag, shortest command
    return '"%s" -I -S "%s" %s%s' % (py, script, event, suffix)


def render(interpreter: Optional[str] = None, entry: Optional[Path] = None, profile: Optional[str] = None) -> Dict:
    def handler(event: str, timeout) -> Dict:
        return {"type": "command", "command": hook_command(event, interpreter, entry, profile), "timeout": timeout}
    full = {
        "SessionStart": [{"hooks": [handler("session-start", 5)]}],
        "UserPromptSubmit": [{"hooks": [handler("user-prompt", 5)]}],
        "PreToolUse": [{"matcher": TOOL_MATCHER, "hooks": [handler("pre-tool", 5)]}],
        "PostToolUse": [{"matcher": POST_MATCHER, "hooks": [handler("post-tool", 10)]}],
        "PreCompact": [{"hooks": [handler("pre-compact", 10)]}],
        "SessionEnd": [{"hooks": [handler("session-end", 1.5)]}],     # the SessionEnd budget is 1.5 s for every hook together; Kerno self-limits to 1.0 s
        "Stop": [{"hooks": [handler("stop", 10)]}],
        "SubagentStart": [{"hooks": [handler("subagent-start", 5)]}],
        "PostCompact": [{"hooks": [handler("post-compact", 5)]}],
    }
    if profile == "minimal":
        full = {"PreToolUse": full["PreToolUse"]}      # minimal = the shield only
    return {"hooks": full}


def validate(config: object) -> List[str]:
    """Return a list of problems (empty = valid)."""
    errors: List[str] = []
    if not isinstance(config, dict):
        return ["root must be an object"]
    for key in config:
        if key not in TOP_LEVEL_KEYS:
            errors.append("unknown top-level key %r" % key)
    events = config.get("hooks")
    if not isinstance(events, dict):
        return errors + ["'hooks' must be an object"]
    for event, groups in events.items():
        if not isinstance(groups, list) or not groups:
            errors.append("%s: must be a non-empty array" % event)
            continue
        for group in groups:
            if not isinstance(group, dict):
                errors.append("%s: matcher group must be an object" % event)
                continue
            for key in group:
                if key not in MATCHER_GROUP_KEYS:
                    errors.append("%s: unknown matcher-group key %r" % (event, key))
            for handler in group.get("hooks") or []:
                if not isinstance(handler, dict):
                    errors.append("%s: handler must be an object" % event)
                    continue
                for key in handler:
                    if key not in COMMAND_HANDLER_KEYS:
                        errors.append("%s: unknown handler key %r" % (event, key))
                if handler.get("type") != "command":
                    errors.append("%s: Kerno only registers command handlers" % event)
                if not isinstance(handler.get("command"), str) or not handler.get("command"):
                    errors.append("%s: 'command' must be a plain non-empty string (no argv array)" % event)
                if "timeout" in handler and not isinstance(handler["timeout"], (int, float)):
                    errors.append("%s: 'timeout' must be a number" % event)
            if not group.get("hooks"):
                errors.append("%s: matcher group has no handlers" % event)
    return errors


def dumps(config: Dict) -> str:
    return json.dumps(config, indent=2, ensure_ascii=False)


def absolute_cli() -> str:
    """The CLI as a command that works without PATH (the Windows desktop app does not get the PowerShell PATH): quoted full interpreter + script paths."""
    if not CLI_ENTRY.exists():
        return '"%s" -m kerno' % Path(sys.executable).as_posix()
    return '"%s" "%s"' % (Path(sys.executable).as_posix(), CLI_ENTRY.as_posix())


def cli_prefix() -> str:
    """How the model should invoke the CLI in a footer: plain ``kerno`` if it is on PATH, otherwise the interpreter + script path (no install needed)."""
    import shutil
    if shutil.which("kerno"):
        return "kerno"
    return absolute_cli()                 # from an installed wheel there is no bin/ script: that form is ``python -m kerno``
