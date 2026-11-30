"""``kerno session save|load|list|delete <alias>``: short, redacted, per-repository notes for parallel work on one machine (<= 1,500 characters)."""

from __future__ import annotations

import sys
import time

from kerno import db, project
from kerno.shield import redactor

MAX_CHARS = 1500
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
    usage = 'usage: kerno session save <alias> "<note text>" | load <alias> | list | delete <alias>'
    if not args or args[0] in ("-h", "--help"):
        print(usage)
        return 0 if args else 2
    repo_id = project.resolve().repo_id
    command = args[0]
    try:
        if command == "save" and len(args) >= 3:
            print("saved %r (%d characters)" % (_alias(args[1]), save(repo_id, args[1], " ".join(args[2:]))))
            return 0
        if command == "load" and len(args) == 2:
            text = load(repo_id, args[1])
            print(text if text is not None else "no note named %r in this repository" % args[1])
            return 0 if text is not None else 1
        if command == "list":
            rows = list_notes(repo_id)
            for alias, updated, head in rows:
                print("%s  [%s]  %s" % (alias, time.strftime("%Y-%m-%d %H:%M", time.localtime(updated)), head))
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
