"""Evidence freshness gate: was the code verified AFTER it last changed? Deterministic, per repository branch, no model involved.

Two sources say when code changed, and the newest wins:
* edits the agent made with ``Edit`` / ``Write`` (recorded by PostToolUse);
* modification times of the code files git reports as changed, which also catches edits made by shell commands, scripts or an editor.

A green result counts from the moment its run STARTED (an edit made while tests ran is not covered). A red result withdraws the green mark.
"""

from __future__ import annotations

import os
import time
from typing import Optional

from kerno import db, gate, project

is_code_file = gate.is_code_file
# a `kerno run` command that proves something about the code (a plain `echo` or `git status` does not)
_PROVING = ("pytest", "unittest", "jest", "vitest", "mocha", "npm test", "npm run test", "yarn test", "pnpm test", "go test", "go vet", "cargo test",
            "cargo clippy", "ruff check", "mypy", "tsc", "eslint", "kerno verify", "kerno_cli.py verify")
SMALL_REPOSITORY = 500       # below this many source files a cold impact graph is built on the spot; above it, only a warmed graph is used


def is_proving_command(command_norm: str) -> bool:
    low = " " + command_norm.lower().replace("\\", "/")
    return any(word in low for word in _PROVING)


def _owner(cwd: Optional[str]):
    owner = project.resolve(cwd)
    return owner if owner.in_git else None


def _upsert(owner, values: dict, path=None) -> bool:
    columns = sorted(values)
    sql = ("INSERT INTO verification_state(repo_id, branch, %s) VALUES (?,?,%s) ON CONFLICT(repo_id, branch) DO UPDATE SET %s" % (
        ", ".join(columns), ",".join("?" for _ in columns), ", ".join("%s=excluded.%s" % (c, c) for c in columns)))       # fixed column names
    conn = db.connect(path)
    try:
        conn.execute(sql, [owner.repo_id, owner.branch] + [values[c] for c in columns])
    finally:
        conn.close()
    return True


def state(cwd: Optional[str] = None, path=None) -> dict:
    import json
    owner = _owner(cwd)
    found = {}
    if owner is not None:
        conn = db.connect(path)
        try:
            row = conn.execute("SELECT %s FROM verification_state WHERE repo_id=? AND branch=?" % ", ".join(gate.COLUMNS), (owner.repo_id, owner.branch)).fetchone()
        finally:
            conn.close()
        found = dict(zip(gate.COLUMNS, row)) if row else {}

    def names(column):
        return json.loads(found.get(column) or "[]")

    return {"last_code_edit_at": found.get("last_code_edit_at"), "last_edited_files": names("last_edited_files_json"),
            "last_green_verify_at": found.get("last_green_verify_at"), "last_green_command": found.get("last_green_command") or "",
            "required_tests": names("required_tests_json"), "passed_tests": names("passed_tests_json"), "edited_files": names("edited_files_json")}


def _json(names) -> str:
    import json
    return json.dumps(names, ensure_ascii=False)


def tests_reaching(owner, name: str) -> list:
    """Test files that depend on ``name`` according to the persisted graph; [] when the graph is not available cheaply (a lower bound, never a guess)."""
    try:
        from kerno.symbols import impact
        if not impact.is_warm(owner.repo_id) and len(impact.snapshot(owner.root)) > SMALL_REPOSITORY:
            return []
        report = impact.analyze([os.path.join(owner.root, name)], cwd=owner.root, max_references=0)
        found = set(report["affected_tests"]) | ({name} if impact.is_test(name) else set())
        return sorted(found)[:60]
    except Exception:
        return []           # the time-based gate still applies


def record_edit(file_path: str, cwd: Optional[str] = None, now: Optional[float] = None, session_id: str = "") -> bool:
    """Called after an Edit/Write of a code file. The file's own repository counts, not the session's directory. ``session_id`` feeds the Stop gate."""
    if not file_path or not is_code_file(file_path):
        return False
    absolute = file_path if os.path.isabs(file_path) else os.path.join(cwd or os.getcwd(), file_path)
    folder = os.path.dirname(os.path.abspath(absolute))
    owner = _owner(folder if os.path.isdir(folder) else cwd)
    if owner is None:
        return False
    current = state(owner.root)
    name = os.path.relpath(os.path.realpath(absolute), os.path.realpath(owner.root)).replace("\\", "/")
    recent = ([name] + [f for f in current["last_edited_files"] if f != name])[:20]
    edited = ([name] + [f for f in current["edited_files"] if f != name])[:60]
    if session_id:
        _remember_session_edit(session_id, owner, name, time.time() if now is None else now)
    needed = tests_reaching(owner, name)
    required = sorted(set(current["required_tests"]) | set(needed))[:200]
    return _upsert(owner, {"last_code_edit_at": time.time() if now is None else now, "last_edited_files_json": _json(recent), "edited_files_json": _json(edited),
                           "required_tests_json": _json(required), "passed_tests_json": _json([t for t in current["passed_tests"] if t not in needed])})


def _remember_session_edit(session_id: str, owner, name: str, when: float) -> bool:
    conn = db.connect()
    try:
        conn.execute("INSERT OR REPLACE INTO session_edits(session_id, repo_id, branch, root, rel_path, edited_at) VALUES (?,?,?,?,?,?)",
                     (session_id, owner.repo_id, owner.branch, owner.root, name, when))
    finally:
        conn.close()
    return True


