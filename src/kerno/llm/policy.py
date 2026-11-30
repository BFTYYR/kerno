"""Per-repository permission to send anything to an external model. The default is DENY. A model on this machine needs no permission.

``kerno llm allow | deny | status``. The shield asks the user before an agent runs ``llm allow``: an agent must not grant itself permission.
"""

from __future__ import annotations

import sys
import time

from kerno import db, project
from kerno.shield import redactor


def get(repo_id: str, path=None) -> dict:
    conn = db.connect(path)
    try:
        row = conn.execute("SELECT allowed, updated_at, note FROM repo_llm_policy WHERE repo_id=?", (repo_id,)).fetchone()
    finally:
        conn.close()
    return {"allowed": bool(row and row[0]), "recorded": row is not None, "updated_at": row[1] if row else "", "note": row[2] if row else ""}


def put(repo_id: str, allowed: bool, note: str = "", path=None) -> None:
    conn = db.connect(path)
    try:
        conn.execute("INSERT OR REPLACE INTO repo_llm_policy(repo_id, allowed, updated_at, note) VALUES (?,?,?,?)",
                     (repo_id, 1 if allowed else 0, time.strftime("%Y-%m-%d %H:%M:%S"), redactor.redact(note)[:200]))
    finally:
        conn.close()


def label(cwd=None) -> str:
    owner = project.resolve(cwd)
    found = get(owner.repo_id)
    return "ALLOWED" if found["allowed"] else ("DENIED" if found["recorded"] else "DENIED_BY_DEFAULT")


def main(argv) -> int:
    import argparse
    from kerno import platform_io
    platform_io.setup_utf8()
    parser = argparse.ArgumentParser(prog="kerno llm", description="may this repository's content be sent to an external model?")
    parser.add_argument("action", choices=("allow", "deny", "status"))
    parser.add_argument("--note", default="")
    ns = parser.parse_args(argv)
    owner = project.resolve()
    if ns.action != "status":
        put(owner.repo_id, ns.action == "allow", ns.note)
    found = get(owner.repo_id)
    print("EXTERNAL_LLM: %s for %s%s%s" % (label(), owner.label, " since " + found["updated_at"] if found["recorded"] else "",
                                         " (%s)" % found["note"] if found["note"] else ""), file=sys.stdout)
    return 0
