"""``kerno session save|load|list|delete <alias>``: a redacted, per-repository snapshot for parallel work: branch, ``git status``, the active spec
and your note (<= 2,500 characters). The snapshot is kept in ``session_notes`` (never pruned) and also indexed in ``session_events``."""

from __future__ import annotations

import sys
import time

from kerno import db, project
from kerno.shield import redactor

MAX_CHARS = 1500
SNAPSHOT_CHARS = 2500
ALIAS_MAX = 40


def _alias(text: str) -> str:
    alias = "".join(ch for ch in text.strip().lower() if ch.isalnum() or ch in "-_.")[:ALIAS_MAX]
    if not alias:
        raise ValueError("alias must contain letters, digits, - _ or .")
    return alias


def save(repo_id: str, alias: str, text: str, path=None) -> int:
    clean = redactor.redact(text).strip()
    if not clean:
        raise ValueError("nothing to save: give the note text")
    clean = clean[:MAX_CHARS]
    now = time.time()
    conn = db.connect(path)
    try:
        conn.execute("INSERT INTO session_notes(repo_id, alias, text, created_at, updated_at) VALUES (?,?,?,?,?) "
                     "ON CONFLICT(repo_id, alias) DO UPDATE SET text=excluded.text, updated_at=excluded.updated_at", (repo_id, _alias(alias), clean, now, now))
    finally:
        conn.close()
    from kerno.memory import events
    events.record(repo_id, "note", "Session note %s: %s" % (_alias(alias), clean), path=path)
    return len(clean)


def save_snapshot(alias: str, note: str = "", cwd=None, path=None) -> int:
    """Store where this work tree stands under ``alias``; returns the stored length."""
    from kerno.memory import events, gather, specs
    owner = project.resolve(cwd)
    name = _alias(alias)
    lines = ["[kerno session %s] saved %s | branch: %s" % (name, time.strftime("%Y-%m-%d %H:%M"), owner.branch or "(not a git work tree)")]
    if note.strip():
        lines.append("Note: " + note.strip()[:MAX_CHARS])
    status = gather.status_lines(cwd or ".") if owner.in_git else []
    lines.append("Uncommitted: " + ("; ".join(s.strip() for s in status) if status else "nothing"))
    spec = specs.active(owner.repo_id, path, branch=owner.branch)
    if spec:
        lines.append("Active spec: %s [%s] %s" % (spec["slug"], spec["gear"], " ".join(spec["summary"].split())[:700]))
    text = redactor.redact("\n".join(lines))[:SNAPSHOT_CHARS]
    now = time.time()
    conn = db.connect(path)
    try:
        conn.execute("INSERT INTO session_notes(repo_id, alias, text, created_at, updated_at) VALUES (?,?,?,?,?) "
                     "ON CONFLICT(repo_id, alias) DO UPDATE SET text=excluded.text, updated_at=excluded.updated_at", (owner.repo_id, name, text, now, now))
    finally:
        conn.close()
    events.record(owner.repo_id, "session:" + name, text, path=path)
    return len(text)


def load(repo_id: str, alias: str, path=None):
    conn = db.connect(path)
    try:
        row = conn.execute("SELECT text FROM session_notes WHERE repo_id=? AND alias=?", (repo_id, _alias(alias))).fetchone()
    finally:
        conn.close()
    return row[0] if row else None


def list_notes(repo_id: str, path=None):
    conn = db.connect(path)
    try:
        return conn.execute("SELECT alias, updated_at, substr(text,1,60) FROM session_notes WHERE repo_id=? ORDER BY updated_at DESC", (repo_id,)).fetchall()
    finally:
        conn.close()


def delete(repo_id: str, alias: str, path=None) -> bool:
    conn = db.connect(path)
    try:
        return conn.execute("DELETE FROM session_notes WHERE repo_id=? AND alias=?", (repo_id, _alias(alias))).rowcount > 0
    finally:
        conn.close()


def main(args) -> int:
    from kerno import platform_io
    platform_io.setup_utf8()
    usage = 'usage: kerno session save <alias> [--note "..."] | load <alias> | list | delete <alias>'
    if not args or args[0] in ("-h", "--help"):
        print(usage)
        return 0 if args else 2
    repo_id = project.resolve().repo_id
    command = args[0]
    try:
        if command == "save" and len(args) >= 2:
            rest, words, index = args[2:], [], 0
            while index < len(rest):
                if rest[index] == "--note" and index + 1 < len(rest):
                    words.append(rest[index + 1])
                    index += 2
                    continue
                words.append(rest[index][7:] if rest[index].startswith("--note=") else rest[index])      # the old positional form still works
                index += 1
            print("saved %r (%d characters)" % (_alias(args[1]), save_snapshot(args[1], " ".join(words))))
            return 0
        if command == "load" and len(args) == 2:
            text = load(repo_id, args[1])
            print(text if text is not None else "no note named %r in this repository" % args[1])
            return 0 if text is not None else 1
        if command == "list":
            rows = list_notes(repo_id)
            for alias, updated, head in rows:
                print("%s  [%s]  %s" % (alias, time.strftime("%Y-%m-%d %H:%M", time.localtime(updated)), " ".join(head.split())))
            if not rows:
                print("no notes in this repository")
            return 0
        if command == "delete" and len(args) == 2:
            print("deleted" if delete(repo_id, args[1]) else "no such note")
            return 0
    except ValueError as exc:
        print("kerno session: %s" % exc, file=sys.stderr)
        return 1
    print(usage, file=sys.stderr)
    return 2
