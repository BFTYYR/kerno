"""Deterministic output summarizers (no LLM, no network): unittest/pytest/ruff/git diff|log|status/gate + generic, plus multi-language kinds in
``summarizers_ext``. Ported from an earlier in-house compressor.

Guarantees (locked by tests):
* Secret redaction ALWAYS applies (``kerno.shield.redactor``), regardless of the saving ratio.
* Critical lines (Error/Exception/FAIL/Traceback/fatal:/...) are never lost: any line a summarizer dropped is re-added.
* Ratio gate: with no secrets and less than 25% saving, the original text is returned untouched.
"""
from __future__ import annotations

import re

from kerno.shield import redactor

# Case-insensitive on purpose: the ported pattern was case-sensitive and missed all-caps "ERROR: ..." and gcc-style "error:" lines (found by test).
CRIT = re.compile(r"(?i)\b(?:errors?|fatal|exceptions?|traceback|failed|failures?|panic(?:ked)?|segfault|cannot|unable to)\b|\bFAIL\b|error\[E\d+\]")
_ZERO = re.compile(r"(?i)\b0\s+(?:errors?|failed|failures?|warnings?)\b|\b(?:errors?|failures?|failed)\s*[:=]\s*0\b")   # "0 errors" is a good-news summary, not a finding
MAX_RESCUED = 80
OPEN, CLOSE = "<<<KERNO_OUTPUT>>>", "<<<END_KERNO_OUTPUT>>>"
MIN_SAVING = 0.25


class Result:
    """Sıkıştırma sonucu (dataclasses/typing içe aktarılmaz: kanca başlangıç süresi için)."""

    __slots__ = ("text", "compressed", "redacted", "orig_bytes", "out_bytes", "kind", "rescued")

    def __init__(self, text, compressed, redacted, orig_bytes, out_bytes, kind, rescued=0):
        self.text, self.compressed, self.redacted = text, compressed, redacted
        self.orig_bytes, self.out_bytes, self.kind, self.rescued = orig_bytes, out_bytes, kind, rescued

    @property
    def saved_ratio(self) -> float:
        return 0.0 if not self.orig_bytes else max(0.0, 1.0 - self.out_bytes / self.orig_bytes)


def bytes_of(text: str) -> int:
    return len(text.encode("utf-8", "replace"))


# --------------------------------------------------------------------------- tür tespiti
def is_compound(command: str) -> bool:
    """Several commands (or a pipe) in one line: their outputs are mixed, so no single tool's summarizer may be applied. A leading ``cd x &&`` is fine."""
    bare = re.sub(r"""(?s)"(?:\\.|[^"\\])*"|'[^']*'""", '""', command.strip())
    bare = re.sub(r"^cd\s+\S+\s*(?:&&|;)\s*", "", bare)
    return re.search(r"&&|\|\||;|\n|(?<![|>])\|(?!\|)", bare) is not None


def detect_kind(text: str, command: str = "") -> str:
    cmd = (command or "").strip().lower()
    if is_compound(cmd):
        return "generic"                       # a ruff, pytest or git summarizer would silently drop everything the OTHER commands printed
    from kerno.runner import summarizers_ext as compressors_ext   # multi-language kinds
    ext = compressors_ext.detect(text[:4000] + text[-800:] if len(text) > 4800 else text, command)
    if ext:
        return ext
    if re.search(r"(^|\s)(-m\s+)?pytest\b", cmd):
        return "pytest"
    if re.search(r"-m\s+unittest\b", cmd):
        return "unittest"
    if re.search(r"-m\s+tools\.gate\b", cmd):
        return "gate"
    if re.search(r"\bruff\b", cmd):
        return "ruff"
    for sub in ("diff", "log", "status"):
        if re.match(rf"git\s+{sub}\b", cmd):
            return f"git_{sub}"
    head = text[:4000]
    if re.search(r"^diff --git ", head, re.M):
        return "git_diff"
    if re.search(r"^commit [0-9a-f]{7,40}", head, re.M):
        return "git_log"
    if re.search(r"^=+ test session starts", head, re.M) or re.search(r"^=+ .*\b(passed|failed)\b.* in [\d.]+s", text[-600:], re.M):
        return "pytest"
    if re.search(r"^Ran \d+ tests? in ", text, re.M) or re.search(r"^(FAIL|ERROR): \w+ \(", text, re.M):
        return "unittest"
    if re.search(r"^\S+:\d+:\d+: [A-Z]+\d+ ", head, re.M) or re.search(r"^[A-Z]+\d+ .*\n\s*--> ", head, re.M) or "All checks passed!" in text[-300:]:
        return "ruff"
    if re.search(r"^On branch |^## \S+|Changes (not staged|to be committed)", head, re.M):
        return "git_status"
    return "generic"


# --------------------------------------------------------------------------- tür sıkıştırıcıları
def _cap_block(block: list[str], head: int = 30, tail: int = 10) -> list[str]:
    if len(block) <= head + tail:
        return block
    return block[:head] + [f"  [... {len(block) - head - tail} lines elided ...]"] + block[-tail:]


