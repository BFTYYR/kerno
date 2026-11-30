"""Multi-language summarizers (jest/vitest, tsc, eslint, cargo test/clippy, go test, package-install logs). Pure stdlib.

Each function is ``list[str] -> list[str]`` (same contract as ``summarizers._KINDS``). Critical-line rescue, redaction and the ratio gate run in
``summarizers.compress``; these functions only drop noise and KEEP error lines. Ported from an earlier in-house compressor.
"""
from __future__ import annotations

import re

_BLOCK_HEAD, _BLOCK_TAIL = 40, 10


def _cap(block: list[str], head: int = _BLOCK_HEAD, tail: int = _BLOCK_TAIL) -> list[str]:
    if len(block) <= head + tail:
        return block
    return block[:head] + [f"  [... {len(block) - head - tail} lines elided ...]"] + block[-tail:]


# --------------------------------------------------------------------------- jest / vitest
_JEST_PASS = re.compile(r"^\s*(PASS\b|✓|✔|√|\s*[.]+\s*$)")
_JEST_SUMMARY = re.compile(r"^\s*(Test Suites|Tests|Test Files|Snapshots|Time|Duration|Start at)\s*:?\s", re.I)


def jest(lines: list[str]) -> list[str]:
    out: list[str] = []
    passed = 0
    block: list[str] | None = None
    for ln in lines:
        if _JEST_PASS.match(ln):
            passed += 1
            continue
        starts_block = ln.lstrip().startswith(("●", "FAIL", "❯", "×", "⎯⎯")) or re.match(r"^\s*(FAIL|✗|✕)\b", ln)
        if starts_block:
            if block:
                out += _cap(block)
            block = [ln]
        elif _JEST_SUMMARY.match(ln) or re.match(r"^\s*(Ran all test suites|npm (ERR|error))", ln):
            if block:
                out += _cap(block)
                block = None
            out.append(ln)
        elif block is not None:
            block.append(ln)
        elif ln.strip() and not ln.lstrip().startswith(("> ", "RUN ", "stdout |", "stderr |")) and len(out) < 25:
            out.append(ln)
    if block:
        out += _cap(block)
    if passed:
        out.insert(0, f"[{passed} passing test/suite lines skipped]")
    return out


# --------------------------------------------------------------------------- tsc
_TSC = re.compile(r"^(?P<file>[^\s(][^(]*?)(?:\((?P<l1>\d+),\d+\)|:(?P<l2>\d+):\d+)(?: -|:)\s*error\s+(?P<code>TS\d+):\s*(?P<msg>.*)$")


def tsc(lines: list[str]) -> list[str]:
    groups: dict[str, dict] = {}
    order: list[str] = []
    tail: list[str] = []
    other: list[str] = []
    for ln in lines:
        m = _TSC.match(ln)
        if m:
            code = m.group("code")
            g = groups.setdefault(code, {"n": 0, "full": [], "msg": m.group("msg")})
            if g["n"] == 0:
                order.append(code)
            g["n"] += 1
            if len(g["full"]) < 3:
                g["full"].append(ln.strip()[:220])
        elif re.match(r"^(Found \d+ errors?|Errors\s+Files|\s*\d+\s+\S+:\d+)", ln):
            tail.append(ln)
        elif ln.strip() and not ln.startswith((" ", "\t")) and len(other) < 10:
            other.append(ln)
    out: list[str] = []
    for code in order:
        g = groups[code]
        out += g["full"]
        if g["n"] > len(g["full"]):
            out.append(f"  [... {code} ×{g['n']} total: '{g['msg'][:70]}' (+{g['n'] - len(g['full'])} same code)]")
    return out + other + tail


# --------------------------------------------------------------------------- eslint
_ESLINT = re.compile(r"^\s+(\d+):\d+\s+(error|warning)\s+(.*?)\s{2,}(\S+)\s*$")


