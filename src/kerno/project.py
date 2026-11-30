"""Canonical project identity: ``id`` = ``<repo>__<branch>__<hash8>`` (one work tree + branch) and ``repo_id`` = ``<repo>__<hash8>`` (the whole repository).

``repo_id`` is what Kerno's long-lived knowledge is keyed by (approved instincts, ``kerno query``, stored runs): every linked worktree of one repository
resolves to the SAME ``repo_id`` (read from ``.git`` -> ``gitdir:`` -> ``commondir``, no git process), so a new chat in the Claude desktop app, which opens
a fresh ``.claude/worktrees/<random>`` folder on a throw-away branch, still sees yesterday's approved rules. ``id`` stays per work tree + branch and keys
the short-lived session capsules. Two different repositories never share a ``repo_id``.

Everything that must not leak between projects (session memory capsules, ``kerno query`` results) is keyed by this id.
* inside a git work tree: the real, case-folded path of the work-tree top level + the current branch (a detached HEAD becomes ``detached-<sha>``);
  worktrees of one repo are different projects because their top-level paths differ, and so are two branches of the same checkout;
* outside git: the real, case-folded working directory.
``os.path.realpath`` + ``os.path.normcase`` make ``C:/Repo``, ``c:\\repo`` and a symlinked path the same project on Windows.
"""

from __future__ import annotations

import os

_CACHE: dict = {}
GIT_TIMEOUT = 0.5
DEADLINE = None            # absolute time.perf_counter() value; hooks with a hard budget (SessionEnd) set it so git can never overrun it


class Project:
    __slots__ = ("id", "label", "root", "branch", "in_git", "repo_id", "repo_root")

    def __init__(self, id, label, root, branch, in_git, repo_id=None, repo_root=None):
        self.id, self.label, self.root, self.branch, self.in_git = id, label, root, branch, in_git
        self.repo_id, self.repo_root = repo_id or id, repo_root or root


def slug(text: str, limit: int = 24) -> str:
    out, last_dash = [], True
    for ch in text.lower():
        if ch.isascii() and ch.isalnum():
            out.append(ch)
            last_dash = False
        elif not last_dash:
            out.append("-")
            last_dash = True
    return "".join(out).strip("-")[:limit].strip("-")


def git(args, cwd: str, timeout: float = GIT_TIMEOUT):
    """Run git; returns stdout text or None on any failure (missing git, not a repo, timeout). Never raises."""
    import subprocess
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    if DEADLINE is not None:
        import time
        timeout = min(timeout, DEADLINE - time.perf_counter())
        if timeout <= 0.02:
            return None
    try:
        done = subprocess.run(["git"] + list(args), cwd=cwd, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL, creationflags=flags)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return done.stdout.decode("utf-8", errors="replace") if done.returncode == 0 else None


def _find_git(start: str):
    """(work-tree root, git dir) by walking up for ``.git``: a directory, or a ``gitdir:`` file (linked worktrees, submodules). No subprocess:
    on the Windows test machine one ``git`` call costs ~140 ms and SessionEnd has to finish in far less."""
    current = start
    while True:
        candidate = os.path.join(current, ".git")
        if os.path.isdir(candidate):
            return current, candidate
        if os.path.isfile(candidate):
            try:
                with open(candidate, encoding="utf-8", errors="replace") as fh:
                    line = fh.readline().strip()
            except OSError:
                line = ""
            if line.startswith("gitdir:"):
                gitdir = line[len("gitdir:"):].strip()
                return current, os.path.normpath(gitdir if os.path.isabs(gitdir) else os.path.join(current, gitdir))
        parent = os.path.dirname(current)
        if parent == current:
            return None
        current = parent


def _common_root(gitdir: str) -> str:
    """Top level of the MAIN work tree for a (possibly linked-worktree) git dir: ``<gitdir>/commondir`` points at the shared ``.git`` directory."""
    common = gitdir
    try:
        with open(os.path.join(gitdir, "commondir"), encoding="utf-8", errors="replace") as fh:
            relative = fh.readline().strip()
        if relative:
            common = os.path.normpath(relative if os.path.isabs(relative) else os.path.join(gitdir, relative))
    except OSError:
        common = gitdir
    return os.path.dirname(common) if os.path.basename(common) == ".git" else common


def _branch(gitdir: str) -> str:
    """Branch from ``HEAD`` (works before the first commit); a detached HEAD becomes ``detached-<sha7>``."""
    try:
        with open(os.path.join(gitdir, "HEAD"), encoding="utf-8", errors="replace") as fh:
            head = fh.readline().strip()
    except OSError:
        return "unknown-head"
    if head.startswith("ref:"):
        ref = head[4:].strip()
        return ref.split("refs/heads/", 1)[1] if "refs/heads/" in ref else ref.rsplit("/", 1)[-1]
    return "detached-" + head[:7] if head else "unknown-head"


def resolve(cwd=None, use_cache: bool = True) -> Project:
    start = os.path.realpath(cwd or os.getcwd())
    if use_cache and start in _CACHE:
        return _CACHE[start]
    import hashlib
    found = _find_git(start) if os.path.isdir(start) else None
    if found:
        root = os.path.normcase(os.path.realpath(found[0]))
        branch = _branch(found[1])
        label, in_git, key = slug(os.path.basename(root)) or "repo", True, root + "\0" + branch
        repo_root = os.path.normcase(os.path.realpath(_common_root(found[1])))
        repo_id = "%s__%s" % (slug(os.path.basename(repo_root)) or "repo", hashlib.sha256(repo_root.encode("utf-8", "replace")).hexdigest()[:8])
    else:
        root, branch, in_git = os.path.normcase(start), "", False
        label, key = slug(os.path.basename(root)) or "dir", root
        repo_id, repo_root = None, root
    project_id = "%s__%s__%s" % (label, slug(branch) or "nobranch", hashlib.sha256(key.encode("utf-8", "replace")).hexdigest()[:8])
    result = Project(project_id, label, root, branch, in_git, repo_id, repo_root)
    if use_cache:
        _CACHE[start] = result
    return result
