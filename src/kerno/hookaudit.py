"""Problems in the registered Kerno hooks, across the user's and the project's settings files. Used read-only by ``doctor`` and to repair by ``doctor --fix``.

* DUPLICATE: Kerno is registered twice for one event (same file, or user + project), so every call runs it twice. The first registration wins
  (user settings first), later ones are removed.
* DEAD_PATH: the interpreter or the hook script no longer exists.
* HOOK_DRIFT: the script belongs to another Kerno version, or a Kerno-only group has an outdated matcher.
Only Kerno's own handlers are ever changed; a group that also holds the user's handlers keeps its matcher.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import List, Optional

from kerno import __version__, hookconfig, installer

_QUOTED = re.compile(r'"([^"]+)"')
EVENT_ARGS = {"SessionStart": "session-start", "UserPromptSubmit": "user-prompt", "PreToolUse": "pre-tool", "PostToolUse": "post-tool", "PreCompact": "pre-compact", "SessionEnd": "session-end",
              "Stop": "stop", "SubagentStart": "subagent-start", "PostCompact": "post-compact"}


def settings_files(target: Optional[str]) -> List[Path]:
    """User files first (they win), then the project's; each real file once."""
    seen, out = set(), []
    for base in (Path.home(), Path(target).expanduser() if target else Path.cwd()):
        for local in (False, True):
            path = installer.settings_path("project", str(base), local)
            if path.is_file() and str(path.resolve()) not in seen:
                seen.add(str(path.resolve()))
                out.append(path)
    return out


def _dead(command: str) -> bool:
    return any(("/" in p or "\\" in p) and not os.path.exists(os.path.expandvars(p)) for p in _QUOTED.findall(command))


def _other_version(command: str) -> str:
    for part in _QUOTED.findall(command):
        unix = part.replace("\\", "/")
        checkout, packaged = unix.endswith("bin/kerno_hook.py"), unix.endswith("kerno/hooks/entry.py")
        if (checkout or packaged) and os.path.isfile(part):
            try:
                package = Path(part).parent.parent / "src" / "kerno" if checkout else Path(part).parent.parent
                with open(package / "__init__.py", encoding="utf-8") as fh:
                    found = re.search(r'__version__\s*=\s*"([^"]+)"', fh.read())
            except OSError:
                return ""
            return found.group(1) if found and found.group(1) != __version__ else ""
    return ""


def _profile(command: str):
    return next((p for p in ("minimal", "strict") if "--profile=" + p in command), None)


def inspect(target: Optional[str], apply: bool = False):
    """(issues, changed) where ``issues`` is a list of {file, event, kind, detail} and ``changed`` maps a path to the repaired settings dict
    (only filled when ``apply``; nothing is written here)."""
    issues: List[dict] = []
    changed = {}
    claimed = set()
    for path in settings_files(target):
        try:
            settings, newline = installer.load(path)
        except installer.InstallError as exc:
            issues.append({"file": str(path), "event": "-", "kind": "UNREADABLE", "detail": str(exc)})
            continue
        hooks = settings.get("hooks")
        dirty = False
        for event in list(hooks) if isinstance(hooks, dict) else []:
            groups = hooks[event] if isinstance(hooks[event], list) else []
            kept_groups = []
            for group in groups:
                handlers = group.get("hooks") if isinstance(group, dict) else None
                if not isinstance(handlers, list) or event not in EVENT_ARGS:
                    kept_groups.append(group)
                    continue
                kept = []
                for handler in handlers:
                    if not installer.is_kerno(handler):
                        kept.append(handler)
                        continue
                    command = str(handler.get("command", ""))

                    def note(kind, detail):
                        issues.append({"file": str(path), "event": event, "kind": kind, "detail": detail})

                    if event in claimed:
                        note("DUPLICATE", "registered more than once; every %s runs Kerno twice" % event)
                        dirty = True
                        continue
                    claimed.add(event)
                    version = _other_version(command)
                    if _dead(command) or version:
                        note("HOOK_DRIFT" if version else "DEAD_PATH",
                             "hook script is Kerno %s, this is %s" % (version, __version__) if version else "interpreter or hook script does not exist")
                        handler = dict(handler, command=hookconfig.hook_command(EVENT_ARGS[event], profile=_profile(command)))
                        dirty = True
                    kept.append(handler)
                if not kept:
                    continue
                group = dict(group, hooks=kept)
                wanted = (hookconfig.render(profile=_profile(str(kept[0].get("command", "")))).get("hooks", {}).get(event) or [{}])[0].get("matcher")
                if wanted and group.get("matcher") != wanted and any(installer.is_kerno(h) for h in kept):
                    mine_only = all(installer.is_kerno(h) for h in kept)
                    issues.append({"file": str(path), "event": event, "kind": "HOOK_DRIFT",
                                   "detail": "outdated matcher" + ("" if mine_only else " (group also holds your own hooks: left as is)")})
                    if mine_only:
                        group["matcher"] = wanted
                        dirty = True
                kept_groups.append(group)
            if kept_groups:
                hooks[event] = kept_groups
            else:
                del hooks[event]
        if dirty and apply:
            if not hooks:
                settings.pop("hooks", None)
            changed[path] = (settings, newline)
    return issues, changed
