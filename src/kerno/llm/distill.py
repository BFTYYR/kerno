"""``kerno distill [--apply-candidates]``: draft short project rules from evidence Kerno already holds. Drafts are never approved or injected here."""

from __future__ import annotations

from kerno import db, project
from kerno.instincts import engine
from kerno.llm import client, prompts


def evidence(repo_id: str) -> str:
    conn = db.connect()
    try:
        proofs = conn.execute("SELECT i.rule_text, e.summary FROM instinct_evidence e JOIN instincts i ON i.id=e.instinct_id "
                              "WHERE e.project_id=? AND e.source='kerno_run' ORDER BY e.id DESC LIMIT 20", (repo_id,)).fetchall()
        events = conn.execute("SELECT summary FROM session_events WHERE repo_id=? ORDER BY id DESC LIMIT 20", (repo_id,)).fetchall()
    finally:
        conn.close()
    lines = []
    if proofs:
        lines.append("# Commands that failed and then passed")
        lines += ["- %s | %s" % (summary, rule) for rule, summary in proofs]
    if events:
        lines.append("# Session summaries")
        lines += ["- " + row[0][:400] for row in events]
    return "\n".join(lines)


def run(apply: bool = False) -> dict:
    settings = client.Settings().require()
    repo_id = project.resolve().repo_id
    body = evidence(repo_id)
    if not body:
        return {"rules": [], "added": [], "empty": True}
    result = client.chat("distill", prompts.DISTILL, body, "Draft the rules.", max_tokens=1200, settings=settings)
    raw = result["json"].get("rules")
    if not isinstance(raw, list):
        raise client.LLMError("the reply has no rules list")
    rules, added = [], []
    for item in raw[:3]:
        if not isinstance(item, dict) or not isinstance(item.get("rule"), str):
            continue
        rule = engine.clean_for_export(item["rule"].strip())
        if not rule or "<path>" in rule or "://" in rule or len(item["rule"]) > engine.MAX_RULE:
            continue                  # a path, a URL, code or an overlong text is not a rule
        why = client.say(item.get("evidence", "")) or "distilled from stored evidence"
        rules.append({"rule": rule, "evidence": why})
        if apply:
            try:
                made = engine.add(rule, "distill: " + why, repo_id, source="import")      # always a candidate (0.45); a human must approve
            except engine.InstinctError:
                continue
            if made:
                added.append(made["id"])
    result.update(rules=rules, added=added, empty=False)
    return result


def main(argv) -> int:
    import argparse
    parser = argparse.ArgumentParser(prog="kerno distill")
    parser.add_argument("--apply-candidates", action="store_true", help="store the drafts as candidates (never approved automatically)")
    ns = parser.parse_args(argv)
    result = run(ns.apply_candidates)
    if result["empty"]:
        print("kerno distill: no evidence in this repository yet (no fail -> pass pair, no session summary); nothing was sent.")
        return 0
    print("kerno distill | %d draft rule(s)" % len(result["rules"]))
    for item in result["rules"]:
        print("- %s\n    because: %s" % (item["rule"], item["evidence"]))
    if result["added"]:
        print("stored as candidates: %s  (nothing is active until you approve: kerno instinct approve <id>)" % ", ".join("#%d" % i for i in result["added"]))
    elif result["rules"]:
        print("not stored (use --apply-candidates)")
    print(client.footer(result))
    return 0
