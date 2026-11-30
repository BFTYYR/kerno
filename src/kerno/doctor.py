"""``kerno doctor``: health, Net-ROI, dead-weight and conflict audit. Without ``--fix`` it NEVER writes to any settings file (see ``kerno.doctor_fix``).

* HEALTH: errors in ``<KERNO_HOME>/hook_errors.log`` during the last 24 h (0 = GREEN, else RED + the last 3 lines).
* NET-ROI: measured from the SQLite telemetry (numbers only) and from ``kerno run`` records. Tokens are bytes/4, an ESTIMATE, labelled as such.
  Net = bytes the model did not have to read, minus characters Kerno injected (SessionStart). A negative net is reported as NEGATIVE.
* LATENCY: median/p95 of the durations Kerno recorded itself (PostToolUse folds, SessionStart, PreCompact, SessionEnd). PreToolUse only logs
  blocks/asks, so its latency comes from ``benchmarks/run_bench.py``, not from here.
* DEAD-WEIGHT: approved instincts whose gate command was not run for 30 days, stale candidates, hooks that never produced a single event.
* CONFLICT: ctx-slim / trim_output / rtk style hooks in the settings files under ``--target`` and in the user's ``~/.claude``.
"""

from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional

from kerno import config, installer, platform_io

DAY = 86400.0
SESSION_END_BUDGET_MS = 1500.0
STALE_DAYS = 30


def _percentile(values: List[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, int(round(q * (len(ordered) - 1)))))]


def health(now: Optional[float] = None) -> Dict:
    now = time.time() if now is None else now
    path = Path(config.home_str()) / "hook_errors.log"
    recent: List[str] = []
    if path.exists():
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            head, _, _rest = line.partition(" ")
            if head.isdigit() and now - int(head) <= DAY:
                recent.append(line)
    return {"status": "RED" if recent else "GREEN", "errors_24h": len(recent), "last": recent[-3:], "log": str(path)}


def _db_rows(sql: str, params=()) -> List[tuple]:
    from kerno import db
    conn = db.connect()
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def roi() -> Dict:
    """Aggregate telemetry + kerno-run records. ``available`` is False when Kerno has recorded nothing yet."""
    if not config.db_path().exists():
        return {"available": False}
    folds = _db_rows("SELECT COUNT(*), COALESCE(SUM(bytes_in),0), COALESCE(SUM(bytes_out),0) FROM telemetry_events WHERE component='post_tool' AND action='compress'")[0]
    masked = _db_rows("SELECT COALESCE(SUM(bytes_in),0) FROM telemetry_events WHERE component='shield' AND action='redact'")[0][0]
    runs = _db_rows("SELECT COUNT(*), COALESCE(SUM(raw_bytes),0), COALESCE(SUM(summary_bytes),0) FROM command_runs WHERE source='run' AND summary_bytes < raw_bytes")[0]
    injected = _db_rows("SELECT COUNT(*), COALESCE(SUM(injected_chars),0) FROM telemetry_events WHERE component='session_start'")[0]
    blocks = dict(_db_rows("SELECT action, COUNT(*) FROM telemetry_events WHERE component='pre_tool' GROUP BY action"))
    avoided_bytes = int(_db_rows("SELECT COALESCE(SUM(bytes_in),0) FROM telemetry_events WHERE component='pre_tool' AND action='redirect'")[0][0])
    raw = int(folds[1]) + int(runs[1])
    seen = int(folds[2]) + int(runs[2])
    saved = raw - seen
    injected_all = int(_db_rows("SELECT COALESCE(SUM(injected_chars),0) FROM telemetry_events")[0][0])
    denial_tokens = int(_db_rows("SELECT COALESCE(SUM(denial_penalty),0) FROM telemetry_events")[0][0])
    saved_tokens, injected_tokens = saved // 4, injected_all // 4
    net_tokens = saved_tokens - denial_tokens - injected_tokens          # the Constitution's formula: gross saving minus refusal penalty minus injected context
    net = saved - injected_all
    activity = int(folds[0]) + int(runs[0]) + injected_all + denial_tokens
    return {
        "gross_saved_tokens": saved_tokens, "denial_penalty_tokens": denial_tokens, "injected_tokens": injected_tokens, "net_roi_tokens": net_tokens,
        "flags": ["NET_NEGATIVE"] if (activity and net_tokens <= 0) else [],
        "available": True, "folds": int(folds[0]), "kerno_runs_compressed": int(runs[0]),
        "raw_bytes": raw, "seen_bytes": seen, "saved_bytes": saved, "saved_pct": round(100.0 * saved / raw, 1) if raw else 0.0,
        "approx_tokens_saved": saved // 4, "injected_chars": int(injected[1]), "session_starts": int(injected[0]),
        "net_bytes": net, "net_tokens": net_tokens, "negative": bool(activity and net_tokens <= 0), "secrets_masked": int(masked),
        "shield_blocks": int(blocks.get("deny", 0)), "shield_asks": int(blocks.get("ask", 0)),
        "redirect_count": int(blocks.get("redirect", 0)), "avoided_bytes": avoided_bytes, "avoided_tokens": avoided_bytes // 4,
    }


