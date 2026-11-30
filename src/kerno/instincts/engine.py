"""Evidence-based instincts. No LLM, no guessing: a rule exists because something observable happened.

Sources of evidence (the only two):
* ``kerno_run``: in ONE project, the same normalized command exited non-zero and its next run exited 0 (fail -> fix -> pass). Hook-path runs carry no
  exit code and can never create evidence.
* ``manual``: the user adds a rule with ``kerno instinct add``.

Confidence (v0.2.0, deterministic, no LLM): an automatic candidate (``kerno_run`` fail -> pass, or a ``guard_block`` seen twice) starts at 0.45; an explicit
``--approve`` / ``approve`` sets 0.85. A confirmation is +0.15, a contradiction -0.25 (``kerno instinct contradict``), cap 0.95. The EFFECTIVE score subtracts 0.05
for every full 30 days without activity and is computed whenever it is read. Only approved rules with an effective score >= 0.60 reach a session (best 10, <= 1,200
characters); global promotion needs an effective score >= 0.80 AND evidence from >= 2 repositories (or ``--force``).

Guard rails (all tested): every stored text passes ``redactor.redact``; a rule is project-scoped by default and only becomes ``global`` through ``promote``
(evidence from >= 2 different projects, or an explicit ``--force``); only ``approved`` rules ever reach a session; exports carry no paths and no code.
"""

from __future__ import annotations

import time
from typing import List, Optional, Tuple

from kerno import db
from kerno.shield import redactor

STATUSES = ("candidate", "approved", "rejected", "archived")
CONF_CANDIDATE = 0.45
CONF_APPROVED = 0.85
CONF_CONFIRM = 0.15
CONF_CONTRADICT = 0.25
CONF_RECURRENCE = 0.20
RECURRENCE_COOLDOWN = 86400.0        # one penalty a day: a red-green loop must not erase a rule in five minutes
CONF_CAP = 0.95
CONF_INJECT_MIN = 0.60
CONF_GLOBAL_MIN = 0.80
DECAY_PER_30_DAYS = 0.05
DAY = 86400.0


