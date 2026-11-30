"""``kerno`` command line.

  kerno run [--timeout S] [--max-chars N] [--shell] -- <command...>   run, fold the output, keep the exit code
  kerno query "<term>" [--id N] [--limit K] [--all-projects]          search the stored raw output of THIS project (BM25)
  kerno query --id N --lines A-B                                      print an exact line range
  kerno query --file PATH "<term>"                                    matching lines (+/-2) of one big file, redacted, <= 4000 chars
  kerno query --scope events "<term>"                                 past PreCompact/SessionEnd/notes of THIS repository (BM25)
  kerno map [--scope DIR] [--max-chars N]                             compact map of files and top-level symbols (<= 3500 chars)
  kerno sym <name or words> [--limit N]                               where a function/class lives: path, lines, signature, call sites
  kerno impact <file or symbol> [--depth 2] [--json]                  who depends on it, referencing lines, which tests to run
  kerno demo                                                          four measurements on a temporary project (no key, no network)
  kerno llm allow|deny|status [--note ...]                            may THIS repository be sent to an external model? (default: no)
  kerno map --warm                                                    build the symbol and import caches once
  kerno install-git-hook [--uninstall]                                git pre-commit: changed-files gate plus the affected tests
  kerno session save|load|list|delete <alias> [--note ...]            snapshot of branch, status, spec and note for parallel work
  kerno worktree-info [--json]                                        is this a work tree, whose, and is it safe to remove
  kerno instinct add|list|approve|reject|archive|promote|export   evidence-based rules (see: kerno instinct --help)
  kerno spec save|list|show|close <slug>                              the agreed "what we are building"; the active one reaches new sessions
  kerno verify [--scope PATH] [--json] [--changed] [--base REF]       5-phase deterministic gate, exit 1 on any FAIL
  kerno audit [--target DIR] [--json]                                 read-only security score of the project and agent settings
  kerno budget [--target DIR] [--window N] [--json]                   what a new chat pays before the first message
  kerno report --field [--days 14] [--target DIR] [--json]            real use on this machine: hook latency, gate catches, bypasses, folding
  kerno rules list|show <name>                                        four on-demand rule cards
  kerno scout "<task>" | critique | eye <png> | distill               optional LLM specialists (opt-in, capped, single shot)
  kerno doctor [--json] [--target DIR] [--fix [--dry-run]]            health, Net-ROI, dead-weight and conflicts; writes only with --fix
  kerno install|repair|uninstall [--scope project|user] [--profile minimal|standard|strict] [--target DIR] [--dry-run]
  kerno print-hooks                                                   validated hooks block for a Claude Code settings file
  kerno hook <event>                                                  hook entry point (normally called via bin/kerno_hook.py)
"""

from __future__ import annotations

import sys

from kerno import __version__

USAGE = __doc__


def _run(args) -> int:
    import argparse
    from kerno import platform_io
    from kerno.runner import executor
    platform_io.setup_utf8()
    parser = argparse.ArgumentParser(prog="kerno run", add_help=True)
    parser.add_argument("--timeout", type=float, default=executor.DEFAULT_TIMEOUT)
    parser.add_argument("--max-chars", type=int, default=executor.DEFAULT_MAX_CHARS)
    parser.add_argument("--shell", action="store_true", help="treat the rest as ONE shell command string")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    ns = parser.parse_args(args)
    command = ns.command[1:] if ns.command[:1] == ["--"] else ns.command
    if not command:
        print("kerno run: no command given (use: kerno run -- <command>)", file=sys.stderr)
        return 2
    from kerno import hookconfig
    cli = hookconfig.cli_prefix()
    if ns.shell:
        return executor.run(shell_command=" ".join(command), timeout=ns.timeout, max_chars=ns.max_chars, cli=cli)
    return executor.run(argv=command, timeout=ns.timeout, max_chars=ns.max_chars, cli=cli)


def _query(args) -> int:
    import argparse
    import re
    from kerno import platform_io
    from kerno.runner import search
    platform_io.setup_utf8()
    parser = argparse.ArgumentParser(prog="kerno query")
    parser.add_argument("term", nargs="?", default="")
    parser.add_argument("--id", type=int, default=None)
    parser.add_argument("--limit", type=int, default=15)
    parser.add_argument("--lines", default=None, help="A-B (needs --id)")
    parser.add_argument("--all-projects", action="store_true", help="search every project (default: the current project only)")
    parser.add_argument("--file", default=None, help="search ONE file (streamed, redacted) instead of stored command output")
    parser.add_argument("--scope", choices=("output", "events"), default="output", help="events: past PreCompact/SessionEnd summaries of this repository")
    ns = parser.parse_args(args)
    from kerno import project
    if ns.file:
        from kerno.symbols import views
        print(views.query_file(ns.file, ns.term))
        return 0
    if ns.scope == "events":
        from kerno.memory import events
        print(events.search(project.resolve().repo_id, ns.term))
        return 0
    scope = None if ns.all_projects else project.resolve().repo_id
    if ns.lines:
        match = re.fullmatch(r"(\d+)-(\d+)", ns.lines)
        if not match or ns.id is None:
            print("kerno query: --lines needs --id N and a range like 100-140", file=sys.stderr)
            return 2
        print(search.lines_view(ns.id, int(match.group(1)), int(match.group(2)), project=scope))
        return 0
    print(search.query(ns.term, ns.id, ns.limit, project=scope))
    return 0


