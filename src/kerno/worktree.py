"""``kerno worktree-info``: where am I, and may this work tree be removed? Layout is read from ``.git`` files; only ``dirty_count`` needs git."""

from __future__ import annotations

import json
import os
import sys

from kerno import project


def _common_dir(gitdir: str) -> str:
    try:
        with open(os.path.join(gitdir, "commondir"), encoding="utf-8", errors="replace") as fh:
            relative = fh.readline().strip()
    except OSError:
        return gitdir
    return os.path.normpath(relative if os.path.isabs(relative) else os.path.join(gitdir, relative)) if relative else gitdir


def _default_branch(common: str) -> str:
    """``origin/HEAD`` when the clone recorded it, else a local ``main`` or ``master``, else "" (unknown, never guessed)."""
    try:
        with open(os.path.join(common, "refs", "remotes", "origin", "HEAD"), encoding="utf-8", errors="replace") as fh:
            head = fh.readline().strip()
        if head.startswith("ref: refs/remotes/origin/"):
            return head[len("ref: refs/remotes/origin/"):]
    except OSError:
        head = ""
    try:
        with open(os.path.join(common, "packed-refs"), encoding="utf-8", errors="replace") as fh:
            packed = {line.split()[1] for line in fh if len(line.split()) == 2}
    except OSError:
        packed = set()
    for name in ("main", "master"):
        if os.path.isfile(os.path.join(common, "refs", "heads", name)) or "refs/heads/" + name in packed:
            return name
    return ""


def info(cwd=None) -> dict:
    found = project._find_git(os.path.realpath(cwd or os.getcwd()))
    if not found:
        raise ValueError("not inside a git work tree")
    root, gitdir = found
    common = _common_dir(gitdir)
    linked = os.path.isfile(os.path.join(root, ".git")) and os.path.basename(os.path.dirname(os.path.normpath(gitdir))) == "worktrees"
    pc_app = linked and "/.claude/worktrees/" in root.replace("\\", "/") + "/"
    branch = project._branch(gitdir)
    status = project.git(["--no-optional-locks", "status", "--porcelain", "-uall"], root, timeout=10.0)
    dirty = None if status is None else len([ln for ln in status.splitlines() if ln.strip()])
    reasons = []
    if not linked:
        reasons.append("this is the main work tree")
    if pc_app:
        reasons.append("the desktop app created it for this chat and manages it")
    if dirty is None:
        reasons.append("git status failed")
    elif dirty:
        reasons.append("%d uncommitted or untracked file(s)" % dirty)
    if branch.startswith(("detached-", "unknown")):
        reasons.append("HEAD is not on a branch: its commits could be lost")
    return {"root": root.replace("\\", "/"), "is_worktree": linked, "is_pc_app_worktree": pc_app, "branch": branch,
            "default_branch": _default_branch(common), "dirty_count": dirty, "safe_to_remove": not reasons, "why_not": reasons}


def main(argv) -> int:
    import argparse
    from kerno import platform_io
    platform_io.setup_utf8()
    parser = argparse.ArgumentParser(prog="kerno worktree-info")
    parser.add_argument("--json", action="store_true")
    ns = parser.parse_args(argv)
    try:
        report = info()
    except ValueError as exc:
        print("kerno worktree-info: %s" % exc, file=sys.stderr)
        return 1
    if ns.json:
        print(json.dumps(report, indent=2))
        return 0
    for key in ("root", "is_worktree", "is_pc_app_worktree", "branch", "default_branch", "dirty_count", "safe_to_remove"):
        print("%-19s %s" % (key, "unknown" if report[key] in (None, "") else str(report[key]).lower() if isinstance(report[key], bool) else report[key]))
    if report["why_not"]:
        print("do not remove: " + "; ".join(report["why_not"]))
    return 0