def latency() -> List[Dict]:
    if not config.db_path().exists():
        return []
    out = []
    for component, action, label in (("post_tool", "compress", "PostToolUse fold"), ("session_start", "inject", "SessionStart"),
                                     ("pre_compact", "write", "PreCompact"), ("session_end", "write", "SessionEnd")):
        values = [row[0] for row in _db_rows("SELECT duration_ms FROM telemetry_events WHERE component=? AND action=? AND duration_ms>0", (component, action))]
        if values:
            p95 = _percentile(values, 0.95)
            entry = {"hook": label, "n": len(values), "median_ms": round(_percentile(values, 0.5), 1), "p95_ms": round(p95, 1)}
            if component == "session_end":
                entry["within_budget"] = p95 <= SESSION_END_BUDGET_MS
            out.append(entry)
    return out


_GATE = re.compile(r"`([^`]+)`")


def dead_weight(now: Optional[float] = None) -> List[str]:
    now = time.time() if now is None else now
    if not config.db_path().exists():
        return []
    items: List[str] = []
    cutoff = now - STALE_DAYS * DAY
    for rule_id, rule, status, created, updated in _db_rows("SELECT id, rule_text, status, created_at, updated_at FROM instincts WHERE status IN ('approved','candidate')"):
        if status == "candidate" and created < cutoff:
            items.append("instinct #%d is a candidate for over %d days and was never approved or rejected (decide, or archive it)" % (rule_id, STALE_DAYS))
            continue
        gate = _GATE.search(rule)
        if status == "approved" and gate:
            recent = _db_rows("SELECT COUNT(*) FROM command_runs WHERE command_norm=? AND created_at>=?", (gate.group(1), cutoff))[0][0]
            if recent == 0 and updated < cutoff:
                items.append("instinct #%d (approved): its gate command was not run via `kerno run` for %d days; it still costs context on every start" % (rule_id, STALE_DAYS))
    week = now - 7 * DAY
    first = _db_rows("SELECT MIN(created_at) FROM telemetry_events")[0][0]
    if first is not None and first <= week:         # only judge a component once Kerno has been watching it for 7+ days
        useful = _db_rows("SELECT COUNT(*) FROM telemetry_events WHERE component='post_tool' AND action='compress' AND bytes_out < bytes_in AND created_at>=?", (week,))[0][0]
        if not useful:
            items.append("DEAD_WEIGHT: PostToolUse fold saved nothing in the last 7 days (it still runs after every tool call)")
        starts = _db_rows("SELECT COUNT(*), COALESCE(SUM(injected_chars),0) FROM telemetry_events WHERE component='session_start' AND created_at>=?", (week,))[0]
        if starts[0] and not starts[1]:
            items.append("DEAD_WEIGHT: SessionStart ran %d times in 7 days and injected nothing" % starts[0])
    total = _db_rows("SELECT COUNT(*) FROM telemetry_events")[0][0]
    if total:
        seen = {row[0] for row in _db_rows("SELECT DISTINCT component FROM telemetry_events")}
        for component, label in (("post_tool", "PostToolUse fold (nothing was ever big enough to compress)"), ("session_start", "SessionStart"),
                                 ("session_end", "SessionEnd"), ("pre_compact", "PreCompact")):
            if component not in seen:
                items.append("%s produced 0 events although Kerno recorded %d others: not installed, or never triggered" % (label, total))
        starts = _db_rows("SELECT COUNT(*), COALESCE(SUM(injected_chars),0) FROM telemetry_events WHERE component='session_start'")[0]
        if starts[0] >= 3 and starts[1] == 0:
            items.append("SessionStart ran %d times and injected 0 characters: the memory component adds latency but no value yet" % starts[0])
    return items


