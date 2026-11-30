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

from kerno import db, project

CODE_EXT = (".py", ".pyi", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".vue", ".go", ".rs", ".html", ".css", ".scss", ".java", ".kt", ".cs", ".rb", ".php",
            ".c", ".h", ".cpp", ".hpp", ".swift", ".sql", ".sh", ".ps1")
CODE_NAMES = ("dockerfile", "pyproject.toml", "package.json", "go.mod", "cargo.toml", "makefile")
# a `kerno run` command that proves something about the code (a plain `echo` or `git status` does not)
_PROVING = ("pytest", "unittest", "jest", "vitest", "mocha", "npm test", "npm run test", "yarn test", "pnpm test", "go test", "go vet", "cargo test",
            "cargo clippy", "ruff check", "mypy", "tsc", "eslint", "kerno verify", "kerno_cli.py verify")


def is_code_file(path: str) -> bool:
    base = os.path.basename(path).lower()
    return base in CODE_NAMES or base.startswith("dockerfile.") or base.endswith(CODE_EXT)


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
    owner = _owner(cwd)
    empty = {"last_code_edit_at": None, "last_edited_files": [], "last_green_verify_at": None, "last_green_command": ""}
    if owner is None:
        return empty
    conn = db.connect(path)
    try:
        row = conn.execute("SELECT last_code_edit_at, last_edited_files_json, last_green_verify_at, last_green_command FROM verification_state "
                           "WHERE repo_id=? AND branch=?", (owner.repo_id, owner.branch)).fetchone()
    finally:
        conn.close()
    if row is None:
        return empty
    import json
    return {"last_code_edit_at": row[0], "last_edited_files": json.loads(row[1] or "[]"), "last_green_verify_at": row[2], "last_green_command": row[3] or ""}


def record_edit(file_path: str, cwd: Optional[str] = None, now: Optional[float] = None) -> bool:
    """Called after an Edit/Write of a code file. The file's own repository counts, not the session's directory."""
    if not file_path or not is_code_file(file_path):
        return False
    absolute = file_path if os.path.isabs(file_path) else os.path.join(cwd or os.getcwd(), file_path)
    folder = os.path.dirname(os.path.abspath(absolute))
    owner = _owner(folder if os.path.isdir(folder) else cwd)
    if owner is None:
        return False
    import json
    files = state(owner.root)["last_edited_files"]
    name = os.path.relpath(os.path.realpath(absolute), os.path.realpath(owner.root)).replace("\\", "/")
    files = ([name] + [f for f in files if f != name])[:20]
    return _upsert(owner, {"last_code_edit_at": time.time() if now is None else now, "last_edited_files_json": json.dumps(files, ensure_ascii=False)})


def record_green(cwd: Optional[str], command: str, started_at: float) -> bool:
    owner = _owner(cwd)
    if owner is None:
        return False
    from kerno.shield import redactor
    return _upsert(owner, {"last_green_verify_at": started_at, "last_green_command": redactor.redact(command)[:200]})


def record_red(cwd: Optional[str]) -> bool:
    owner = _owner(cwd)
    return bool(owner) and _upsert(owner, {"last_green_verify_at": None, "last_green_command": ""})


def changed_code_mtime(cwd: str):
    """(newest modification time, file) among the code files git reports as changed or untracked; (0.0, "") when there are none."""
    owner = _owner(cwd)
    if owner is None:
        return 0.0, ""
    out = project.git(["--no-optional-locks", "status", "--porcelain", "-z", "-uall"], owner.root, timeout=5.0)
    newest, name, entries = 0.0, "", iter((out or "").split("\0"))
    for entry in entries:
        if len(entry) < 4:
            continue
        if entry[0] in "RC":
            next(entries, None)
        rel = entry[3:]
        if is_code_file(rel):
            try:
                stamp = os.path.getmtime(os.path.join(owner.root, rel))
            except OSError:
                continue
            if stamp > newest:
                newest, name = stamp, rel
    return newest, name


def stale(cwd: str) -> Optional[str]:
    """None when there is nothing to prove or the proof is fresh; otherwise one sentence saying why it is not."""
    if _owner(cwd) is None:
        return None
    current = state(cwd)
    mtime, name = changed_code_mtime(cwd)
    recorded = current["last_code_edit_at"] or 0.0
    changed_at = max(recorded, mtime)
    if not changed_at:
        return None                                   # no code was touched: a docs-only commit needs no test run
    green = current["last_green_verify_at"]
    if green and green >= changed_at - 0.01:
        return None
    what = name or (current["last_edited_files"] or ["code"])[0]
    return "%s changed %s" % (what, "and nothing has passed since" if green else "and no passing verification is recorded for this branch")