def _map(args) -> int:
    import argparse
    from kerno import platform_io
    from kerno.symbols import views
    platform_io.setup_utf8()
    parser = argparse.ArgumentParser(prog="kerno map")
    parser.add_argument("--scope", default="")
    parser.add_argument("--max-chars", type=int, default=views.MAP_MAX)
    parser.add_argument("--warm", action="store_true", help="only build or refresh the symbol and import caches")
    ns = parser.parse_args(args)
    if ns.warm:
        import time
        from kerno import project
        from kerno.symbols import impact
        owner = project.resolve()
        started = time.perf_counter()
        views.build_map(max_chars=400)
        done = impact.refresh(owner.repo_id, owner.root)
        print("kerno map --warm: %d source files, %d (re)parsed, %.1f s" % (done["files"], done["parsed"], time.perf_counter() - started))
        return 0
    print(views.build_map(scope=ns.scope, max_chars=min(max(ns.max_chars, 400), views.MAP_MAX)))
    return 0


def _sym(args) -> int:
    import argparse
    from kerno import platform_io
    from kerno.symbols import views
    platform_io.setup_utf8()
    parser = argparse.ArgumentParser(prog="kerno sym")
    parser.add_argument("query", nargs="+")
    parser.add_argument("--limit", type=int, default=15)
    ns = parser.parse_args(args)
    print(views.find_symbols(" ".join(ns.query), limit=min(max(ns.limit, 1), 50)))
    return 0


def _count(command: str) -> bool:
    """Command usage for ``kerno report --field``; unknown words and hook calls are not counted."""
    try:
        from kerno import field, fieldlog
        return command in field.COMMANDS and fieldlog.append("cli", command)
    except Exception:
        return False


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    cmd = argv[0] if argv else "--version"
    _count(cmd)
    if cmd in ("--help", "-h", "help"):
        print(USAGE)
        return 0
    if cmd in ("--version", "-V", "version"):
        print("kerno " + __version__)
        return 0
    if cmd == "report":
        from kerno import field
        return field.main(argv[1:])
    if cmd == "run":
        return _run(argv[1:])
    if cmd in ("query", "search"):
        return _query(argv[1:])
    if cmd == "map":
        return _map(argv[1:])
    if cmd == "sym":
        return _sym(argv[1:])
    if cmd == "session":
        from kerno.memory import notes
        return notes.main(argv[1:])
    if cmd == "instinct":
        from kerno.instincts import cli as instinct_cli
        return instinct_cli.main(argv[1:])
    if cmd in ("scout", "critique", "eye", "distill"):
        from kerno.llm import cli as llm_cli
        return llm_cli.main(cmd, argv[1:])
    if cmd == "impact":
        from kerno.symbols import impact
        return impact.main(argv[1:])
    if cmd == "demo":
        from kerno import demo
        return demo.main(argv[1:])
    if cmd == "install-git-hook":
        from kerno import githook
        return githook.main(argv[1:])
    if cmd == "llm":
        from kerno.llm import policy
        return policy.main(argv[1:])
    if cmd == "worktree-info":
        from kerno import worktree
        return worktree.main(argv[1:])
    if cmd == "spec":
        from kerno.memory import specs
        return specs.main(argv[1:])
    if cmd == "audit":
        from kerno import audit
        return audit.main(argv[1:])
    if cmd == "budget":
        from kerno import budget
        return budget.main(argv[1:])
    if cmd == "rules":
        from kerno import rules
        return rules.main(argv[1:])
    if cmd == "verify":
        from kerno.verify import pipeline
        return pipeline.main(argv[1:])
    if cmd == "doctor":
        from kerno import doctor
        return doctor.main(argv[1:])
    if cmd in ("install", "repair", "uninstall"):
        from kerno import installer
        return installer.main(cmd, argv[1:])
    if cmd == "print-hooks":
        from kerno import hookconfig
        config = hookconfig.render()
        problems = hookconfig.validate(config)
        if problems:
            print("\n".join(problems), file=sys.stderr)
            return 1
        print(hookconfig.dumps(config))
        return 0
    if cmd == "hook":
        from kerno.hooks.dispatcher import main as hook_main
        return hook_main(["kerno"] + argv[1:])
    print(USAGE, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
