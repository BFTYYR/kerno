"""Safe installer for the Kerno hooks block in a Claude Code settings file.

``install`` / ``repair`` / ``uninstall`` touch ONLY handlers that Kerno owns. A handler is Kerno's when its command runs ``kerno_hook.py``
(the marker); everything else in the file (the user's hooks, permissions, env, unknown keys) is carried over untouched.

* Every write is preceded by a timestamped backup (``settings.json.kerno-backup-<ts>``) and is atomic (``platform_io.atomic_write_bytes``).
* A settings file that is not valid JSON is never overwritten (exit 1).
* Conflicting legacy hooks (ctx-slim, trim_output, rtk) are REPORTED, never deleted.
* ``--dry-run`` prints the plan and writes nothing.
"""

from __future__ import annotations

import copy
import json
import re
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from kerno import hookconfig, platform_io

MARKERS = ("kerno_hook.py", "kerno/hooks/entry.py", " -m kerno hook ")
MARKER = MARKERS[0]
PROFILES = ("minimal", "standard", "strict")
EVENTS_BY_PROFILE = {
    "minimal": ("PreToolUse",),
    "standard": ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PreCompact", "SessionEnd", "Stop", "SubagentStart", "PostCompact"),
    "strict": ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PreCompact", "SessionEnd", "Stop", "SubagentStart", "PostCompact"),
}
CONFLICT_PATTERN = re.compile(r"ctx[-_]slim|trim_output|session_memory\.py|(?<![A-Za-z0-9])rtk(?![A-Za-z0-9])", re.IGNORECASE)


COMMAND_MARK = "kerno-managed"
COMMAND_FILES = tuple("kerno-%s.md" % name for name in (
    "doctor", "verify", "instincts", "query", "map", "sym", "impact",                                    # tools
    "brainstorm", "plan", "tdd", "debug", "review", "ui-audit", "finish", "audit", "budget",                              # workflow
    "scout", "critique", "eye", "distill"))                   # optional LLM specialists


class InstallError(Exception):
    pass


def _command_sources() -> Dict[str, str]:
    base = Path(__file__).resolve().parent / "commands"
    return {name: (base / name).read_text(encoding="utf-8") for name in COMMAND_FILES}


def sync_commands(directory: Path, install: bool, dry_run: bool) -> Dict[str, List[str]]:
    """Write (install) or delete (uninstall) the ``/kerno-*`` slash commands. A file that is not marked ``kerno-managed`` is the user's: never touched."""
    result: Dict[str, List[str]] = {"written": [], "removed": [], "skipped": []}
    cli = hookconfig.absolute_cli()
    sources = _command_sources() if install else {name: "" for name in COMMAND_FILES}
    for name, template in sources.items():
        path = directory / name
        existing = path.read_text(encoding="utf-8", errors="replace") if path.exists() else None
        if existing is not None and COMMAND_MARK not in existing:
            result["skipped"].append(name)
            continue
        if install:
            content = template.replace("{{KERNO}}", cli)
            if existing != content:
                if not dry_run:
                    platform_io.atomic_write_bytes(path, content.encode("utf-8"))
                result["written"].append(name)
        elif existing is not None:
            if not dry_run:
                path.unlink()
            result["removed"].append(name)
    if not install and not dry_run:
        try:
            directory.rmdir()                # only succeeds when empty: the user's own commands keep the folder alive
        except OSError:
            result["kept_dir"] = []
    return result


def settings_path(scope: str, target: Optional[str], local: bool = False) -> Path:
    base = Path(target).expanduser() if target else (Path.home() if scope == "user" else Path.cwd())
    return base / ".claude" / ("settings.local.json" if local else "settings.json")


def load(path: Path) -> Tuple[Dict, str]:
    """(settings dict, newline style). A missing file is an empty dict; a corrupt one raises InstallError (never overwritten)."""
    if not path.exists():
        return {}, "\n"
    raw = path.read_bytes().decode("utf-8-sig", errors="replace")
    newline = "\r\n" if "\r\n" in raw else "\n"
    if not raw.strip():
        return {}, newline
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise InstallError("%s is not valid JSON (%s); fix it by hand, Kerno will not overwrite it" % (path, exc))
    if not isinstance(data, dict):
        raise InstallError("%s: the root must be a JSON object" % path)
    return data, newline


def is_kerno(handler) -> bool:
    command = str(handler.get("command", "")) if isinstance(handler, dict) else ""
    return any(marker in command.replace("\\", "/") for marker in MARKERS)


