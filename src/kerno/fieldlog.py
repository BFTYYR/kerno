"""One short line per hook call and CLI command, so ``kerno report --field`` can count real use without a database write on the hot path.

``<KERNO_HOME>/field.log``: time, kind (hook|cli), name, milliseconds inside the process, repository id. No paths, commands or content.
The file is cut to its newer half when it passes ``MAX_BYTES``. Every failure is silent: counting must never affect a hook.
"""

from __future__ import annotations

import os
import time

from kerno import config

MAX_BYTES = 2_000_000
NAME = "field.log"


def path() -> str:
    return os.path.join(config.home_str(), NAME)


def append(kind: str, name: str, ms: float = 0.0, repo_id: str = "") -> bool:
    try:
        target = path()
        os.makedirs(os.path.dirname(target), exist_ok=True)
        if os.path.exists(target) and os.path.getsize(target) > MAX_BYTES:
            with open(target, "rb") as fh:
                fh.seek(-MAX_BYTES // 2, os.SEEK_END)
                kept = fh.read().split(b"\n", 1)[-1]
            with open(target, "wb") as fh:
                fh.write(kept)
        with open(target, "a", encoding="utf-8") as fh:
            fh.write("%d\t%s\t%s\t%.1f\t%s\n" % (time.time(), kind, name, ms, repo_id))
        return True
    except OSError:
        return False


def read(since: float):
    """(time, kind, name, ms, repo_id) rows newer than ``since``; damaged lines are skipped."""
    try:
        with open(path(), "rb") as fh:
            lines = fh.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return []
    rows = []
    for line in lines:
        parts = line.split("\t")
        if len(parts) != 5:
            continue
        try:
            when, ms = float(parts[0]), float(parts[3])
        except ValueError:
            continue
        if when >= since:
            rows.append((when, parts[1], parts[2], ms, parts[4]))
    return rows
