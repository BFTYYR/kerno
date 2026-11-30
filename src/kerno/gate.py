"""The thin commit gate. It runs inside a hook on the hot path, so it starts no process and imports neither ``subprocess``, the database layer nor the
symbol engine: one read-only SQLite query for the stored verification row, plus the git index (parsed here) to notice code that changed without the
``Edit`` tool (a shell command, a script, an editor).

Staged content is also compared by blob id: the last passing run records the ids of the code it saw (raw and LF-normalised, so ``core.autocrlf``
does not matter), and a staged file whose id is not among them was never verified, whatever its timestamps say.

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
COLUMNS = ("last_code_edit_at", "last_edited_files_json", "last_green_verify_at", "last_green_command", "required_tests_json", "passed_tests_json", "edited_files_json", "last_full_green_at")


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


def index_entries(gitdir: str, with_sha: bool = False):
    """(path, mtime seconds, size) for every entry of a SHA-1 git index, versions 2-4. Raises ValueError on anything else. ``with_sha`` appends the
    40-hex blob id and yields only merge stage 0."""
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
        if not with_sha:
            yield name.decode("utf-8", errors="replace"), mtime, size
        elif not flags & 0x3000:
            yield name.decode("utf-8", errors="replace"), mtime, size, data[start + 40:start + 60].hex()


CONFIG_EXT = (".json", ".yml", ".yaml", ".toml", ".ini", ".cfg")


def newest_change(root: str, gitdir: str, changes: list = None):
    """(modification time, path) of the newest code file that changed since git last saw it; (0.0, "") when nothing did. ``changes`` collects
    every changed code AND configuration file."""
    moved = _head_moved_at(gitdir)
    folders = {}
    try:
        for name, mtime, size in index_entries(gitdir):
            if is_code_file(name) or (changes is not None and name.lower().endswith(CONFIG_EXT)):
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
                    if differs or (moved and info.st_mtime > moved + 1):
                        rel = (folder + "/" if folder else "") + entry.name
                        if changes is not None:
                            changes.append(rel)
                        if info.st_mtime > newest and is_code_file(rel):
                            newest, found = info.st_mtime, rel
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


def _looks_like_test(rel: str) -> bool:
    low = "/" + rel.lower()
    base = low.rsplit("/", 1)[-1]
    return "/tests/" in low or "/test/" in low or base.startswith("test_") or base.endswith(("_test.py", "_test.go")) or ".test." in base or ".spec." in base


def unmapped(owner, root: str, files: list) -> list:
    """Changed files that no test reaches through the persisted graph or a ``.kerno/impact.json`` rule. Empty when there is no warm graph (nothing
    is claimed without knowledge)."""
    candidates = [f for f in files if not _looks_like_test(f) and not f.startswith((".github/", ".claude/", ".kerno/")) and not f.lower().endswith((".md", ".lock"))]
    path = os.path.join(config.home_str(), "kerno.sqlite")
    if not candidates or not os.path.isfile(path):
        return []
    import sqlite3
    lonely = []
    try:
        conn = sqlite3.connect(path, timeout=0.2)
        try:
            if not conn.execute("SELECT 1 FROM import_edges WHERE repo_id=? AND source='' LIMIT 1", (owner.repo_id,)).fetchone():
                return []
            for rel in candidates[:20]:
                # the file itself, whoever NAMES it (one hop), then only import chains
                reached = conn.execute("WITH RECURSIVE reach(f) AS (SELECT ? UNION SELECT source FROM import_edges WHERE repo_id = ? AND target = ? AND kind = 'ref' "
                                       "UNION SELECT e.source FROM import_edges e JOIN reach r ON e.target = r.f WHERE e.repo_id = ? AND e.kind = 'import') "
                                       "SELECT f FROM reach", (rel, owner.repo_id, rel, owner.repo_id)).fetchall()
                if not any(_looks_like_test(row[0]) for row in reached if row[0] != rel):
                    lonely.append(rel)
        finally:
            conn.close()
    except sqlite3.Error:
        return []
    if lonely and os.path.isfile(os.path.join(root, ".kerno", "impact.json")):
        import fnmatch
        import json
        try:
            with open(os.path.join(root, ".kerno", "impact.json"), encoding="utf-8-sig") as fh:
                watched = [str(r["watch"]) for r in json.load(fh)["rules"] if r.get("tests")]
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            watched = []
        lonely = [f for f in lonely if not any(fnmatch.fnmatch(f, w) or fnmatch.fnmatch(f, w.replace("**/", "")) for w in watched)]
    return lonely


def verified_blobs(owner) -> dict:
    """{"at": start of the last passing run, "files": {path: [blob ids]}}; {} when none was recorded (older database, or never verified)."""
    path = os.path.join(config.home_str(), "kerno.sqlite")
    if not os.path.isfile(path):
        return {}
    import sqlite3
    try:
        conn = sqlite3.connect(path, timeout=0.2)
        try:
            found = conn.execute("SELECT verified_blobs_json FROM verification_state WHERE repo_id=? AND branch=?", (owner.repo_id, owner.branch)).fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return {}
    if not found or not found[0]:
        return {}
    import json
    try:
        value = json.loads(found[0])
    except ValueError:
        return {}
    return value if isinstance(value, dict) and isinstance(value.get("files"), dict) else {}


def content_ids(path: str) -> list:
    """Blob ids of the file as it is on disk and with CRLF turned into LF (what ``core.autocrlf`` / ``eol=lf`` would store)."""
    from kerno import gitobj
    with open(path, "rb") as fh:
        data = fh.read()
    ids = [gitobj.blob_id(data)]
    if b"\r\n" in data:
        ids.append(gitobj.blob_id(data.replace(b"\r\n", b"\n")))
    return ids


def unverified_staged(root: str, gitdir: str, snapshot: dict) -> list:
    """Staged code files whose staged content was not part of the last passing run. [] when that cannot be told (fail-open)."""
    known = snapshot.get("files")
    if not isinstance(known, dict):
        return []
    from kerno import gitobj
    try:
        unknown = [(name, sha) for name, _mtime, _size, sha in index_entries(gitdir, with_sha=True) if is_code_file(name) and sha not in known.get(name, ())]
        if not unknown:
            return []
        found = []
        for name, sha in gitobj.staged(gitdir, unknown[:2000]):
            if name not in known:                         # not tracked at the time of the run: it counts if it has not been touched since
                full = os.path.join(root, name)
                try:
                    if os.path.getmtime(full) <= float(snapshot.get("at") or 0) + 0.05 and sha in content_ids(full):
                        continue
                except OSError:
                    pass
            found.append(name)
        return found
    except (gitobj.Unreadable, OSError, ValueError, IndexError, struct.error):
        return []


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
    snapshot = verified_blobs(owner)
    if snapshot:
        never = unverified_staged(root, gitdir, snapshot)
        if never:
            more = " (+%d more)" % (len(never) - 1) if len(never) > 1 else ""
            return "STALE_EVIDENCE", "%s%s is staged with content that no passing verification has seen" % (never[0], more)
    changes: list = []
    changed, name = newest_change(root, gitdir, changes)
    recorded = state.get("last_code_edit_at") or 0.0
    changed_at = max(recorded, changed)
    if not changed_at and not changes:
        return None                                   # nothing but documents was touched: a docs-only commit needs no test run
    green = state.get("last_green_verify_at")
    if not changed_at or (green and green >= changed_at - 0.01):
        full = state.get("last_full_green_at")
        if full and full >= changed_at - 0.01:
            return None
        edited = _names(state.get("edited_files_json"))
        lonely = unmapped(owner, root, sorted(set(changes) | set(edited)))
        if not lonely:
            return None
        return "UNMAPPED_CHANGE", "no test is linked to %s%s; run the whole suite or map it in .kerno/impact.json" % (
            ", ".join(lonely[:3]), " (+%d more)" % (len(lonely) - 3) if len(lonely) > 3 else "")
    what = name or (_names(state.get("last_edited_files_json")) or ["code"])[0]
    return "STALE_EVIDENCE", "%s changed %s" % (what, "and nothing has passed since" if green else "and no passing verification is recorded for this branch")