def strip_kerno(settings: Dict) -> int:
    """Remove every Kerno-owned handler (and groups/events that become empty because of it). Returns how many handlers were removed."""
    removed = 0
    hooks = settings.get("hooks")
    if not isinstance(hooks, dict):
        return 0
    for event in list(hooks):
        groups = hooks[event]
        if not isinstance(groups, list):
            continue
        kept_groups = []
        for group in groups:
            handlers = group.get("hooks") if isinstance(group, dict) else None
            if not isinstance(handlers, list):
                kept_groups.append(group)
                continue
            mine = [h for h in handlers if is_kerno(h)]
            if not mine:
                kept_groups.append(group)
                continue
            removed += len(mine)
            rest = [h for h in handlers if not is_kerno(h)]
            if rest:
                kept_groups.append(dict(group, hooks=rest))
        if kept_groups:
            hooks[event] = kept_groups
        else:
            del hooks[event]
    if not hooks:
        del settings["hooks"]
    return removed


def add_kerno(settings: Dict, profile: str) -> List[str]:
    """Append Kerno's groups for ``profile`` after whatever the user already has for each event. Returns the events added."""
    block = hookconfig.render(profile=profile)
    problems = hookconfig.validate(block)
    if problems:
        raise InstallError("internal: generated hooks block is invalid: " + "; ".join(problems))
    hooks = settings.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise InstallError("'hooks' in the settings file is not an object; fix it by hand")
    added = []
    for event in EVENTS_BY_PROFILE[profile]:
        existing = hooks.setdefault(event, [])
        if not isinstance(existing, list):
            raise InstallError("hooks.%s is not an array; fix it by hand" % event)
        existing.extend(block["hooks"][event])
        added.append(event)
    return added


def detect_conflicts(settings: Dict) -> List[Dict]:
    """Legacy/competing hooks (never Kerno's own). Each: event, matcher, command (shortened), token."""
    found = []
    hooks = settings.get("hooks") if isinstance(settings, dict) else None
    if not isinstance(hooks, dict):
        return found
    for event, groups in hooks.items():
        for group in groups if isinstance(groups, list) else []:
            if not isinstance(group, dict):
                continue
            for handler in group.get("hooks") or []:
                if not isinstance(handler, dict) or is_kerno(handler):
                    continue
                match = CONFLICT_PATTERN.search(str(handler.get("command", "")))
                if match:
                    found.append({"event": event, "matcher": group.get("matcher") or "*", "token": match.group(0).lower().replace("_", "-"),
                                  "command": str(handler.get("command", ""))[:140]})
    return found


def strip_legacy(settings: Dict) -> List[Dict]:
    """``--migrate``: remove ONLY hook handlers that match CONFLICT_PATTERN (ctx-slim, trim_output, rtk, session_memory.py). Returns what was removed."""
    removed: List[Dict] = []
    hooks = settings.get("hooks")
    if not isinstance(hooks, dict):
        return removed
    for event in list(hooks):
        kept_groups = []
        for group in hooks[event] if isinstance(hooks[event], list) else []:
            handlers = group.get("hooks") if isinstance(group, dict) else None
            if not isinstance(handlers, list):
                kept_groups.append(group)
                continue
            keep = []
            for handler in handlers:
                match = CONFLICT_PATTERN.search(str(handler.get("command", ""))) if isinstance(handler, dict) and not is_kerno(handler) else None
                if match:
                    removed.append({"event": event, "matcher": group.get("matcher") or "*", "token": match.group(0).lower().replace("_", "-"), "command": str(handler.get("command", ""))[:140]})
                else:
                    keep.append(handler)
            if keep:
                kept_groups.append(dict(group, hooks=keep))
        if kept_groups:
            hooks[event] = kept_groups
        else:
            del hooks[event]
    if not hooks:
        del settings["hooks"]
    return removed


def kerno_events(settings: Dict) -> List[str]:
    events = []
    hooks = settings.get("hooks") if isinstance(settings, dict) else None
    for event, groups in (hooks.items() if isinstance(hooks, dict) else []):
        if any(is_kerno(h) for g in groups if isinstance(g, dict) for h in (g.get("hooks") or [])):
            events.append(event)
    return events


def _serialize(settings: Dict, newline: str) -> bytes:
    text = json.dumps(settings, indent=2, ensure_ascii=False) + "\n"
    return (text.replace("\n", newline) if newline != "\n" else text).encode("utf-8")


def _backup(path: Path) -> Optional[Path]:
    if not path.exists():
        return None
    stamp = time.strftime("%Y%m%d-%H%M%S")
    candidate = path.with_name(path.name + ".kerno-backup-" + stamp)
    counter = 1
    while candidate.exists():
        counter += 1
        candidate = path.with_name("%s.kerno-backup-%s-%d" % (path.name, stamp, counter))
    platform_io.atomic_write_bytes(candidate, path.read_bytes())
    return candidate


