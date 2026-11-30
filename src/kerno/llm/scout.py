"""``kerno scout "<task>" [--scope DIR] [--max-files 30]``: read widely with a large-context model, hand back a small ``file:line`` dossier.

The only specialist that may ask twice: if the first answer is not usable JSON with the expected keys it asks ONCE more (the cost fuse is checked again).
"""

from __future__ import annotations

import re

from kerno.llm import client, context, prompts

DOSSIER_CAP = 3000
PER_FILE = 24_000
RETRY_NOTE = "Return ONLY a raw JSON object matching the schema, no prose or fences."
_WORD = re.compile(r"\w{3,}", re.UNICODE)


def pick(root: str, task: str, scope: str, max_files: int):
    """(rel, text) of the files most related to the task: term hits in the path weigh most, then in the content; entry points get a small bonus."""
    terms = {w.lower() for w in _WORD.findall(task)}
    ranked = []
    for rel in context.list_files(root, scope)[:3000]:
        text = context.read(root, rel)
        if text is None:
            continue
        low_path, low = rel.lower(), text.lower()
        score = sum(8 for t in terms if t in low_path) + sum(min(low.count(t), 5) for t in terms)
        score += 2 if low_path.rsplit("/", 1)[-1].split(".")[0] in ("main", "app", "__main__", "index", "cli", "server") else 0
        score += 1 if low_path.endswith((".py", ".js", ".ts", ".go", ".rs")) else 0
        ranked.append((-score, rel, text))
    ranked.sort(key=lambda item: item[:2])
    return [(rel, text) for _score, rel, text in ranked[:max_files]]


def schema_problem(data: dict) -> str:
    """Empty when the answer has the expected keys and types."""
    wrong = [key for key, kind in (("summary", str), ("hits", list), ("risks", list), ("start_here", str)) if not isinstance(data.get(key), kind)]
    return "missing or mistyped key(s): " + ", ".join(wrong) if wrong else ""


def ask(body: str, task: str, settings) -> dict:
    """At most two requests. Both failing raises one error that names both reasons; nothing is ever guessed from a bad reply."""
    failures, spent = [], 0.0
    for attempt in (1, 2):
        note = "" if attempt == 1 else "\n\n" + RETRY_NOTE
        try:
            result = client.chat("scout", prompts.SCOUT, body, "# Task\n" + task + note, max_tokens=2500, settings=settings)
        except client.BadReply as exc:
            failures.append((exc.reason, exc.status, exc.finish, exc.raw))
            spent += exc.usd
        except client.LLMError as exc:
            if not failures:
                raise
            raise type(exc)("%s (the retry after a bad first reply could not run)%s" % (exc, client.keep_bad_replies("scout", failures))) from None
        else:
            spent += result["usd"]
            problem = schema_problem(result["json"])
            if not problem:
                result.update(usd=spent, attempts=attempt)
                return result
            failures.append((problem, result["http_status"], result["finish"], result["raw"]))
        client.keep_bad_replies("scout", failures)
    raise client.LLMError("scout failed after 2 attempts (attempt 1: %s; attempt 2: %s); no dossier.%s" % (
        failures[0][0], failures[1][0], client.keep_bad_replies("scout", failures)))


def run(task: str, scope: str = "", max_files: int = 30, root=None) -> dict:
    settings = client.Settings().require()
    root = root or context.repo_root()
    files = pick(root, task, scope, max_files)
    if not files:
        raise client.LLMError("no readable text files found%s" % (" under " + scope if scope else ""))
    from kerno.symbols import views
    parts = ["# Symbol map", views.build_map(root, scope), "# Files"]
    per_file = max(2000, min(PER_FILE, (settings.max_input - 12_000) // len(files)))
    sent = {}
    for rel, text in files:
        parts.append("## %s\n%s" % (rel, context.numbered(text, per_file)))
        sent[rel] = len(text.splitlines())
    result = ask("\n".join(parts), task, settings)
    result["dossier"] = render(result["json"], sent, task)
    return result


def render(data: dict, sent: dict, task: str, cap: int = DOSSIER_CAP) -> str:
    lines = ["kerno scout | %s" % client.say(task)[:120], client.say(data.get("summary", ""))]
    for hit in (data.get("hits") if isinstance(data.get("hits"), list) else [])[:12]:
        if not isinstance(hit, dict):
            continue
        rel, line = str(hit.get("file", "")).replace("\\", "/"), hit.get("line")
        checked = rel in sent and isinstance(line, int) and 0 < line <= sent[rel]
        lines.append("- %s:%s %s%s" % (client.say(rel), line if isinstance(line, int) else "?", client.say(hit.get("why", "")),
                                       "" if checked else "  [UNVERIFIED location]"))
    risks = data.get("risks") if isinstance(data.get("risks"), list) else []
    lines += ["risk: " + client.say(r) for r in risks[:5]]
    if data.get("start_here"):
        lines.append("start here: " + client.say(data["start_here"]))
    lines.append("(%d file(s) read)" % len(sent))
    text = "\n".join(line for line in lines if line)
    return text if len(text) <= cap else text[:cap - 20].rstrip() + "\n[... capped ...]"


def main(argv) -> int:
    import argparse
    parser = argparse.ArgumentParser(prog="kerno scout")
    parser.add_argument("task", nargs="+")
    parser.add_argument("--scope", default="")
    parser.add_argument("--max-files", type=int, default=30)
    ns = parser.parse_args(argv)
    result = run(" ".join(ns.task), ns.scope, min(max(ns.max_files, 1), 200))
    print(result["dossier"])
    print(client.footer(result) + (" (needed a second attempt)" if result["attempts"] > 1 else ""))
    return 0
