"""``kerno instinct ...`` command line (see ``kerno.instincts.engine`` for the rules these commands enforce)."""

from __future__ import annotations

import sys
from typing import List

from kerno import project
from kerno.instincts import engine

USAGE = """usage: kerno instinct <command>
  add --rule "<rule>" --evidence "<what happened>" [--approve]
  list [--candidates | --status candidate|approved|rejected|archived|active|all] [--all-projects]
  approve <id> | reject <id> | archive <id>
  confirm <id> (+0.15) | contradict <id> (-0.25)   confidence maths; 0.05 is lost per 30 idle days; only approved rules >= 0.60 reach a session
  import <file.json>            candidates from a shared file (redacted; entries with paths or code are rejected)
  promote <id> [--force]        make a rule global (needs evidence from 2+ projects, or --force)
  export [--project | --global] approved rules, max 10 / 1,200 characters, no paths, no code
"""


def _line(item: dict) -> str:
    return "#%d [%s] conf=%.2f scope=%s evidence=%d%s  %s" % (item["id"], item["status"], item["confidence"], "global" if item["scope"] == "global" else "project", item["evidence"],
                                                            (" contradictions=%d" % item["contradictions"]) if item["contradictions"] else "", item["rule"])


def main(args: List[str]) -> int:
    import argparse
    from kerno import platform_io
    platform_io.setup_utf8()
    if not args or args[0] in ("-h", "--help", "help"):
        print(USAGE)
        return 0 if args else 2
    command, rest = args[0], args[1:]
    parser = argparse.ArgumentParser(prog="kerno instinct " + command, add_help=True)
    here = project.resolve().repo_id
    try:
        if command == "add":
            parser.add_argument("--rule", required=True)
            parser.add_argument("--evidence", required=True)
            parser.add_argument("--approve", action="store_true")
            ns = parser.parse_args(rest)
            result = engine.add(ns.rule, ns.evidence, here, source="manual", approve=ns.approve)
            print("instinct #%d %s (%s, evidence rows: %d)" % (result["id"], result["status"], "created" if result["created"] else "evidence added", result["evidence"]))
            return 0
        if command == "list":
            parser.add_argument("--status", default="active", choices=list(engine.STATUSES) + ["active", "all"])
            parser.add_argument("--all-projects", action="store_true")
            parser.add_argument("--candidates", action="store_true", help="same as --status candidate")
            ns = parser.parse_args(rest)
            rows = engine.list_rules(None if ns.all_projects else here, "candidate" if ns.candidates else ns.status)
            print("\n".join(_line(r) for r in rows) if rows else "no instincts")
            return 0
        if command in ("approve", "reject", "archive"):
            parser.add_argument("id", type=int)
            ns = parser.parse_args(rest)
            status = {"approve": "approved", "reject": "rejected", "archive": "archived"}[command]
            print("instinct #%d -> %s" % (ns.id, engine.set_status(ns.id, status, here)["status"]))
            return 0
        if command in ("confirm", "contradict"):
            parser.add_argument("id", type=int)
            ns = parser.parse_args(rest)
            result = engine.adjust(ns.id, here, engine.CONF_CONFIRM if command == "confirm" else -engine.CONF_CONTRADICT, contradiction=(command == "contradict"))
            print("instinct #%d [%s] effective confidence %.2f (contradictions: %d)" % (result["id"], result["status"], result["confidence"], result["contradictions"]))
            return 0
        if command == "import":
            parser.add_argument("file")
            ns = parser.parse_args(rest)
            result = engine.import_file(ns.file, here)
            print("imported %d candidate(s); rejected %d" % (result["accepted"], len(result["rejected"])))
            for line in result["rejected"][:10]:
                print("  rejected: " + line)
            return 0
        if command == "promote":
            parser.add_argument("id", type=int)
            parser.add_argument("--force", action="store_true")
            ns = parser.parse_args(rest)
            result = engine.promote(ns.id, here, ns.force)
            print("instinct #%d is now global (evidence from %d project(s))" % (result["id"], result["projects"]))
            return 0
        if command == "export":
            group = parser.add_mutually_exclusive_group()
            group.add_argument("--project", action="store_true")
            group.add_argument("--global", dest="is_global", action="store_true")
            ns = parser.parse_args(rest)
            text, skipped = engine.export_rules(here, "global" if ns.is_global else "project")
            print(text if text else "no approved rules to export")
            if skipped:
                print("(%d rule(s) skipped: code, or over the 10 rule / 1,200 character limit)" % skipped, file=sys.stderr)
            return 0
    except engine.InstinctError as exc:
        print("kerno instinct: %s" % exc, file=sys.stderr)
        return 1
    print(USAGE, file=sys.stderr)
    return 2
