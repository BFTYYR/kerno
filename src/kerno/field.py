"""``kerno report --field``: what Kerno actually did on this machine, from local files only (no network, no model, nothing written to a project)."""

from __future__ import annotations

import os
import time

from kerno import config, fieldlog, project

COMMANDS = ("run", "query", "map", "sym", "impact", "demo", "llm", "install-git-hook", "session", "worktree-info", "instinct", "spec", "verify",
            "audit", "budget", "rules", "scout", "critique", "eye", "distill", "doctor", "report", "install", "repair", "uninstall", "print-hooks")
CATCHES = (("stop", "stop_gate_warn"), ("stop", "stop_gate_block"), ("pre_tool", "evidence_warn"), ("pre_tool", "evidence_block"))
BYPASSES = (("stop", "stop_gate_bypass"), ("pre_tool", "evidence_bypass"))


def percentile(values: list, share: float) -> float:
    """Nearest-rank percentile; 0.0 for no data."""
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, -int(-share * len(ordered) // 1))
    return ordered[min(rank, len(ordered)) - 1]


def _database():
    """Read-only connection, or None: a report never creates or migrates anything."""
    path = os.path.join(config.home_str(), "kerno.sqlite")
    if not os.path.isfile(path):
        return None
    import sqlite3
    from pathlib import Path
    try:
        return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=1.0)
    except sqlite3.Error:
        return None


def build(days: int = 14, target: str = None, now: float = None) -> dict:
    now = time.time() if now is None else now
    since = now - days * 86400
    repo_id = ""
    if target:
        owner = project.resolve(target, use_cache=False)
        repo_id = owner.repo_id
    rows = fieldlog.read(since)
    hooks, commands = {}, {name: 0 for name in COMMANDS}
    here = 0
    for _when, kind, name, ms, row_repo in rows:
        if kind == "hook":
            hooks.setdefault(name, []).append(ms)
            here += 1 if repo_id and row_repo == repo_id else 0
        elif kind == "cli" and name in commands:
            commands[name] += 1
    every = [ms for values in hooks.values() for ms in values]
    report = {
        "days": days, "target_repo_id": repo_id,
        "hook_calls": {"total": len(every), "in_target_repo": here if repo_id else None, "p50_ms": percentile(every, 0.5), "p95_ms": percentile(every, 0.95),
                       "events": {name: {"calls": len(v), "p50_ms": percentile(v, 0.5), "p95_ms": percentile(v, 0.95)} for name, v in sorted(hooks.items())}},
        "gates": {}, "friction_rate": None, "savings": {"fold_events": 0, "fold_bytes_saved": 0, "run_bytes_saved": 0, "code_reads_passed_whole": 0},
        "commands": {name: count for name, count in commands.items() if count}, "never_used": [name for name, count in commands.items() if not count],
        "first_data_at": min((row[0] for row in rows), default=None),
    }
    conn = _database()
    counts = {}
    if conn is not None:
        import sqlite3
        try:
            for component, action, number, bytes_in, bytes_out in conn.execute(
                    "SELECT component, action, COUNT(*), COALESCE(SUM(bytes_in),0), COALESCE(SUM(bytes_out),0) FROM telemetry_events WHERE created_at >= ? "
                    "GROUP BY component, action", (since,)):
                counts[(component, action)] = (number, bytes_in, bytes_out)
            where, args = ("AND project_id = ?", (since, repo_id)) if repo_id else ("", (since,))
            saved = conn.execute("SELECT COALESCE(SUM(raw_bytes - summary_bytes),0) FROM command_runs WHERE created_at >= ? " + where, args).fetchone()[0]
            report["savings"]["run_bytes_saved"] = max(0, saved)
        except sqlite3.Error:
            pass
        finally:
            conn.close()
    report["gates"] = {"%s" % action: counts.get((component, action), (0, 0, 0))[0] for component, action in CATCHES + BYPASSES}
    report["gates"]["shield_deny"] = counts.get(("pre_tool", "deny"), (0, 0, 0))[0]
    report["gates"]["shield_ask"] = counts.get(("pre_tool", "ask"), (0, 0, 0))[0]
    report["gates"]["read_redirect"] = counts.get(("pre_tool", "redirect"), (0, 0, 0))[0]
    caught = sum(report["gates"][action] for _c, action in CATCHES)
    skipped = sum(report["gates"][action] for _c, action in BYPASSES)
    report["friction_rate"] = round(skipped / (caught + skipped), 3) if caught + skipped else None
    fold = counts.get(("post_tool", "compress"), (0, 0, 0))
    report["savings"]["fold_events"] = fold[0]
    report["savings"]["fold_bytes_saved"] = max(0, fold[1] - fold[2])
    report["savings"]["code_reads_passed_whole"] = counts.get(("post_tool", "code_read_whole"), (0, 0, 0))[0]
    return report