def eslint(lines: list[str]) -> list[str]:
    groups: dict[str, dict] = {}
    order: list[str] = []
    tail: list[str] = []
    cur = ""
    for ln in lines:
        m = _ESLINT.match(ln)
        if m:
            rule = f"{m.group(2)} {m.group(4)}"
            g = groups.setdefault(rule, {"n": 0, "locs": [], "msg": m.group(3)})
            if g["n"] == 0:
                order.append(rule)
            g["n"] += 1
            if len(g["locs"]) < 3:
                g["locs"].append(f"{cur}:{m.group(1)}")
        elif re.match(r"^\s*(✖|\d+ problems?|\d+ errors?)", ln):
            tail.append(ln.strip())
        elif ln.strip() and not ln.startswith(" "):
            cur = ln.strip()
    out = [f"{r} ×{groups[r]['n']} ({groups[r]['msg'][:70]}): {', '.join(groups[r]['locs'])}{', ...' if groups[r]['n'] > 3 else ''}" for r in order]
    return out + tail


# --------------------------------------------------------------------------- cargo
_CARGO_NOISE = re.compile(r"^\s*(Compiling|Downloading|Downloaded|Updating|Fresh|Blocking|Locking|Adding|Checking|Documenting)\s")


def cargo_test(lines: list[str]) -> list[str]:
    out: list[str] = []
    ok = noise = 0
    block: list[str] | None = None
    for ln in lines:
        if _CARGO_NOISE.match(ln):
            noise += 1
        elif re.match(r"^test \S.* \.\.\. (ok|ignored)\b", ln):
            ok += 1
        elif re.match(r"^(failures:|---- .* stdout ----|error(\[E\d+\])?:|warning: unused|thread '.*' panicked)", ln) or re.match(r"^test .* \.\.\. FAILED", ln):
            if block:
                out += _cap(block)
            block = [ln]
        elif re.match(r"^(test result:|running \d+ tests?|Finished|Running|Doc-tests)", ln):
            if block:
                out += _cap(block)
                block = None
            out.append(ln)
        elif block is not None:
            block.append(ln)
        elif ln.strip() and len(out) < 20:
            out.append(ln)
    if block:
        out += _cap(block)
    pre = ([f"[{ok} passing tests skipped]"] if ok else []) + ([f"[{noise} build/download lines skipped]"] if noise else [])
    return pre + out


_CLIPPY_HEAD = re.compile(r"^(warning|error)(\[[\w:]+\])?: (.*)$")


def clippy(lines: list[str]) -> list[str]:
    groups: dict[str, dict] = {}
    order: list[str] = []
    tail: list[str] = []
    errors: list[list[str]] = []
    pending: tuple[str, str] | None = None
    noise = 0
    cur_err: list[str] | None = None
    for ln in lines:
        m = _CLIPPY_HEAD.match(ln)
        if m and not ln.startswith(("warning: `", "error: could not compile")):
            kind, lint, msg = m.group(1), m.group(2) or "", m.group(3)
            pending = (f"{kind}{lint}", msg)
            cur_err = [ln] if kind == "error" else None
            if cur_err is not None:
                errors.append(cur_err)
            continue
        a = re.match(r"^\s*--> (\S+:\d+):\d+", ln)
        if a and pending:
            key = f"{pending[0]}: {pending[1][:70]}"
            g = groups.setdefault(key, {"n": 0, "locs": []})
            if g["n"] == 0:
                order.append(key)
            g["n"] += 1
            if len(g["locs"]) < 3:
                g["locs"].append(a.group(1))
            if cur_err is not None:
                cur_err.append(ln)
            pending = None
        elif cur_err is not None and len(cur_err) < 25:
            cur_err.append(ln)
        elif _CARGO_NOISE.match(ln):
            noise += 1
        elif re.match(r"^(warning: `|error: could not compile|Finished|\s*Finished)", ln):
            tail.append(ln)
    out = [f"{k} ×{groups[k]['n']}: {', '.join(groups[k]['locs'])}{', ...' if groups[k]['n'] > 3 else ''}" for k in order if not k.startswith("error")]
    for block in errors:
        out += block[:25]
    return out + tail


