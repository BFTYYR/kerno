"""The thin commit gate. It runs inside a hook on the hot path, so it starts no process and imports neither ``subprocess``, the database layer nor the
symbol engine: one read-only SQLite query for the stored verification row, plus the git index (parsed here) to notice code that changed without the
``Edit`` tool (a shell command, a script, an editor).

A code file counts as changed since it was last known to git when its size or modification second differs from the index, or when it is newer than the
last movement of HEAD (staged but never committed). Brand-new files that were never added and never written through the agent's tools are not seen.
"""

from __future__ import annotations

import os
import struct

from kerno import config, project

CODE_EXT = (".py", ".pyi", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".vue", ".go", ".rs", ".html", ".css", ".scss", ".java", ".kt", ".cs", ".rb", ".php",
            ".c", ".h", ".cpp", ".hpp", ".swift", ".sql", ".sh", ".ps1")
CODE_NAMES = ("dockerfile", "pyproject.toml", "package.json", "go.mod", "cargo.toml", "makefile")
COLUMNS = ("last_code_edit_at", "last_edited_files_json", "last_green_verify_at", "last_green_command", "required_tests_json", "passed_tests_json", "edited_files_json")


def is_code_file(path: str) -> bool:
    base = path.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return base in CODE_NAMES or base.startswith("dockerfile.") or base.endswith(CODE_EXT)


def row(owner) -> dict:
    """The stored verification row of this repository branch; {} when there is none or the database cannot be read (fail-open)."""
    path = os.path.join(config.home_str(), "kerno.sqlite")
    if not os.path.isfile(path):
        return {}
    import sqlite3
    try:
        conn = sqlite3.connect(path, timeout=0.2)
        try:
            found = conn.execute("SELECT %s FROM verification_state WHERE repo_id=? AND branch=?" % ", ".join(COLUMNS), (owner.repo_id, owner.branch)).fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return {}
    return dict(zip(COLUMNS, found)) if found else {}


def _head_moved_at(gitdir: str) -> float:
    """Time of the last commit / checkout / reset, from the tail of the HEAD reflog; 0 when there is no reflog."""
    try:
        with open(os.path.join(gitdir, "logs", "HEAD"), "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - 2048))
            last = fh.read().splitlines()[-1]
        return float(last.split(b"\t", 1)[0].rsplit(b" ", 2)[-2])
    except (OSError, IndexError, ValueError):
        return 0.0


def index_entries(gitdir: str):
    """(path, mtime seconds, size) for every entry of a SHA-1 git index, versions 2-4. Raises ValueError on anything else."""
    with open(os.path.join(gitdir, "index"), "rb") as fh:
        data = fh.read()
    if data[:4] != b"DIRC":
        raise ValueError("not a git index")
    version, count = struct.unpack_from(">II", data, 4)
    if version not in (2, 3, 4):
        raise ValueError("unsupported index version")
    offset, previous = 12, b""
    for _ in range(count):
        start = offset
        mtime = struct.unpack_from(">I", data, offset + 8)[0]
        size = struct.unpack_from(">I", data, offset + 36)[0]
        flags = struct.unpack_from(">H", data, offset + 60)[0]
        offset += 62 + (2 if version >= 3 and flags & 0x4000 else 0)
        if version == 4:
            byte = data[offset]
            offset += 1
            strip = byte & 0x7F
            while byte & 0x80:
                byte = data[offset]
                offset += 1
                strip = ((strip + 1) << 7) | (byte & 0x7F)
            end = data.index(b"\x00", offset)
            name = previous[:len(previous) - strip] + data[offset:end]
            offset = end + 1
        else:
            end = data.index(b"\x00", offset)
            name = data[offset:end]
            offset = start + ((end - start + 8) // 8) * 8
        previous = name
        yield name.decode("utf-8", errors="replace"), mtime, size


def newest_change(root: str, gitdir: str):
    """(modification time, path) of the newest code file that changed since git last saw it; (0.0, "") when nothing did."""
    moved = _head_moved_at(gitdir)
    folders = {}
    try:
        for name, mtime, size in index_entries(gitdir):
            if is_code_file(name):
                folder, _, base = name.rpartition("/")
                folders.setdefault(folder, {})[base] = (mtime, size)
    except (OSError, ValueError, IndexError, struct.error):
        return 0.0, ""
    newest, found = 0.0, ""
    for folder, wanted in folders.items():
        try:
            with os.scandir(os.path.join(root, folder) if folder else root) as entries:       # one directory read; on Windows it already carries the stats
                for entry in entries:
                    known = wanted.get(entry.name)
                    if known is None:
                        continue
                    info = entry.stat()
                    differs = (info.st_size & 0xFFFFFFFF) != known[1] or int(info.st_mtime) != known[0]
                    if (differs or (moved and info.st_mtime > moved + 1)) and info.st_mtime > newest:
                        newest, found = info.st_mtime, (folder + "/" if folder else "") + entry.name
        except OSError:
            continue
    return newest, found


def _names(text) -> list:
    if not text or text == "[]":
        return []
    import json
    try:
        value = json.loads(text)
    except ValueError:
        return []
    return [str(v) for v in value] if isinstance(value, list) else []


def verdict(cwd: str):
    """None when there is nothing to prove or the proof is fresh, else (kind, sentence). ``UNVERIFIED_IMPACT``: tests that reach the edited files
    have not passed. ``STALE_EVIDENCE``: code changed after the last passing run."""
    owner = project.resolve(cwd, use_cache=False)
    if not owner.in_git:
        return None
    found = project._find_git(os.path.realpath(cwd))
    root, gitdir = found
    state = row(owner)
    missing = [t for t in _names(state.get("required_tests_json")) if t not in set(_names(state.get("passed_tests_json"))) and os.path.isfile(os.path.join(root, t))]
    if missing:
        shown = ", ".join(missing[:4]) + (" (+%d more)" % (len(missing) - 4) if len(missing) > 4 else "")
        return "UNVERIFIED_IMPACT", "tests that reach the edited files have not passed: " + shown
    changed, name = newest_change(root, gitdir)
    recorded = state.get("last_code_edit_at") or 0.0
    changed_at = max(recorded, changed)
    if not changed_at:
        return None                                   # no code was touched: a docs-only commit needs no test run
    green = state.get("last_green_verify_at")
    if green and green >= changed_at - 0.01:
        return None
    what = name or (_names(state.get("last_edited_files_json")) or ["code"])[0]
    return "STALE_EVIDENCE", "%s changed %s" % (what, "and nothing has passed since" if green else "and no passing verification is recorded for this branch")