def render(report: dict) -> str:
    calls, gates, savings = report["hook_calls"], report["gates"], report["savings"]
    lines = ["kerno report --field | last %d days | local data only" % report["days"]]
    if report["first_data_at"]:
        lines.append("  call and command counting started %s" % time.strftime("%Y-%m-%d %H:%M", time.localtime(report["first_data_at"])))
    lines += ["", "HOOK CALLS (time inside the Kerno process; interpreter start-up is not included)",
              "  total %d | p50 %.1f ms | p95 %.1f ms" % (calls["total"], calls["p50_ms"], calls["p95_ms"])]
    if calls["in_target_repo"] is not None:
        lines.append("  of these in the target repository: %d" % calls["in_target_repo"])
    for name, row in calls["events"].items():
        lines.append("  %-15s n=%-6d p50 %7.1f ms  p95 %7.1f ms" % (name, row["calls"], row["p50_ms"], row["p95_ms"]))
    rate = "no gate activity" if report["friction_rate"] is None else "%.0f%%" % (100 * report["friction_rate"])
    lines += ["", "GATES (whole machine)",
              "  unproven work caught: Stop warn %d, Stop block %d, commit warn %d, commit block %d" % (
                  gates["stop_gate_warn"], gates["stop_gate_block"], gates["evidence_warn"], gates["evidence_block"]),
              "  KERNO_ALLOW_UNVERIFIED bypasses: Stop %d, commit %d | friction (bypassed / all) %s" % (gates["stop_gate_bypass"], gates["evidence_bypass"], rate),
              "  shield: denied %d, asked %d, big reads redirected %d" % (gates["shield_deny"], gates["shield_ask"], gates["read_redirect"]),
              "", "OUTPUT",
              "  PostToolUse folds %d, %d bytes kept out (whole machine) | kerno run folding %d bytes (%s)" % (
                  savings["fold_events"], savings["fold_bytes_saved"], savings["run_bytes_saved"], "target repository" if report["target_repo_id"] else "whole machine"),
              "  deliberate code reads passed through whole: %d" % savings["code_reads_passed_whole"],
              "", "COMMANDS"]
    used = ", ".join("%s %d" % item for item in sorted(report["commands"].items(), key=lambda kv: -kv[1]))
    lines.append("  used: " + (used or "none"))
    lines.append("  never used: " + (", ".join(report["never_used"]) or "-"))
    return "\n".join(lines)


def main(argv) -> int:
    import argparse
    from kerno import platform_io
    platform_io.setup_utf8()
    parser = argparse.ArgumentParser(prog="kerno report")
    parser.add_argument("--field", action="store_true", help="real use on this machine (the only report for now)")
    parser.add_argument("--days", type=int, default=14)
    parser.add_argument("--target", default=None, help="also count what belongs to this repository (read only)")
    parser.add_argument("--json", action="store_true")
    ns = parser.parse_args(argv)
    if not ns.field:
        parser.error("choose a report: --field")
    if ns.target and not os.path.isdir(ns.target):
        parser.error("--target is not a directory")
    result = build(max(1, ns.days), ns.target)
    if ns.json:
        import json
        print(json.dumps(result, indent=2))
    else:
        print(render(result))
    return 0
