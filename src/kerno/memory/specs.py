"""``kerno spec save|list|show|close``: the agreed "what we are building" for one repository BRANCH, so a compacted or brand-new chat does not re-ask it.

Parallel work trees of one repository share a database but not specs: a session sees the specs of its own branch, plus those with no recorded branch
(written before branches were tracked, or outside git). ``branch=None`` in the library functions means "every branch".

Every stored string passes ``redactor.redact``; the summary is capped at ``MAX_SUMMARY`` characters. Only ACTIVE specs reach a session, and only as one
block of at most ``BLOCK_CAP`` characters (the newest one).
"""

from __future__ import annotations

import json
import sys
import time

from kerno import db, project
from kerno.shield import redactor

GEARS = ("surgical", "standard", "deep")
MAX_SUMMARY = 2500
MAX_FILES = 40
BLOCK_CAP = 450
SLUG_MAX = 60


def _slug(text: str) -> str:
    slug = "".join(ch for ch in text.strip().lower().replace(" ", "-") if ch.isalnum() or ch in "-_.")[:SLUG_MAX]
    if not slug:
        raise ValueError("slug must contain letters, digits, - _ or .")
    return slug


def save(repo_id: str, slug: str, gear: str, summary: str, files=(), path=None, branch: str = "") -> dict:
    """Create or replace the spec ``slug`` of ``branch`` and (re)open it."""
    if gear not in GEARS:
        raise ValueError("gear must be one of: " + ", ".join(GEARS))
    clean = redactor.redact(summary).strip()
    if not clean:
        raise ValueError("--summary is empty")
    truncated = len(clean) > MAX_SUMMARY
    clean = clean[:MAX_SUMMARY]
    names = [redactor.redact(f.strip().replace("\\", "/"))[:200] for f in files if f.strip()][:MAX_FILES]
    key, now = _slug(slug), time.time()
    conn = db.connect(path)
    try:
        conn.execute("INSERT INTO spec_capsules(repo_id, branch, slug, gear, status, summary_md, files_json, created_at, updated_at) VALUES (?,?,?,?,'active',?,?,?,?) "
                     "ON CONFLICT(repo_id, branch, slug) DO UPDATE SET gear=excluded.gear, status='active', summary_md=excluded.summary_md, "
                     "files_json=excluded.files_json, updated_at=excluded.updated_at",
                     (repo_id, branch, key, gear, clean, json.dumps(names, ensure_ascii=False), now, now))
    finally:
        conn.close()
    return {"slug": key, "gear": gear, "chars": len(clean), "files": names, "truncated": truncated, "branch": branch}


_SELECT = "SELECT slug, gear, status, summary_md, files_json, updated_at, branch, id FROM spec_capsules WHERE repo_id=?"


def _row(row) -> dict:
    return {"slug": row[0], "gear": row[1], "status": row[2], "summary": row[3], "files": json.loads(row[4] or "[]"), "updated_at": row[5],
            "branch": row[6], "id": row[7]}


def _query(repo_id: str, branch, extra: str, params: tuple, order: str, path=None) -> list:
    """Own branch first, then rows with no recorded branch; another branch's rows are never returned unless ``branch`` is None."""
    sql, args = _SELECT + extra, (repo_id,) + params
    if branch is not None:
        sql += " AND branch IN (?, '') ORDER BY (branch = ?) DESC, " + order
        args += (branch, branch)
    else:
        sql += " ORDER BY " + order
    conn = db.connect(path)
    try:
        return [_row(r) for r in conn.execute(sql, args).fetchall()]
    finally:
        conn.close()


def get(repo_id: str, slug: str, path=None, branch=None):
    rows = _query(repo_id, branch, " AND slug=?", (_slug(slug),), "updated_at DESC, id DESC", path)
    return rows[0] if rows else None


def list_specs(repo_id: str, path=None, branch=None) -> list:
    return _query(repo_id, branch, "", (), "status, updated_at DESC, id DESC", path)