def _unittest(lines: list[str]) -> list[str]:
    out: list[str] = []
    ok = 0
    block: list[str] | None = None
    other = 0
    for ln in lines:
        if re.match(r"^={20,}$", ln):
            if block:
                out += _cap_block(block)
            block = [ln]
            continue
        if re.match(r"^Ran \d+ tests?", ln) or re.match(r"^(OK|FAILED)\b", ln):
            if block:
                out += _cap_block(block)
                block = None
            out.append(ln)
            continue
        if block is not None:
            block.append(ln)
        elif re.search(r"\.\.\. ok$", ln) or re.fullmatch(r"[.sxE F]*", ln.strip() or "."):
            ok += 1
        elif re.search(r"\.\.\. (FAIL|ERROR)\b", ln):
            out.append(ln)
        elif other < 20 and ln.strip() and not re.match(r"^-{20,}$", ln):
            other += 1
            out.append(ln)
    if block:
        out += _cap_block(block)
    if ok:
        out.insert(0, f"[{ok} passing test/progress lines skipped]")
    return out


def _pytest(lines: list[str]) -> list[str]:
    out: list[str] = []
    section = ""
    kept: dict[str, int] = {}
    for ln in lines:
        m = re.match(r"^=+ (.+?) =+$", ln)
        if m:
            section = m.group(1).lower()
            if "test session starts" in section:
                continue
            out.append(ln)
            continue
        if section.startswith(("failures", "errors", "short test summary", "warnings")) or re.search(r"\b(passed|failed|error)\b.* in [\d.]+s", ln):
            if kept.get(section, 0) < (60 if section.startswith(("failures", "errors")) else 40):
                kept[section] = kept.get(section, 0) + 1
                out.append(ln)
        elif ln.startswith(("FAILED", "ERROR")):
            out.append(ln)
    return out


def _ruff(lines: list[str]) -> list[str]:
    groups: dict[str, dict] = {}
    order: list[str] = []
    tail: list[str] = []
    pending: tuple[str, str] | None = None
    for ln in lines:
        m = re.match(r"^(\S+?):(\d+):\d+: ([A-Z]+\d+) (?:\[\*\] )?(.*)$", ln)
        if m:
            code, loc, msg = m.group(3), f"{m.group(1)}:{m.group(2)}", m.group(4)
        else:
            h = re.match(r"^([A-Z]+\d+) (?:\[\*\] )?(.*)$", ln)
            if h:
                pending = (h.group(1), h.group(2))
                continue
            a = re.match(r"^\s*--> (\S+?):(\d+):\d+", ln)
            if a and pending:
                code, msg = pending
                loc = f"{a.group(1)}:{a.group(2)}"
                pending = None
            else:
                if re.match(r"^(Found \d+ errors?|\[\*\] \d+|No fixes|All checks passed|\d+ files? )", ln):
                    tail.append(ln)
                continue
        g = groups.setdefault(code, {"n": 0, "locs": [], "msg": msg})
        if g["n"] == 0:
            order.append(code)
        g["n"] += 1
        if len(g["locs"]) < 3:
            g["locs"].append(loc)
    out = [f"{c} ×{groups[c]['n']} ({groups[c]['msg'][:70]}): {', '.join(groups[c]['locs'])}{', ...' if groups[c]['n'] > 3 else ''}" for c in order]
    return out + tail


def _git_diff(lines: list[str]) -> list[str]:
    out: list[str] = []
    cur_add = cur_del = shown = 0
    files = adds = dels = 0

    def flush() -> None:
        nonlocal cur_add, cur_del, shown
        extra = cur_add + cur_del - shown
        if extra > 0:
            out.append(f"  [... {extra} more changed lines]")
        cur_add = cur_del = shown = 0

    for ln in lines:
        if ln.startswith("diff --git "):
            flush()
            files += 1
            out.append(ln)
        elif ln.startswith(("new file", "deleted file", "rename ", "similarity", "Binary files", "old mode", "new mode")):
            out.append(ln)
        elif ln.startswith(("--- ", "+++ ", "index ")):
            continue
        elif ln.startswith("@@"):
            out.append(ln[:100])
        elif ln.startswith("+") or ln.startswith("-"):
            if ln.startswith("+"):
                cur_add += 1
                adds += 1
            else:
                cur_del += 1
                dels += 1
            if shown < 12:
                shown += 1
                out.append(ln[:160])
    flush()
    if not files:   # ``--stat``/``--name-only``/``--numstat``: yama yok; satırları düşürmek veri kaybı olur
        return _generic(lines)
    out.append(f"[{files} file(s), +{adds}/-{dels}]")
    return out


