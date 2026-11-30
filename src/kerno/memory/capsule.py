"""Per-project memory capsules on disk and their text renderings.

Safety rules (tested):
* every string is redacted (``redactor.redact``) BEFORE it is serialized: a token, key or ``.env`` value never reaches the memory file;
* files live under ``<KERNO_HOME>/memory/<project_id>/`` and a capsule is only returned for the project id it was written for (the id is also stored
  inside the file, so a copied or renamed file cannot leak into another project);
* writes are atomic (``platform_io.atomic_write_text``: temp file, fsync, ``os.replace`` with Windows retry).
"""

from __future__ import annotations

import os
import time
from typing import List, Optional

from kerno import config, platform_io
from kerno.shield import redactor

SCHEMA = 1
START_CAP = 3500                    # SessionStart text ceiling (characters)
COMPACT_CAP = 4000                  # PreCompact instruction ceiling (the harness allows 10,000; a bloated instruction bloats the post-compaction context)
SNAPSHOT_MAX_AGE = 6 * 3600         # a pre-compaction snapshot older than this is not restored (it belongs to another working session)


def _safe(name: str) -> str:
    return "".join(ch if (ch.isascii() and (ch.isalnum() or ch in "._-")) else "_" for ch in name)[:120] or "_"


def directory(project_id: str) -> str:
    return os.path.join(config.home_str(), "memory", _safe(project_id))


def redact_obj(obj):
    if isinstance(obj, str):
        return redactor.redact(obj)
    if isinstance(obj, list):
        return [redact_obj(item) for item in obj]
    if isinstance(obj, dict):
        return {key: redact_obj(value) for key, value in obj.items()}
    return obj


def write(project_id: str, name: str, data: dict) -> bool:
    """Atomic, redacted write. Returns False instead of raising: memory is best effort and must never break a hook."""
    import json
    try:
        record = dict(redact_obj(data), v=SCHEMA, project_id=project_id)
        platform_io.atomic_write_text(os.path.join(directory(project_id), name + ".json"), json.dumps(record, ensure_ascii=False))
        return True
    except (OSError, ValueError, TypeError):
        return False


def read(project_id: str, name: str) -> Optional[dict]:
    from kerno import fastjson
    try:
        with open(os.path.join(directory(project_id), name + ".json"), "rb") as fh:
            data = fastjson.loads(fh.read().decode("utf-8", errors="replace"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("project_id") != project_id or data.get("v") != SCHEMA:
        return None
    return data


def _age(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 3600:
        return "%d min" % max(1, seconds // 60)
    if seconds < 172800:
        return "%d h" % (seconds // 3600)
    return "%d d" % (seconds // 86400)


def _fit(lines: List[str], limit: int) -> str:
    """Join ``lines`` under ``limit`` characters, dropping whole lines from the end first; a hard cut is the last resort."""
    kept = list(lines)
    while kept and len("\n".join(kept)) > limit:
        kept.pop()
    text = "\n".join(kept)
    return text if text else (lines[0][:limit] if lines else "")


def _failure_line(item, cli: str) -> str:
    return '#%s exit=%s %s  (unfold: %s query "<term>" --id %s)' % (item.get("id"), item.get("exit"), str(item.get("cmd", ""))[:90], cli, item.get("id"))


def _status_part(status: List[str], head: int) -> str:
    shown = status[:head]
    more = len(status) - len(shown)
    return "; ".join(shown) + (" (+%d more)" % more if more > 0 else "")


def render_start(data: dict, cli: str, resume: bool = False, limit: int = START_CAP) -> str:
    """Compact reminder of the previous session in THIS project. ``resume`` keeps it tiny: the transcript is already in context."""
    lines = ["[kerno memory] %s/%s: previous session ended %s ago%s." % (
        data.get("label", ""), data.get("branch", ""), _age(time.time() - float(data.get("at", 0))),
        " (reason: %s)" % data["reason"] if data.get("reason") and data["reason"] != "other" else "")]
    status = data.get("status") or []
    if status:
        lines.append("Uncommitted then: " + _status_part(status, 4 if resume else 15))
    if data.get("last_failure"):
        lines.append("Last failing command: " + data["last_failure"])
    return _fit(lines, 800 if resume else limit)


def render_snapshot(data: dict, cli: str, limit: int = START_CAP) -> str:
    lines = ["[kerno snapshot] taken just before context compaction (%s ago) in %s/%s:" % (
        _age(time.time() - float(data.get("at", 0))), data.get("label", ""), data.get("branch", ""))]
    if data.get("status"):
        lines.append("Working tree: " + _status_part(data["status"], 15))
    if data.get("diffstat"):
        lines.append("Diff: " + data["diffstat"])
    if data.get("commits"):
        lines.append("Recent commits: " + " | ".join(data["commits"][:5]))
    for item in (data.get("failures") or [])[:3]:
        lines.append("Open failure " + _failure_line(item, cli))
    return _fit(lines, limit)


def compaction_instructions(data: dict, cli: str, limit: int = COMPACT_CAP) -> str:
    """Plain text printed by PreCompact: it becomes instructions for the compaction summary (verified: D12)."""
    lines = ["Kerno: when writing this summary, keep these facts verbatim and drop tool-output noise.",
             "- Project %s on branch %s." % (data.get("label", ""), data.get("branch", ""))]
    if data.get("status"):
        lines.append("- Files being changed right now: " + _status_part(data["status"], 12))
    if data.get("commits"):
        lines.append("- Recent commits: " + " | ".join(data["commits"][:5]))
    for item in (data.get("failures") or [])[:3]:
        lines.append("- Unresolved failure " + _failure_line(item, cli))
    lines.append("- Keep decisions the user made, exact file paths, exact error messages and the next step. After compaction Kerno restores a snapshot with the same facts.")
    return _fit(lines, limit)
