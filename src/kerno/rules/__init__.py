"""``kerno rules list | show <name>``: four tiny rule cards, read only when asked. They are NEVER injected at session start."""

from __future__ import annotations

import sys
from pathlib import Path

NAMES = ("hygiene", "testing", "security", "ui-density")
DIRECTORY = Path(__file__).resolve().parent


def read(name: str) -> str:
    if name not in NAMES:
        raise ValueError("unknown rule %r (available: %s)" % (name, ", ".join(NAMES)))
    return (DIRECTORY / (name + ".md")).read_text(encoding="utf-8")


def main(argv) -> int:
    from kerno import platform_io
    platform_io.setup_utf8()
    if argv == ["list"]:
        for name in NAMES:
            print("%-12s %s" % (name, read(name).splitlines()[0].lstrip("# ")))
        return 0
    if len(argv) == 2 and argv[0] == "show":
        try:
            print(read(argv[1]).rstrip())
        except ValueError as exc:
            print("kerno rules: %s" % exc, file=sys.stderr)
            return 1
        return 0
    print("usage: kerno rules list | show <%s>" % "|".join(NAMES), file=sys.stderr)
    return 2