def _git_log(lines: list[str]) -> list[str]:
    out: list[str] = []
    sha = ""
    total = 0
    for i, ln in enumerate(lines):
        m = re.match(r"^commit ([0-9a-f]{7,40})", ln)
        if m:
            sha = m.group(1)[:7]
            total += 1
            continue
        if sha and ln.startswith("    ") and ln.strip():
            if total <= 40:
                out.append(f"{sha} {ln.strip()[:120]}")
            sha = ""
    if total > 40:
        out.append(f"[+{total - 40} more commit(s)]")
    return out or _generic(lines)   # ``--oneline`` vb.: sessiz kesme yok


def _git_status(lines: list[str]) -> list[str]:
    out: list[str] = []
    n = 0
    for ln in lines:
        if ln.startswith("\t") or re.match(r"^ ?[MADRCU?!]{1,2} \S", ln):
            n += 1
            if n <= 30:
                out.append(ln.rstrip())
        elif ln.strip() and not ln.lstrip().startswith("(use "):
            n = 0
            out.append(ln.rstrip())
    return out


_GATE_KEEP = re.compile(r"\b(FAIL|FAILED|ERROR|PASS|PASSED|OK|Ran \d+|exit|gate|BLOCKED|VIOLATION)\b|Traceback|Error|Exception|^=+ ", re.I)


def _gate(lines: list[str]) -> list[str]:
    """tools.gate çıktısı: durum/özet satırları + hata blokları + son satırlar; ilerleme gürültüsü atılır."""
    kept = [ln for ln in lines if _GATE_KEEP.search(ln) and ln.strip()]
    kept = kept[:80]
    tail = [ln for ln in lines[-10:] if ln.strip() and ln not in kept]
    return _generic(kept + tail)


_PASS_LINE = re.compile(r"^\S+::.+ PASSED(\s+\[\s*\d+%\])?\s*$")   # one passing test of a verbose run: a count says the same


def _generic(lines: list[str]) -> list[str]:
    quiet = [ln for ln in lines if not _PASS_LINE.match(ln)]
    passed = len(lines) - len(quiet)
    if passed >= 5:
        lines = [f"[{passed} passing test lines skipped]"] + quiet
    dedup: list[str] = []
    run = 1
    for ln in lines:
        if dedup and ln == dedup[-1] and ln.strip():
            run += 1
            continue
        if run > 1:
            dedup[-1] = f"{dedup[-1]}  (×{run})"
        run = 1
        dedup.append(ln)
    if run > 1:
        dedup[-1] = f"{dedup[-1]}  (×{run})"
    if len(dedup) <= 80:
        return dedup
    return dedup[:25] + [f"[... {len(dedup) - 70} lines elided ...]"] + dedup[-45:]


_KINDS = {"gate": _gate, "unittest": _unittest, "pytest": _pytest, "ruff": _ruff, "git_diff": _git_diff, "git_log": _git_log, "git_status": _git_status, "generic": _generic}


# --------------------------------------------------------------------------- ana giriş
def compress(text: str, command: str = "", raw_hint: str = "", frame: bool = True) -> Result:
    """(Maskele -> türe göre sıkıştır -> kritik satırları kurtar -> oran kapısı -> sınır çerçevesi)."""
    orig_bytes = bytes_of(text)
    clean = redactor.redact(text)
    n_red = int(clean != text)
    kind = detect_kind(clean, command)
    lines = clean.splitlines()
    try:
        handler = _KINDS.get(kind)
        if handler is None:
            from kerno.runner import summarizers_ext as compressors_ext
            handler = compressors_ext.HANDLERS[kind]
        body_lines = handler(lines)
    except (IndexError, KeyError, ValueError):   # beklenmeyen biçim: genel sıkıştırıcıya düş, çıktıyı asla kaybetme
        kind, body_lines = "generic", _generic(lines)
    seen = {ln.strip() for ln in body_lines}
    rescued: list[str] = []
    overflow = 0
    for ln in lines:
        stripped = ln.strip()
        if stripped in seen or not CRIT.search(ln) or _ZERO.search(ln):
            continue
        seen.add(stripped)
        if len(rescued) < MAX_RESCUED:
            rescued.append(ln)
        else:
            overflow += 1
    if rescued:
        body_lines = body_lines + ["[CRITICAL LINES KEPT]"] + rescued + ([f"[... {overflow} more critical lines not shown]"] if overflow else [])
    body = "\n".join(body_lines)
    if n_red == 0 and bytes_of(body) > orig_bytes * (1 - MIN_SAVING):
        return Result(text, False, 0, orig_bytes, orig_bytes, kind, 0)
    body = body.replace(CLOSE, CLOSE.replace(">>>", "_ESCAPED>>>")).replace(OPEN, OPEN.replace(">>>", "_ESCAPED>>>"))
    note = f"[kerno:{kind} · {orig_bytes}->{bytes_of(body)} bytes{(' · unfold: ' + raw_hint) if raw_hint else ''}]"
    final = f"{OPEN}\n{note}\n{body}\n{CLOSE}" if frame else f"{body}\n{note}"
    changed = final != text
    return Result(final if changed else text, changed, n_red, orig_bytes, bytes_of(final), kind, len(rescued))