def scan_settings(target: Optional[str]) -> List[Dict]:
    """Read-only look at project and user settings files (+ .local). ``installed`` lists Kerno events found in each."""
    results = []
    bases = [("project", Path(target).expanduser() if target else Path.cwd()), ("user", Path.home())]
    seen = set()
    for scope, base in bases:
        for local in (False, True):
            path = installer.settings_path(scope, str(base), local)
            key = str(path.resolve()) if path.exists() else str(path)
            if key in seen or not path.exists():
                continue
            seen.add(key)
            try:
                data, _nl = installer.load(path)
            except installer.InstallError as exc:
                results.append({"file": str(path), "scope": scope, "error": str(exc), "conflicts": [], "installed": []})
                continue
            results.append({"file": str(path), "scope": scope, "conflicts": installer.detect_conflicts(data), "installed": installer.kerno_events(data)})
    return results


def last_hook_seen_at() -> Optional[str]:
    try:
        stamp = (Path(config.home_str()) / "last_hook").stat().st_mtime
    except OSError:
        return None
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(stamp))


def collect(target: Optional[str] = None) -> Dict:
    report = {"health": health(), "roi": roi(), "latency": latency(), "dead_weight": dead_weight(), "settings": scan_settings(target)}
    from kerno import hookaudit
    report["hook_issues"] = hookaudit.inspect(target)[0]
    report["last_hook_seen_at"] = last_hook_seen_at()
    conflicts = [c for s in report["settings"] for c in s["conflicts"]]
    report["conflict_count"] = len(conflicts)
    report["warnings"] = ["KERNO_DISABLED: unknown component name %r (valid: %s)" % (n, ", ".join(config.COMPONENTS)) for n in config.unknown_disabled()]
    report["disabled"] = sorted(config.disabled())
    try:
        from kerno.llm import client
        report["llm"] = client.budget_report()
    except Exception as exc:
        report["llm"] = {"error": type(exc).__name__}
    try:
        from kerno.llm import policy
        report["external_llm"] = policy.label(target)
    except Exception as exc:
        report["external_llm"] = "unknown (%s)" % type(exc).__name__
    report["verdict"] = "RED" if report["health"]["status"] == "RED" else ("HOOK_DRIFT" if report["hook_issues"] else ("CONFLICT" if conflicts else "GREEN"))
    return report