# --------------------------------------------------------------------------- go test
def go_test(lines: list[str]) -> list[str]:
    out: list[str] = []
    ok = run = 0
    block: list[str] | None = None
    for ln in lines:
        if re.match(r"^(=== (RUN|PAUSE|CONT|NAME)|--- PASS|PASS$|\s+--- PASS)", ln):
            run += 1
        elif re.match(r"^(ok|\?)\s+\S+", ln):
            ok += 1
        elif re.match(r"^(--- FAIL|panic:|FAIL\b|\s+--- FAIL|fatal error:)", ln):
            if block:
                out += _cap(block)
            block = [ln]
        elif block is not None and (ln.startswith((" ", "\t")) or not ln.strip() or ln.startswith("goroutine")):
            block.append(ln)
        else:
            if block:
                out += _cap(block)
                block = None
            if ln.strip() and len(out) < 20:
                out.append(ln)
    if block:
        out += _cap(block)
    pre = ([f"[{ok} passing packages, {run} RUN/PASS lines skipped]"] if ok or run else [])
    return pre + out


# --------------------------------------------------------------------------- paket kurulumu (pip / uv / npm)
_INSTALL_NOISE = re.compile(
    r"^\s*(Collecting|Downloading|Using cached|Requirement already satisfied|Obtaining|Preparing metadata|Installing build dependencies|"
    r"Getting requirements|Building wheel|Created wheel|Stored in directory|Installing collected|Resolved \d+|Prepared \d+|Audited|\+ \S+==|"
    r"npm (warn|notice) (deprecated|old|cleanup)|[━─█▏▎▍▌▋▊▉ ]+\d+(\.\d+)?\s*(%|[kKMG]B)|\d+(\.\d+)?\s*[kKMG]B/s)", re.I)
_INSTALL_KEEP = re.compile(r"(ERROR|error|Error|failed|FAILED|conflict|Successfully installed|added \d+ packages|vulnerabilit|Installed \d+|npm error|No solution|Traceback)")


def install(lines: list[str]) -> list[str]:
    out: list[str] = []
    noise = 0
    for ln in lines:
        if _INSTALL_KEEP.search(ln):
            out.append(ln if len(ln) < 400 else ln[:400] + " [...]")
        elif _INSTALL_NOISE.match(ln) or not ln.strip():
            noise += 1
        elif re.match(r"^\s*(WARNING|warning|npm warn)", ln) and sum(1 for o in out if o.lower().lstrip().startswith(("warning", "npm warn"))) < 5:
            out.append(ln)
        elif len(out) < 30 and not re.match(r"^\s*(\.|[━─█]+|\d+%)", ln):
            out.append(ln)
    return ([f"[{noise} download/progress/cache lines skipped]"] if noise else []) + out


# --------------------------------------------------------------------------- tür tespiti
def detect(text: str, command: str) -> str:
    cmd = (command or "").strip().lower()
    if re.search(r"\b(jest|vitest)\b|^npm\s+(run\s+)?test\b|^yarn\s+test\b|^pnpm\s+(run\s+)?test\b", cmd):
        return "jest"
    if re.search(r"\btsc\b", cmd):
        return "tsc"
    if re.search(r"\beslint\b", cmd):
        return "eslint"
    if re.match(r"^cargo\s+clippy\b", cmd):
        return "clippy"
    if re.match(r"^cargo\s+(test|nextest)\b", cmd):
        return "cargo_test"
    if re.match(r"^go\s+test\b", cmd):
        return "go_test"
    if re.search(r"(^|\s)(pip3?|uv\s+pip)\s+install\b|-m\s+pip\s+install\b|^uv\s+sync\b|^npm\s+(ci|install)\b", cmd):
        return "install"
    if cmd:
        return ""
    head, tail = text[:4000], text[-800:]
    if re.search(r"^\s*(Test Suites|Test Files):", tail, re.M):
        return "jest"
    if re.search(r"^\S.*\(\d+,\d+\): error TS\d+:|^\S+:\d+:\d+ - error TS\d+:", head, re.M):
        return "tsc"
    if re.search(r"^test result: (ok|FAILED)\.", text, re.M):
        return "cargo_test"
    if re.search(r"^(ok|FAIL)\s+\S+\s+[\d.]+s$|^--- FAIL: ", text, re.M):
        return "go_test"
    return ""


HANDLERS = {"jest": jest, "tsc": tsc, "eslint": eslint, "cargo_test": cargo_test, "clippy": clippy, "go_test": go_test, "install": install}