def effective(confidence: float, last_active: float, now: Optional[float] = None) -> float:
    """Stored confidence minus 0.05 per FULL 30 days of inactivity, clamped to 0.0..0.95."""
    now = time.time() if now is None else now
    periods = int(max(0.0, now - float(last_active or 0)) // (30 * DAY))
    return round(min(CONF_CAP, max(0.0, float(confidence) - DECAY_PER_30_DAYS * periods)), 4)
MAX_RULE = 160
EXPORT_MAX_RULES = 10
EXPORT_MAX_CHARS = 1200
IGNORED_EXITS = frozenset({124, 126, 127, 130, 137, 143})            # timeout, not executable, not found, interrupted, killed: not "a fix made it pass"
TRIVIAL = frozenset({"ls", "dir", "echo", "cat", "type", "pwd", "cd", "true", "false", "clear", "cls", "git", "which", "where", "sleep", "exit",
                     "mkdir", "touch", "rm", "cp", "mv", "head", "tail", "wc", "grep", "kerno"})
_ERRORISH = ("error", "fail", "assert", "traceback", "exception", "fatal")


class InstinctError(ValueError):
    """User-facing problem (bad input, unknown id, promotion refused)."""


def norm_command(text: str) -> str:
    """Whitespace-collapsed command with the executable reduced to its lowercase base name (``C:/Py/python.exe -m x`` -> ``python -m x``)."""
    parts = text.split()
    if not parts:
        return ""
    first = parts[0].strip("\"'").replace("\\", "/").rsplit("/", 1)[-1].lower()
    if first.endswith(".exe"):
        first = first[:-4]
    return " ".join([first] + parts[1:])[:200]


def normalize_rule(text: str) -> str:
    return " ".join(redactor.redact(text).split())


def _clean_rule(rule: str) -> str:
    if "```" in rule or "\n" in rule.strip():
        raise InstinctError("a rule is one short sentence: no code blocks, no line breaks")
    cleaned = normalize_rule(rule)
    if not cleaned:
        raise InstinctError("empty rule")
    if len(cleaned) > MAX_RULE:
        raise InstinctError("rule is %d characters; the limit is %d" % (len(cleaned), MAX_RULE))
    return cleaned


def _row(conn, instinct_id: int):
    return conn.execute("SELECT id, scope, rule_text, status, confidence_count FROM instincts WHERE id=?", (instinct_id,)).fetchone()


def _visible(conn, instinct_id: int, project_id: Optional[str]):
    """The instinct row if this project may see it (its own, global, or one it attached evidence to); ``project_id=None`` = every project."""
    row = _row(conn, instinct_id)
    if row is None or project_id is None:
        return row
    if row[1] in (project_id, "global"):
        return row
    seen = conn.execute("SELECT 1 FROM instinct_evidence WHERE instinct_id=? AND project_id=? LIMIT 1", (instinct_id, project_id)).fetchone()
    return row if seen else None


def add(rule: str, evidence: str, project_id: str, *, source: str = "manual", approve: bool = False, fail_run_id: Optional[int] = None,
        pass_run_id: Optional[int] = None, path: Optional[str] = None, conn=None) -> Optional[dict]:
    """Create the rule (as a candidate) or attach one more evidence row to the existing identical rule. Returns a small dict, or None when an
    automatic proposal is skipped because the user already rejected that rule."""
    cleaned = _clean_rule(rule)
    summary = " ".join(redactor.redact(evidence).split())[:300]
    if not summary:
        raise InstinctError("evidence is required: say what happened that justifies the rule")
    own = conn is None
    conn = conn or db.connect(path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            now = time.time()
            row = conn.execute("SELECT id, status FROM instincts WHERE rule_text=?", (cleaned,)).fetchone()
            created = row is None
            if row is None:
                instinct_id = conn.execute("INSERT INTO instincts(scope, rule_text, status, confidence_count, created_at, updated_at, confidence, last_active_at) VALUES (?,?,?,?,?,?,?,?)",
                                           (project_id, cleaned, "candidate", 0, now, now, CONF_CANDIDATE, now)).lastrowid
                status = "candidate"
            else:
                instinct_id, status = row
                if status == "rejected":
                    if source in ("kerno_run", "guard_block", "import"):
                        conn.execute("ROLLBACK")
                        return None
                    raise InstinctError("rule #%d was rejected; approve it explicitly to bring it back" % instinct_id)
            added = conn.execute("INSERT OR IGNORE INTO instinct_evidence(instinct_id, project_id, source, fail_run_id, pass_run_id, summary, created_at) VALUES (?,?,?,?,?,?,?)",
                                 (instinct_id, project_id, source, fail_run_id, pass_run_id, summary, now)).rowcount
            count = conn.execute("SELECT COUNT(*) FROM instinct_evidence WHERE instinct_id=?", (instinct_id,)).fetchone()[0]
            if approve and source == "manual":
                status = "approved"
            conn.execute("UPDATE instincts SET confidence_count=?, status=?, updated_at=?, last_active_at=? WHERE id=?", (count, status, now, now, instinct_id))
            if status == "approved" and approve and source == "manual":
                conn.execute("UPDATE instincts SET confidence=MAX(confidence, ?) WHERE id=?", (CONF_APPROVED, instinct_id))
            elif added and not created:
                conn.execute("UPDATE instincts SET confidence=MIN(?, confidence + ?) WHERE id=?", (CONF_CAP, CONF_CONFIRM, instinct_id))     # fresh evidence confirms the rule
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        return {"id": instinct_id, "status": status, "created": created, "evidence": count}
    finally:
        if own:
            conn.close()


def list_rules(project_id: Optional[str], status: str = "active", path: Optional[str] = None) -> List[dict]:
    """Rules this project can see (``project_id=None`` lists every project). ``status``: a status, ``active`` (candidate+approved) or ``all``."""
    conn = db.connect(path)
    try:
        wanted = {"all": STATUSES, "active": ("candidate", "approved")}.get(status, (status,))
        marks = ",".join("?" for _ in wanted)
        sql = "SELECT id, scope, rule_text, status, confidence_count, confidence, last_active_at, contradiction_count FROM instincts WHERE status IN (%s)" % marks
        args = list(wanted)
        if project_id is not None:
            sql += " AND (scope IN (?, 'global') OR id IN (SELECT instinct_id FROM instinct_evidence WHERE project_id=?))"
            args += [project_id, project_id]
        rows = conn.execute(sql + " ORDER BY confidence_count DESC, updated_at DESC, id", args).fetchall()
    finally:
        conn.close()
    return [{"id": r[0], "scope": r[1], "rule": r[2], "status": r[3], "evidence": r[4], "confidence": effective(r[5], r[6]), "contradictions": r[7]} for r in rows]


def set_status(instinct_id: int, status: str, project_id: Optional[str], path: Optional[str] = None) -> dict:
    if status not in STATUSES:
        raise InstinctError("unknown status %r" % status)
    conn = db.connect(path)
    try:
        if _visible(conn, instinct_id, project_id) is None:
            raise InstinctError("instinct #%d not found in this project" % instinct_id)
        now = time.time()
        conn.execute("UPDATE instincts SET status=?, updated_at=?, last_active_at=? WHERE id=?", (status, now, now, instinct_id))
        if status == "approved":
            conn.execute("UPDATE instincts SET confidence=MAX(confidence, ?) WHERE id=?", (CONF_APPROVED, instinct_id))      # an explicit human approval
        return {"id": instinct_id, "status": status}
    finally:
        conn.close()


def adjust(instinct_id: int, project_id: Optional[str], delta: float, contradiction: bool = False, path: Optional[str] = None) -> dict:
    """``confirm`` (+0.15) or ``contradict`` (-0.25, counts a contradiction). Refreshes the activity clock."""
    conn = db.connect(path)
    try:
        if _visible(conn, instinct_id, project_id) is None:
            raise InstinctError("instinct #%d not found in this project" % instinct_id)
        now = time.time()
        conn.execute("UPDATE instincts SET confidence=MAX(0.0, MIN(?, confidence + ?)), contradiction_count=contradiction_count + ?, last_active_at=?, updated_at=? WHERE id=?",
                     (CONF_CAP, delta, 1 if contradiction else 0, now, now, instinct_id))
        row = conn.execute("SELECT confidence, last_active_at, contradiction_count, status FROM instincts WHERE id=?", (instinct_id,)).fetchone()
        return {"id": instinct_id, "confidence": effective(row[0], row[1], now), "contradictions": row[2], "status": row[3]}
    finally:
        conn.close()


def promote(instinct_id: int, project_id: Optional[str], force: bool = False, path: Optional[str] = None) -> dict:
    """Make a rule global. Needs evidence from >= 2 different projects (or ``force``); the user's promote is also the approval."""
    conn = db.connect(path)
    try:
        row = _visible(conn, instinct_id, project_id)
        if row is None:
            raise InstinctError("instinct #%d not found in this project" % instinct_id)
        if row[3] in ("rejected", "archived"):
            raise InstinctError("instinct #%d is %s; approve it first" % (instinct_id, row[3]))
        distinct = conn.execute("SELECT COUNT(DISTINCT project_id) FROM instinct_evidence WHERE instinct_id=?", (instinct_id,)).fetchone()[0]
        if distinct < 2 and not force:
            raise InstinctError("instinct #%d has evidence from %d project(s); promotion to global needs 2+ (or --force)" % (instinct_id, distinct))
        conf = conn.execute("SELECT confidence, last_active_at FROM instincts WHERE id=?", (instinct_id,)).fetchone()
        score = effective(conf[0], conf[1])
        if score < CONF_GLOBAL_MIN and not force:
            raise InstinctError("instinct #%d has an effective confidence of %.2f; promotion to global needs >= %.2f (or --force)" % (instinct_id, score, CONF_GLOBAL_MIN))
        conn.execute("UPDATE instincts SET scope='global', status='approved', updated_at=? WHERE id=?", (time.time(), instinct_id))
        return {"id": instinct_id, "scope": "global", "projects": distinct}
    finally:
        conn.close()


def approved_rules(project_id: str, path: Optional[str] = None) -> List[str]:
    """Approved rules for a session in THIS project (+ global ones), best-evidenced first. Candidates never appear here."""
    try:
        conn = db.connect(path)
        try:
            rows = conn.execute("SELECT rule_text, confidence, last_active_at, id FROM instincts WHERE status='approved' AND scope IN (?, 'global')", (project_id,)).fetchall()
        finally:
            conn.close()
        scored = sorted(((effective(r[1], r[2]), r[3], r[0]) for r in rows), key=lambda x: (-x[0], x[1]))
        return [rule for score, _id, rule in scored if score >= CONF_INJECT_MIN][:EXPORT_MAX_RULES]
    except Exception:
        return []            # memory is best effort: a store problem must not block SessionStart


def render_session(rules: List[str], limit: int = EXPORT_MAX_CHARS) -> str:
    """The SessionStart block: header plus whole rules while they fit under ``limit`` characters."""
    if not rules:
        return ""
    lines = ["[kerno instincts] approved rules for this project:"]
    for rule in rules[:EXPORT_MAX_RULES]:
        candidate = lines + ["- " + rule]
        if len("\n".join(candidate)) > limit:
            break
        lines = candidate
    return "\n".join(lines) if len(lines) > 1 else ""


_PATHISH = None


def clean_for_export(rule: str) -> Optional[str]:
    """Rule text safe to share: secrets masked, local paths replaced by ``<path>``; None (rejected) when it contains code."""
    global _PATHISH
    if "```" in rule or "\n" in rule.strip():
        return None
    if _PATHISH is None:
        import re
        _PATHISH = re.compile(r"""(?:[A-Za-z]:[\\/][^\s`'",;)]*)|(?:(?:~|/home|/root|/Users|/var|/tmp|/etc|/opt|/mnt)(?:/[^\s`'",;)]*)?)""")
    return " ".join(_PATHISH.sub("<path>", redactor.redact(rule)).split())[:MAX_RULE]


def export_rules(project_id: str, which: str = "project", path: Optional[str] = None) -> Tuple[str, int]:
    """(text, skipped): up to 10 approved rules, <= 1,200 characters in total, cleaned. ``which``: ``project`` (this project only) or ``global``."""
    scope_sql = "scope = ?" if which == "project" else "scope = 'global'"
    conn = db.connect(path)
    try:
        args = (project_id,) if which == "project" else ()
        raw = conn.execute("SELECT rule_text, confidence, last_active_at, id FROM instincts WHERE status='approved' AND %s" % scope_sql, args).fetchall()
    finally:
        conn.close()
    rows = [(r[0],) for r in sorted(raw, key=lambda r: (-effective(r[1], r[2]), r[3])) if effective(r[1], r[2]) >= CONF_INJECT_MIN]
    lines, skipped, total = [], 0, 0
    for (rule,) in rows:
        text = clean_for_export(rule)
        if text is None or len(lines) >= EXPORT_MAX_RULES or total + len(text) + 3 > EXPORT_MAX_CHARS:
            skipped += 1
            continue
        lines.append("- " + text)
        total += len(text) + 3
    return "\n".join(lines), skipped


def _first_error_line(conn, run_id: int) -> str:
    for (content,) in conn.execute("SELECT content FROM output_chunks WHERE run_id=? ORDER BY chunk_index LIMIT 4", (run_id,)):
        for line in content.split("\n"):
            if any(word in line.lower() for word in _ERRORISH):
                return " ".join(line.split())[:100]
    return ""


def after_run(owner: str, run_id: int, command_norm: str, exit_code: Optional[int], path: Optional[str] = None, scope: str = "") -> Optional[dict]:
    """Called by ``kerno run`` after every stored run. Records a ``candidate`` ONLY for fail -> pass of the same normalized command in the same project."""
    if exit_code != 0 or not command_norm:
        return None
    if command_norm.split()[0] in TRIVIAL:
        return None
    try:
        conn = db.connect(path)
        try:
            prev = conn.execute("SELECT id, exit_code FROM command_runs WHERE project_id=? AND command_norm=? AND source='run' AND id < ? ORDER BY id DESC LIMIT 1",
                                (owner, command_norm, run_id)).fetchone()
            if prev is None or prev[1] is None or prev[1] == 0 or prev[1] in IGNORED_EXITS:
                return None
            from kerno import pressure
            pressure.mark_boundary(scope)                # fail -> pass: a natural place for the context-pressure nudge
            first_error = _first_error_line(conn, prev[0])
            shown = command_norm[:90] + ("..." if len(command_norm) > 90 else "")
            rule = "`%s` is a gate in this project: it failed before and passed after a fix. Run it before calling work done." % shown
            if len(rule) > MAX_RULE:
                rule = rule[:MAX_RULE - 3] + "..."
            summary = "fail #%d exit=%s -> pass #%d%s" % (prev[0], prev[1], run_id, ("; first error: " + first_error) if first_error else "")
            made = add(rule, summary, owner, source="kerno_run", fail_run_id=prev[0], pass_run_id=run_id, conn=conn)
            if made:
                conn.execute("UPDATE instincts SET pattern_key=? WHERE id=? AND pattern_key=''", (command_norm, made["id"]))
            return made
        finally:
            conn.close()
    except Exception:
        return None            # evidence is best effort and must never break a command run


def recurrence(repo_id: str, pattern_key: str, path: Optional[str] = None, now: Optional[float] = None) -> int:
    """The thing an APPROVED rule was about failed again: -0.20 (at most once a day), and below the injection floor the rule is archived."""
    if not pattern_key:
        return 0
    now = time.time() if now is None else now
    conn = db.connect(path)
    try:
        rows = conn.execute("SELECT id, confidence, last_active_at FROM instincts WHERE pattern_key=? AND status='approved' AND scope IN (?, 'global') "
                            "AND last_recurrence_at <= ?", (pattern_key, repo_id, now - RECURRENCE_COOLDOWN)).fetchall()
        for instinct_id, confidence, active in rows:
            lowered = max(0.0, effective(confidence, active, now) - CONF_RECURRENCE)
            conn.execute("UPDATE instincts SET recurrence_count=recurrence_count+1, confidence=?, last_recurrence_at=?, last_active_at=?, updated_at=?, status=? WHERE id=?",
                         (lowered, now, now, now, "archived" if lowered < CONF_INJECT_MIN - 1e-9 else "approved", instinct_id))
        return len(rows)
    finally:
        conn.close()


def observe_gate(repo_id: str, gate_key: str, failing: bool, label: str, detail: str = "", path: Optional[str] = None) -> Optional[dict]:
    """Remember the last state of a deterministic gate; FAIL followed by PASS is evidence for a candidate rule, FAIL on a ruled gate is a recurrence."""
    conn = db.connect(path)
    try:
        row = conn.execute("SELECT failing, detail FROM gate_state WHERE repo_id=? AND gate_key=?", (repo_id, gate_key)).fetchone()
        conn.execute("INSERT OR REPLACE INTO gate_state(repo_id, gate_key, failing, detail, updated_at) VALUES (?,?,?,?,?)",
                     (repo_id, gate_key, 1 if failing else 0, normalize_rule(detail)[:200] if failing else "", time.time()))
    finally:
        conn.close()
    if failing:
        if not (row and row[0]):
            recurrence(repo_id, gate_key, path)
        return None
    if not (row and row[0]):
        return None
    rule = ("%s is a gate in this project: it failed before and passed after a fix. Run it before calling work done." % label)[:MAX_RULE]
    try:
        made = add(rule, "gate %s: FAIL -> PASS; was: %s" % (gate_key, row[1] or "?"), repo_id, source="kerno_run", path=path)
    except InstinctError:
        return None
    if made:
        conn = db.connect(path)
        try:
            conn.execute("UPDATE instincts SET pattern_key=? WHERE id=?", (gate_key, made["id"]))
        finally:
            conn.close()
    return made


def count_injection(rules: List[str], repo_id: str, path: Optional[str] = None) -> int:
    conn = db.connect(path)
    try:
        return sum(conn.execute("UPDATE instincts SET inject_count=inject_count+1 WHERE rule_text=? AND status='approved' AND scope IN (?, 'global')",
                                (rule, repo_id)).rowcount for rule in rules)
    finally:
        conn.close()


def record_guard_block(repo_id: str, reason: str, path: Optional[str] = None) -> Optional[dict]:
    """The shield denied the same kind of action again: the second time it becomes a candidate rule (confidence 0.45). Best effort, never raises."""
    try:
        import re
        text = " ".join((clean_for_export(reason) or "").split())
        key = re.sub(r"\d+", "N", text)[:90]
        if not key:
            return None
        now = time.time()
        conn = db.connect(path)
        try:
            conn.execute("INSERT INTO guard_blocks(repo_id, block_key, count, last_at, reason) VALUES (?,?,1,?,?) "
                         "ON CONFLICT(repo_id, block_key) DO UPDATE SET count=count+1, last_at=excluded.last_at", (repo_id, key, now, text[:200]))
            count = conn.execute("SELECT count FROM guard_blocks WHERE repo_id=? AND block_key=?", (repo_id, key)).fetchone()[0]
            if count < 2:
                return None
            body = key.replace("Kerno shield: ", "")
            rule = "The shield blocked this twice here (%s). Do not retry it; use the safe alternative." % body
            return add(rule[:MAX_RULE], "guard_block x%d: %s" % (count, text[:120]), repo_id, source="guard_block", conn=conn)
        finally:
            conn.close()
    except Exception:
        return None            # evidence is best effort and must never turn a block into an error


def import_file(file_path: str, repo_id: str) -> dict:
    """``kerno instinct import <json>``: a list of strings or of {"rule": ..., "evidence": ...}, or {"rules": [...]}. Everything is redacted; entries with
    a file path or code are rejected; accepted ones become CANDIDATES (an import never approves anything)."""
    import json
    try:
        with open(file_path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise InstinctError("cannot read %s as JSON (%s)" % (file_path, type(exc).__name__))
    items = data.get("rules") if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise InstinctError("expected a JSON list of rules (or an object with a 'rules' list)")
    accepted, rejected = 0, []
    for item in items[:200]:
        rule = item if isinstance(item, str) else (item.get("rule") if isinstance(item, dict) else None)
        evidence = (item.get("evidence") if isinstance(item, dict) else None) or "imported from a shared file"
        if not isinstance(rule, str) or not rule.strip():
            rejected.append("not a rule")
            continue
        cleaned = clean_for_export(rule)
        if cleaned is None or "<path>" in cleaned or "`" in rule and ("/" in rule or "\\" in rule):
            rejected.append(rule[:40] + ": contains a path or code")
            continue
        try:
            add(cleaned, str(evidence), repo_id, source="import")
            accepted += 1
        except InstinctError as exc:
            rejected.append("%s: %s" % (rule[:40], exc))
    return {"accepted": accepted, "rejected": rejected}