def render(report: Dict) -> str:
    lines = ["kerno doctor", ""]
    h = report["health"]
    lines.append("HEALTH   %s  hook errors in the last 24 h: %d  (%s)" % (h["status"], h["errors_24h"], h["log"]))
    for line in h["last"]:
        lines.append("           " + line)
    lines.append("         last_hook_seen_at: %s" % (report.get("last_hook_seen_at") or "never (no hook has run since 1.0.1)"))
    r = report["roi"]
    lines += ["", "NET-ROI (tokens = bytes/4, an estimate)"]
    if not r["available"]:
        lines.append("  no data yet: Kerno has not recorded anything on this machine (KERNO_HOME=%s)" % config.home_str())
    else:
        lines.append("  compressed outputs: %d hook folds + %d `kerno run` records" % (r["folds"], r["kerno_runs_compressed"]))
        lines.append("  raw %d B -> seen by the model %d B: saved %d B (%.1f%%), ~%d tokens" % (r["raw_bytes"], r["seen_bytes"], r["saved_bytes"], r["saved_pct"], r["approx_tokens_saved"]))
        lines.append("  injected by SessionStart: %d chars over %d starts" % (r["injected_chars"], r["session_starts"]))
        lines.append("  gross saved ~%d tokens | refusal penalty -%d | injected context -%d" % (r["gross_saved_tokens"], r["denial_penalty_tokens"], r["injected_tokens"]))
        lines.append("  NET-ROI: %+d tokens%s" % (r["net_roi_tokens"], "   NET_NEGATIVE: Kerno currently costs more context than it saves" if r["negative"] else ""))
        lines.append("  secrets masked by folds: %d | shield blocks: %d (charged) | asks: %d" % (r["secrets_masked"], r["shield_blocks"], r["shield_asks"]))
        lines.append("  redirects: %d large Read(s) sent to `query --file` (not charged) | kept out of the context: ~%d B (~%d tokens, an estimate; not counted in NET-ROI)" % (
            r["redirect_count"], r["avoided_bytes"], r["avoided_tokens"]))
    lines += ["", "LATENCY (recorded by Kerno itself; PreToolUse: see benchmarks/)"]
    for item in report["latency"] or []:
        budget = "" if "within_budget" not in item else ("  budget 1.5 s: OK" if item["within_budget"] else "  budget 1.5 s: EXCEEDED")
        lines.append("  %-18s n=%-4d median %7.1f ms  p95 %7.1f ms%s" % (item["hook"], item["n"], item["median_ms"], item["p95_ms"], budget))
    if not report["latency"]:
        lines.append("  no timings recorded yet")
    lines += ["", "DEAD-WEIGHT"]
    lines += ["  - " + item for item in report["dead_weight"]] or ["  none found"]
    lines += ["", "SETTINGS / CONFLICTS"]
    if not report["settings"]:
        lines.append("  no settings files found under the target or in ~/.claude")
    for s in report["settings"]:
        if s.get("error"):
            lines.append("  %s: UNREADABLE (%s)" % (s["file"], s["error"]))
            continue
        lines.append("  %s: Kerno events: %s" % (s["file"], ", ".join(s["installed"]) or "none"))
        for c in s["conflicts"]:
            lines.append("    CONFLICT %s (%s) -> %s: %s" % (c["event"], c["matcher"], c["token"], c["command"]))
    llm = report.get("llm") or {}
    lines += ["", "LLM BUDGET (optional specialists; USD figures are estimates)"]
    if "error" in llm:
        lines.append("  unavailable (%s)" % llm["error"])
    elif llm:
        lines.append("  provider: %s (%s)" % (llm["provider"], "configured" if llm["configured"] else "not configured: core works offline"))
        lines.append("  today ~$%.4f of $%.2f (left $%.4f) | month ~$%.4f of $%.2f (left $%.4f)" % (
            llm["today_usd"], llm["daily_cap_usd"], llm["daily_left_usd"], llm["month_usd"], llm["monthly_cap_usd"], llm["monthly_left_usd"]))
        lines.append("  calls: %d | stopped by cap: %d | average cache hit: %.1f%%" % (llm["calls"], llm["capped"], llm["cache_hit_pct"]))
    lines.append("  this repository: EXTERNAL_LLM %s" % report.get("external_llm"))
    for issue in report.get("hook_issues") or []:
        lines.append("  %s %s: %s (%s)  -> kerno doctor --fix" % (issue["kind"], issue["event"], issue["detail"], issue["file"]))
    if report.get("disabled"):
        lines += ["", "DISABLED (KERNO_DISABLED): " + ", ".join(report["disabled"])]
    for warning in report.get("warnings") or []:
        lines.append("WARN  " + warning)
    lines += ["", "VERDICT: %s" % report["verdict"]]
    return "\n".join(lines)


def main(argv) -> int:
    import argparse
    parser = argparse.ArgumentParser(prog="kerno doctor")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--target", default=None, help="directory whose .claude/settings*.json is checked (default: cwd)")
    parser.add_argument("--fix", action="store_true", help="repair broken Kerno hook paths, archive stale candidates, prune old runs, checkpoint the database")
    parser.add_argument("--dry-run", action="store_true", help="with --fix: only say what would change (plain doctor is always read-only)")
    parser.add_argument("--selftest", action="store_true", help="exercise the core mechanisms on temporary data (no network)")
    ns = parser.parse_args(argv)
    platform_io.setup_utf8()
    if ns.selftest:
        from kerno import selftest
        return selftest.run()
    fixed = None
    try:
        if ns.fix:
            from kerno import doctor_fix
            fixed = doctor_fix.fix(ns.target, ns.dry_run)
        report = collect(ns.target)
    except Exception as exc:
        print("kerno doctor: could not read Kerno's data (%s: %s)" % (type(exc).__name__, exc), file=sys.stderr)
        return 1
    if fixed is not None:
        report["fix"] = fixed
        if not ns.json:
            print(doctor_fix.render(fixed) + "\n")
    print(json.dumps(report, indent=2) if ns.json else render(report))
    return 0 if report["verdict"] == "GREEN" else 1