def active(repo_id: str, path=None, branch=None):
    """The most recently updated active spec this branch may see, or None."""
    rows = _query(repo_id, branch, " AND status='active'", (), "updated_at DESC, id DESC", path)
    return rows[0] if rows else None


def close(repo_id: str, slug: str, path=None, branch=None) -> bool:
    spec = get(repo_id, slug, path, branch)
    if spec is None:
        return False
    conn = db.connect(path)
    try:
        conn.execute("UPDATE spec_capsules SET status='closed', updated_at=? WHERE id=?", (time.time(), spec["id"]))
    finally:
        conn.close()
    return True


def render_active(repo_id: str, cli: str, path=None, branch=None) -> str:
    """The SessionStart block (<= BLOCK_CAP characters), or "". Best effort: a store problem must not block SessionStart."""
    try:
        spec = active(repo_id, path, branch)
    except Exception:
        return ""
    if spec is None:
        return ""
    head = "[kerno spec] Active spec: %s [%s] " % (spec["slug"], spec["gear"])
    tail = "\nFull text: %s spec show %s" % (cli, spec["slug"])
    files = (" | files: " + ", ".join(spec["files"][:4])) if spec["files"] else ""
    body = " ".join(spec["summary"].split()) + files
    room = BLOCK_CAP - len(head) - len(tail)
    if room < 60:                                  # an unusually long interpreter path: drop the command, keep the content
        tail, room = "", BLOCK_CAP - len(head)
    if len(body) > room:
        body = body[:room - 3] + "..."
    return head + body + tail


def main(argv) -> int:
    import argparse
    from kerno import platform_io
    platform_io.setup_utf8()
    parser = argparse.ArgumentParser(prog="kerno spec")
    sub = parser.add_subparsers(dest="command", required=True)
    saving = sub.add_parser("save")
    saving.add_argument("slug")
    saving.add_argument("--gear", choices=GEARS, default="standard")
    saving.add_argument("--summary", required=True)
    saving.add_argument("--files", default="")
    sub.add_parser("list").add_argument("--all-branches", action="store_true")
    for name in ("show", "close"):
        sub.add_parser(name).add_argument("slug")
    ns = parser.parse_args(argv)
    owner = project.resolve()
    repo_id, branch = owner.repo_id, owner.branch
    try:
        if ns.command == "save":
            result = save(repo_id, ns.slug, ns.gear, ns.summary, ns.files.split(","), branch=branch)
            print("spec %s [%s] saved, active (%d characters, %d file(s))%s" % (
                result["slug"], result["gear"], result["chars"], len(result["files"]), "; summary was cut at %d" % MAX_SUMMARY if result["truncated"] else ""))
            return 0
        if ns.command == "list":
            rows = list_specs(repo_id, branch=None if ns.all_branches else branch)
            for spec in rows:
                print("%-6s %-8s %s  [%s]%s  %s" % (spec["status"], spec["gear"], spec["slug"], time.strftime("%Y-%m-%d %H:%M", time.localtime(spec["updated_at"])),
                                                    (" on " + (spec["branch"] or "(no branch)")) if ns.all_branches else "", " ".join(spec["summary"].split())[:70]))
            if not rows:
                print("no specs for this branch (see --all-branches)" if not ns.all_branches else "no specs in this repository")
            return 0
        if ns.command == "show":
            spec = get(repo_id, ns.slug, branch=branch)
            if spec is None:
                print("no spec named %r in this repository" % ns.slug)
                return 1
            print("# %s [%s, %s]\n\n%s" % (spec["slug"], spec["gear"], spec["status"], spec["summary"]))
            if spec["files"]:
                print("\nfiles: " + ", ".join(spec["files"]))
            return 0
        if close(repo_id, ns.slug, branch=branch):
            print("spec %s closed" % _slug(ns.slug))
            return 0
        print("no spec named %r in this repository" % ns.slug)
        return 1
    except ValueError as exc:
        print("kerno spec: %s" % exc, file=sys.stderr)
        return 1
