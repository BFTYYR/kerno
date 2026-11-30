"""``kerno critique [--base REF] [--spec SLUG] [--json]``: two-stage review of the diff against the saved spec, by a second model."""

from __future__ import annotations

import json
import os

from kerno import db, project
from kerno.llm import client, context, prompts
from kerno.memory import specs
from kerno.verify import pipeline

STAGES = (("stage1_spec_compliance", "Stage 1: spec compliance"), ("stage2_code_security_races", "Stage 2: code, security, races"))
SEVERITIES = ("critical", "high", "medium", "low")


def collect_diff(root: str, base: str):
    """(diff text, included files, withheld files). Blacklisted files are filtered out BEFORE git is asked for content."""
    untracked_out = project.git(["--no-optional-locks", "ls-files", "-z", "-o", "--exclude-standard"], root, timeout=30.0) or ""
    untracked = {n for n in untracked_out.split("\0") if n}
    try:
        changed = pipeline.changed_set(root, None if base == "HEAD" else base)
    except pipeline.VerifyError as exc:
        raise client.LLMError(str(exc)) from None
    since = project.git(["--no-optional-locks", "diff", "--name-only", "-z", "--no-renames", base, "--"], root, timeout=30.0)
    if since is None:
        raise client.LLMError("git could not diff against %r" % base)
    touched = {n for n in since.split("\0") if n}
    deleted = {n for n in touched if not os.path.lexists(os.path.join(root, n))}
    changed = sorted(set(changed) | touched)
    good = [n for n in changed if context.allowed(root, n) or (n in deleted and not context.blocked(n))]
    withheld = [n for n in changed if n not in good]
    parts = []
    tracked = [n for n in good if n not in untracked]
    for start in range(0, len(tracked), 60):
        out = project.git(["--no-optional-locks", "-c", "core.quotepath=false", "diff", "--no-color", "--no-ext-diff", "--no-textconv", "--no-renames",
                           "--unified=3", base, "--"] + [":(literal)" + n for n in tracked[start:start + 60]], root, timeout=60.0)
        if out is None:
            raise client.LLMError("git could not diff against %r" % base)
        parts.append(out)
    for name in [n for n in good if n in untracked]:
        text = context.read(root, name)
        if text is not None:
            parts.append("--- new file: %s\n%s" % (name, context.numbered(text, 20_000)))
    return "\n".join(p for p in parts if p.strip()), good, withheld


def _signatures(root: str, files) -> str:
    from kerno.symbols import indexer
    owner = project.resolve(root)
    indexer.scan(owner.repo_id, root)
    conn = db.connect()
    try:
        rows = []
        for name in files[:40]:
            rows += conn.execute("SELECT rel_path, line_start, signature FROM repo_symbols WHERE repo_id=? AND rel_path=? ORDER BY line_start LIMIT 40",
                                 (owner.repo_id, name)).fetchall()
    finally:
        conn.close()
    return "\n".join("%s:%d %s" % row for row in rows[:200])


IMPACT_CAP = 2000


def callers(root: str, files) -> str:
    """What else depends on the changed files: dependents, the lines that mention them and the tests. Redacted, secret files left out, <= 2,000 characters."""
    from kerno.shield import redactor
    from kerno.symbols import impact, indexer
    sources = [f for f in files if indexer.lang_of(f) and context.allowed(root, f)][:10]
    if not sources:
        return ""
    report = impact.analyze([os.path.join(root, f) for f in sources], cwd=root, max_references=40)
    keep = [d for d in report["blast_radius"] if not context.blocked(d["file"])]
    lines = ["depends on the change: " + (", ".join("%s (depth %d)" % (d["file"], d["depth"]) for d in keep[:15]) or "nothing found")]
    lines += [r for r in report["references"] if not context.blocked(r.split(":", 1)[0])]
    lines.append("tests that reach it: " + (", ".join(report["affected_tests"][:10]) or "none found"))
    text = redactor.redact("\n".join(lines))
    return text if len(text) <= IMPACT_CAP else text[:IMPACT_CAP - 15] + "\n[... cut ...]"


def run(base: str = "HEAD", slug: str = "", root=None) -> dict:
    settings = client.Settings().require()
    root = root or context.repo_root()
    owner = project.resolve(root)
    spec = specs.get(owner.repo_id, slug, branch=owner.branch) if slug else specs.active(owner.repo_id, branch=owner.branch)
    if slug and spec is None:
        raise client.LLMError("no spec named %r in this repository" % slug)
    diff, files, withheld = collect_diff(root, base)
    if not diff:
        raise client.LLMError("nothing to review: no readable change against %s" % base)
    impact_text = callers(root, files)
    body = "# Spec\n%s\n\n# Symbols in changed files\n%s\n\n# Callers and tests outside the diff (static import graph)\n%s\n\n# Diff\n%s" % (
        "[%s, %s] %s" % (spec["slug"], spec["gear"], spec["summary"]) if spec else "(no spec saved: answer stage 1 with verdict no_spec)",
        _signatures(root, files), impact_text or "(none)", diff)
    result = client.chat("critique", prompts.CRITIQUE, body, "# Review the diff above.", thinking=True, max_tokens=8000, settings=settings)
    result.update(files=files, withheld=withheld, report=normalize(result["json"], files))
    return result


def normalize(data: dict, files) -> dict:
    """Force the model's answer into the contract; a missing stage is an error, never a silent pass."""
    report = {}
    for key, _title in STAGES:
        stage = data.get(key)
        if not isinstance(stage, dict) or not isinstance(stage.get("findings", []), list):
            raise client.LLMError("the reply is missing %s; treat the change as NOT reviewed" % key)
        findings = []
        for item in stage.get("findings", [])[:8]:
            if not isinstance(item, dict):
                continue
            severity = str(item.get("severity", "")).lower()
            findings.append({"severity": severity if severity in SEVERITIES else "medium", "file": client.say(item.get("file", "")),
                             "line": item.get("line") if isinstance(item.get("line"), int) else 0, "evidence": client.say(item.get("evidence", "")),
                             "fix": client.say(item.get("fix", "")), "in_diff": str(item.get("file", "")).replace("\\", "/") in files})
        report[key] = {"verdict": client.say(stage.get("verdict", "?"))[:20], "findings": findings}
    return report


def render(result: dict) -> str:
    lines = ["kerno critique | %d file(s) reviewed%s" % (len(result["files"]), ", %d withheld (secret or non-text)" % len(result["withheld"]) if result["withheld"] else "")]
    for key, title in STAGES:
        stage = result["report"][key]
        lines.append("%s -> %s" % (title, stage["verdict"]))
        for f in stage["findings"]:
            lines.append("  %-8s %s:%d%s  %s" % (f["severity"], f["file"], f["line"], "" if f["in_diff"] else " [file not in diff]", f["evidence"]))
            lines.append("           fix: " + f["fix"])
        if not stage["findings"]:
            lines.append("  no findings")
    lines.append("Verify each finding against the code before acting on it.")
    return "\n".join(lines)


def main(argv) -> int:
    import argparse
    parser = argparse.ArgumentParser(prog="kerno critique")
    parser.add_argument("--base", default="HEAD")
    parser.add_argument("--spec", default="")
    parser.add_argument("--json", action="store_true")
    ns = parser.parse_args(argv)
    result = run(ns.base, ns.spec)
    if ns.json:
        print(json.dumps({**result["report"], "usage": {k: result[k] for k in ("usd", "ms", "cache_pct", "hit", "miss", "completion", "model")}}, indent=2, ensure_ascii=False))
    else:
        print(render(result))
        print(client.footer(result))
    return 0
