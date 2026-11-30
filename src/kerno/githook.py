"""``kerno install-git-hook [--uninstall]``: a local ``pre-commit`` that runs the changed-files gate, including the tests that reach the change.

It also covers what the agent hooks cannot see: commits typed by a person or made by other tools. An existing hook is kept as ``pre-commit.kerno-bak``
and runs first. ``git commit --no-verify`` skips it, as for any git hook.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from kerno import hookconfig, platform_io, project

MARK = "# kerno-managed pre-commit"
BACKUP = "pre-commit.kerno-bak"


def hooks_dir(root: str) -> Path:
    out = project.git(["rev-parse", "--git-path", "hooks"], root, timeout=10.0)     # honours core.hooksPath and linked worktrees
    if not out:
        raise ValueError("not a git repository")
    path = Path(out.strip())
    return path if path.is_absolute() else Path(root) / path


def script() -> str:
    cli = hookconfig.absolute_cli()
    return "\n".join([
        "#!/bin/sh",
        MARK + " (remove with: kerno install-git-hook --uninstall)",
        'previous="$(dirname "$0")/%s"' % BACKUP,
        'if [ -x "$previous" ]; then "$previous" "$@" || exit $?; fi',
        "# git exports GIT_INDEX_FILE and friends to hooks; tests that create their own repositories must not inherit them",
        "unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_PREFIX GIT_OBJECT_DIRECTORY GIT_AUTHOR_NAME GIT_AUTHOR_EMAIL GIT_AUTHOR_DATE",
        "exec %s verify --changed --affected-tests --wiring" % cli,
        ""])


def install(root: str) -> str:
    folder = hooks_dir(root)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / "pre-commit"
    note = ""
    if target.exists() and MARK not in target.read_text(encoding="utf-8", errors="replace"):
        backup = folder / BACKUP
        if backup.exists():
            raise ValueError("%s already exists; merge the two hooks by hand first" % backup)
        os.replace(target, backup)
        note = " (your previous hook is kept as %s and runs first)" % BACKUP
    platform_io.atomic_write_bytes(target, script().encode("utf-8"))          # LF endings: sh must be able to read it
    os.chmod(target, 0o755)
    return "installed %s%s" % (target, note)


def uninstall(root: str) -> str:
    folder = hooks_dir(root)
    target, backup = folder / "pre-commit", folder / BACKUP
    if not target.exists() or MARK not in target.read_text(encoding="utf-8", errors="replace"):
        return "no Kerno pre-commit hook here; nothing changed"
    target.unlink()
    if backup.exists():
        os.replace(backup, target)
        return "removed; your previous pre-commit hook is back"
    return "removed %s" % target


def main(argv) -> int:
    import argparse
    platform_io.setup_utf8()
    parser = argparse.ArgumentParser(prog="kerno install-git-hook")
    parser.add_argument("--uninstall", action="store_true")
    ns = parser.parse_args(argv)
    owner = project.resolve()
    if not owner.in_git:
        print("kerno install-git-hook: not inside a git repository", file=sys.stderr)
        return 1
    root = project._find_git(os.path.realpath(os.getcwd()))[0]
    try:
        print("kerno install-git-hook: " + (uninstall(root) if ns.uninstall else install(root)))
    except (OSError, ValueError) as exc:
        print("kerno install-git-hook: %s" % exc, file=sys.stderr)
        return 1
    return 0