_SELECTORS = ("-k", "-m", "--deselect", "--lf", "--last-failed", "--ff", "-x", "--maxfail", "--sw", "--stepwise", "--co", "--collect-only", "-t", "--grep", "-run")


def covered_tests(command: str, required: list) -> list:
    """Which of the ``required`` test files a PASSING command has covered. A filtered run (``-k``, ``::node``, ``-x``...) covers nothing."""
    words = [w.strip("\"'").replace("\\", "/") for w in command.split()]
    low = [w.lower() for w in words]
    runner = next((i for i, w in enumerate(low) if w.rsplit("/", 1)[-1] in ("pytest", "unittest", "pytest.exe", "jest", "vitest", "go", "cargo", "npm", "yarn", "pnpm")), None)
    if runner is None:
        return []
    name = low[runner].rsplit("/", 1)[-1].split(".")[0]
    args = words[runner + 1:]
    if name == "pytest" and runner > 0 and low[runner - 1] == "-m":
        args = words[runner + 1:]
    if name in ("npm", "yarn", "pnpm", "go", "cargo"):
        if not args or args[0] not in ("test", "run"):
            return []
        args = args[2 if args[:2] == ["run", "test"] else 1:]
    if any(a in _SELECTORS or a.startswith(("-k", "-m=", "--deselect=", "--maxfail=")) or "::" in a for a in args):
        return []
    if name == "unittest":
        if args[:1] == ["discover"]:
            if "-p" in args or "--pattern" in args:
                return []
            start = args[args.index("-s") + 1] if "-s" in args and args.index("-s") + 1 < len(args) else (args[1] if len(args) > 1 and not args[1].startswith("-") else ".")
            args = [start]
        else:
            args = [a.replace(".", "/") + ".py" for a in args if not a.startswith("-")]
            if not args:
                return list(required)
    targets = [a[2:] if a.startswith("./") else a for a in args if not a.startswith("-")]
    if not targets or any(t in (".", "...", "./...") for t in targets):
        return list(required)
    done = []
    for test in required:
        for target in targets:
            base = target.rstrip("/").replace("/...", "")
            if test == base or test.startswith(base + "/"):
                done.append(test)
                break
    return done


def record_tests(cwd: Optional[str], command: str) -> bool:
    """After a passing run: mark the required tests it covered; when nothing is missing the list is cleared."""
    owner = _owner(cwd)
    if owner is None:
        return False
    current = state(cwd)
    if not current["required_tests"]:
        return False
    full = command.startswith("kerno verify")
    done = current["required_tests"] if full else covered_tests(command.replace("kerno run -- ", ""), current["required_tests"])
    if not done:
        return False
    passed = sorted(set(current["passed_tests"]) | set(done))
    left = [t for t in current["required_tests"] if t not in passed]
    return _upsert(owner, {"required_tests_json": _json(current["required_tests"] if left else []), "passed_tests_json": _json(passed if left else []),
                           "edited_files_json": _json(current["edited_files"] if left else [])})


def snapshot_blobs(owner, started_at: float) -> Optional[dict]:
    """{path: [blob ids]} of the code the run that started at ``started_at`` saw. A file written after that is left out. None when there is no index
    to read. Only files whose stat differs from the index are opened, so the cost follows the size of the change, not of the repository."""
    found = project._find_git(os.path.realpath(owner.root))
    if not found:
        return None
    root, gitdir = found
    files: dict = {}
    try:
        index_time = int(os.path.getmtime(os.path.join(gitdir, "index")))
        for name, mtime, size, sha in gate.index_entries(gitdir, with_sha=True):
            if not is_code_file(name):
                continue
            full = os.path.join(root, name)
            try:
                info = os.stat(full)
                if info.st_mtime > started_at + 0.05:
                    continue
                clean = (info.st_size & 0xFFFFFFFF) == size and int(info.st_mtime) == mtime and mtime < index_time
                files[name] = [sha] if clean else gate.content_ids(full)
            except OSError:
                continue
        for name in state(owner.root)["edited_files"]:                      # written by the agent but never added
            full = os.path.join(root, name)
            if name not in files and os.path.isfile(full) and os.path.getmtime(full) <= started_at + 0.05:
                files[name] = gate.content_ids(full)
    except (OSError, ValueError, IndexError):
        return None
    return files


def record_green(cwd: Optional[str], command: str, started_at: float) -> bool:
    owner = _owner(cwd)
    if owner is None:
        return False
    from kerno.shield import redactor
    values = {"last_green_verify_at": started_at, "last_green_command": redactor.redact(command)[:200]}
    blobs = snapshot_blobs(owner, started_at)
    if blobs is not None:
        import json
        values["verified_blobs_json"] = json.dumps({"at": started_at, "files": blobs}, separators=(",", ":"))
    if is_full_suite(command):
        values["last_full_green_at"] = started_at
    return _upsert(owner, values)


def is_full_suite(command: str) -> bool:
    """``kerno verify`` (with its tests) or an unfiltered run of the whole suite."""
    probe = "somewhere/test_probe.py"
    return command == "kerno verify" or covered_tests(command.replace("kerno run -- ", ""), [probe]) == [probe]


def record_red(cwd: Optional[str]) -> bool:
    owner = _owner(cwd)
    return bool(owner) and _upsert(owner, {"last_green_verify_at": None, "last_green_command": "", "last_full_green_at": None})


def stale(cwd: str) -> Optional[str]:
    """The gate's sentence, or None when there is nothing left to prove (the same decision the commit hook makes)."""
    found = gate.verdict(cwd)
    return found[1] if found else None