def migrate_local(path: Path, dry_run: bool) -> List[Dict]:
    """``--migrate`` also looks at ``settings.local.json``: legacy hooks are removed there (backup first); nothing is added to that file."""
    if not path.exists():
        return []
    settings, newline = load(path)
    original = copy.deepcopy(settings)
    removed = strip_legacy(settings)
    if removed and settings != original and not dry_run:
        _backup(path)
        platform_io.atomic_write_bytes(path, _serialize(settings, newline))
    return [dict(item, file=str(path)) for item in removed]


def provided_by_user(path: Path) -> bool:
    """True when a PROJECT file is being installed while the user's own settings already register Kerno: adding it again would run every hook twice."""
    user = Path.home() / ".claude" / "settings.json"
    if not user.is_file() or user.resolve() == path.resolve():
        return False
    try:
        settings, _newline = load(user)
    except InstallError:
        return False
    return bool(kerno_events(settings))


def run(action: str, path: Path, profile: str = "standard", dry_run: bool = False, migrate: bool = False) -> Dict:
    """Perform ``install`` | ``repair`` | ``uninstall`` on ``path``. Returns a report dict; raises InstallError on a refusal."""
    original, newline = load(path)
    settings = copy.deepcopy(original)
    migrated = strip_legacy(settings) if (migrate and action in ("install", "repair")) else []
    removed = strip_kerno(settings)
    added: List[str] = []
    skipped = action in ("install", "repair") and migrate and provided_by_user(path)
    if action in ("install", "repair") and not skipped:
        added = add_kerno(settings, profile)
    changed = settings != original
    if skipped:
        commands = {"written": [], "removed": [], "skipped": []}
    else:
        commands = sync_commands(path.parent / "commands", action in ("install", "repair"), dry_run)
    report = {"action": action, "file": str(path), "profile": profile, "removed": removed, "added": added, "changed": changed, "dry_run": dry_run,
              "conflicts": detect_conflicts(settings), "backup": None, "written": False, "commands": commands, "migrated": migrated, "migrate": migrate, "skipped": skipped}
    if skipped:
        report["note"] = "your user settings already register Kerno: only legacy hooks are migrated here (adding it again would run every hook twice)"
    if action == "uninstall" and removed == 0:
        report["note"] = "no Kerno hooks found; nothing to do"
    if migrate and action in ("install", "repair"):
        report["migrated"] = [dict(item, file=str(path)) for item in report["migrated"]] + migrate_local(path.with_name("settings.local.json"), dry_run)
    if changed and not dry_run:
        report["backup"] = str(_backup(path)) if path.exists() else None
        if action == "uninstall" and not settings:
            path.unlink()                    # Kerno was the only content: leave no empty shell behind (the backup keeps the previous bytes)
            report["note"] = "settings file held nothing but Kerno's hooks: removed (the backup keeps the previous content)"
        else:
            platform_io.atomic_write_bytes(path, _serialize(settings, newline))
        report["written"] = True
    return report


def clean(base_dir: Path, dry_run: bool) -> Dict:
    """``uninstall --clean``: Kerno's hooks from settings.json AND settings.local.json, and every ``kerno-managed`` command file (also ones an older
    version installed). Backups and ``~/.kerno`` data are kept: they are yours."""
    removed_hooks, removed_commands, backups = 0, [], []
    for name in ("settings.json", "settings.local.json"):
        path = base_dir / ".claude" / name
        if not path.exists():
            continue
        settings, newline = load(path)
        original = copy.deepcopy(settings)
        count = strip_kerno(settings)
        if count and settings != original:
            removed_hooks += count
            if not dry_run:
                backups.append(str(_backup(path)))
                if settings:
                    platform_io.atomic_write_bytes(path, _serialize(settings, newline))
                else:
                    path.unlink()
    folder = base_dir / ".claude" / "commands"
    for path in sorted(folder.glob("kerno-*.md")) if folder.is_dir() else []:
        if COMMAND_MARK in path.read_text(encoding="utf-8", errors="replace"):
            removed_commands.append(path.name)
            if not dry_run:
                path.unlink()
    if folder.is_dir() and not dry_run and not any(folder.iterdir()):
        folder.rmdir()
    return {"hooks": removed_hooks, "commands": removed_commands, "backups": backups, "dry_run": dry_run}


def plan_lines(report: Dict, path: Path) -> List[str]:
    """What ``--dry-run`` would do, spelled out."""
    block = hookconfig.render(profile=report["profile"])["hooks"]
    if report.get("skipped"):
        return []                     # nothing of Kerno's would be added here
    lines = []
    for event in report["added"]:
        lines.append("  would register %-13s %s" % (event, block[event][0]["hooks"][0]["command"]))
    folder = path.parent / "commands"
    new = [n for n in report["commands"]["written"] if not (folder / n).exists()]
    changed = [n for n in report["commands"]["written"] if n not in new]
    lines.append("  would write %d new and update %d command file(s); %d unchanged, %d yours (skipped)" % (
        len(new), len(changed), len(COMMAND_FILES) - len(report["commands"]["written"]) - len(report["commands"]["skipped"]), len(report["commands"]["skipped"])))
    return lines


def format_report(report: Dict) -> str:
    verb = {"install": "installed", "repair": "repaired", "uninstall": "uninstalled"}[report["action"]]
    lines = ["kerno %s%s | %s | profile=%s" % (report["action"], " (dry-run: nothing written)" if report["dry_run"] else "", report["file"], report["profile"])]
    if report["action"] != "uninstall":
        lines.append("  Kerno events: " + (", ".join(report["added"]) or "-") + (" (replaced %d old Kerno handler(s))" % report["removed"] if report["removed"] and report["changed"] else ""))
    else:
        lines.append("  removed %d Kerno handler(s); your own hooks and settings were left alone" % report["removed"])
    if not report["changed"]:
        lines.append("  already up to date: no write" if report["action"] != "uninstall" else "  no change")
    elif report["written"]:
        lines.append("  %s; backup: %s" % (verb, report["backup"] or "(file did not exist)"))
    if report.get("migrate") and not report.get("migrated"):
        lines.append("  --migrate: no legacy hooks (ctx-slim, trim_output, rtk, session_memory.py) found in settings.json or settings.local.json")
    for item in report.get("migrated", []):
        lines.append("  MIGRATED (%s): %s %s (%s) %s  [%s]" % ("dry-run, not removed" if report["dry_run"] else "backup holds it", "would remove" if report["dry_run"] else "removed",
                                                       item["event"], item["token"], item["command"], item.get("file", report["file"])))
    cmd = report["commands"]
    if cmd["written"] or cmd["removed"]:
        lines.append("  slash commands %s: %s" % ("written" if cmd["written"] else "removed", ", ".join("/" + n[:-3] for n in cmd["written"] or cmd["removed"])))
    for name in cmd["skipped"]:
        lines.append("  slash command /%s skipped: a file of that name exists and is not Kerno's" % name[:-3])
    for note in (report.get("note"),):
        if note:
            lines.append("  " + note)
    for item in report["conflicts"]:
        lines.append("  CONFLICT: %s (%s) runs %s: %s  -> Kerno did NOT remove it; disable one of the two to avoid double work" % (
            item["event"], item["matcher"], item["token"], item["command"]))
    return "\n".join(lines)


def main(action: str, argv) -> int:
    import argparse
    parser = argparse.ArgumentParser(prog="kerno " + action)
    parser.add_argument("--scope", choices=("project", "user"), default="project")
    parser.add_argument("--profile", choices=PROFILES, default="standard")
    parser.add_argument("--target", default=None, help="directory that contains (or will contain) .claude/ (default: cwd for project, home for user)")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--clean", action="store_true", help="uninstall only: also settings.local.json and every Kerno command file")
    parser.add_argument("--migrate", action="store_true", help="install/repair only: first remove legacy hooks (ctx-slim, trim_output, rtk, session_memory.py) from the target file, with backup")
    ns = parser.parse_args(argv)
    platform_io.setup_utf8()
    try:
        path = settings_path(ns.scope, ns.target)
        if action == "uninstall" and ns.clean:
            done = clean(path.parent.parent, ns.dry_run)
            print(json.dumps(done, indent=2) if ns.json else "kerno uninstall --clean%s: %d hook(s), %d command file(s) removed%s" % (
                " (dry-run: nothing written)" if ns.dry_run else "", done["hooks"], len(done["commands"]),
                "\n  kept: " + ", ".join(done["backups"]) + " and your ~/.kerno data" if done["backups"] else "\n  kept: your ~/.kerno data"))
            return 0
        report = run(action, path, ns.profile, ns.dry_run, ns.migrate)
    except (InstallError, OSError) as exc:
        print("kerno %s: %s" % (action, exc), file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2) if ns.json else format_report(report))
    if ns.dry_run and not ns.json and action != "uninstall":
        print("\n".join(plan_lines(report, path)))
    return 0

