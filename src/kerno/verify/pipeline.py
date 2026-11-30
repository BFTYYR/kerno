"""``kerno verify``: a deterministic gate: lint, types, tests, security, diff, plus the wiring and hollow-code phases (no LLM, stdlib only, Windows/Linux/macOS).

  1 lint        2 types        3 tests (through ``kerno run``)        4 security & hygiene (pure Python)        5 diff & blast radius

Every phase ends PASS, FAIL, WARN or SKIP. A missing tool is an explicit ``SKIP (<tool> not installed)``, never a silent PASS. Exit code 1 if any phase FAILs.
Tests run through ``kerno run``: the exit code is the real one, the log is indexed (``kerno query --id N``), and fail -> pass pairs feed the instinct engine.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import sys
import time
from typing import Dict, List, Optional

from kerno import project

PHASES = ("lint", "types", "tests", "security", "diff", "wiring", "hollow")
TOOL_TIMEOUT = 180
TEST_TIMEOUT = 900
DETAIL_LINES = 6


class Phase:
    __slots__ = ("name", "status", "ms", "detail", "findings")

    def __init__(self, name: str, status: str, detail: str = "", ms: Optional[float] = None, findings: Optional[List[dict]] = None):
        self.name, self.status, self.detail, self.ms, self.findings = name, status, detail, ms, findings or []

    def as_dict(self) -> dict:
        return {"phase": self.name, "status": self.status, "ms": None if self.ms is None else round(self.ms), "detail": self.detail, "findings": self.findings}


def skip(name: str, why: str) -> Phase:
    return Phase(name, "SKIP", why)


def detect_kind(root: str) -> str:
    def has(*names):
        return any(os.path.exists(os.path.join(root, n)) for n in names)
    if has("pyproject.toml", "setup.py", "setup.cfg", "requirements.txt"):
        return "python"
    if has("package.json"):
        return "node"
    if has("go.mod"):
        return "go"
    if has("Cargo.toml"):
        return "rust"
    return "generic"


def _which(name: str) -> Optional[str]:
    """Indirection so tests can pose as a machine without ruff/mypy/eslint (the gate must behave the same on both)."""
    return shutil.which(name)


def _have_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _run_tool(cmd: List[str], root: str, timeout: float = TOOL_TIMEOUT):
    """(exit code, output). 127 = could not start."""
    from kerno.runner import executor
    code, raw, _ = executor.execute(cmd, None, timeout, root)
    return code, raw


def _brief(raw: str) -> str:
    from kerno.runner import summarizers
    result = summarizers.compress(raw, "", frame=False)
    lines = [ln.rstrip()[:160] for ln in (result.text if result.compressed else raw).splitlines() if ln.strip()]
    return "\n".join(lines[-DETAIL_LINES:] if len(lines) > DETAIL_LINES else lines)


def _timed(fn) -> Phase:
    started = time.perf_counter()
    phase = fn()
    if phase.ms is None and phase.status != "SKIP":
        phase.ms = (time.perf_counter() - started) * 1000
    return phase


def _node_bin(root: str, name: str) -> Optional[str]:
    local = os.path.join(root, "node_modules", ".bin", name + (".cmd" if os.name == "nt" else ""))
    return local if os.path.exists(local) else _which(name)


def phase_lint(root: str, kind: str, scope: str) -> Phase:
    if kind == "python":
        if _which("ruff"):
            cmd = ["ruff", "check", scope]
        elif _have_module("ruff"):
            cmd = [sys.executable, "-m", "ruff", "check", scope]
        else:
            return skip("lint", "ruff not installed")
    elif kind == "node":
        configs = [n for n in os.listdir(root) if n.startswith((".eslintrc", "eslint.config"))]
        if not configs and _package_has(root, "eslintConfig"):
            configs = ["package.json"]
        binary = _node_bin(root, "eslint")
        if not binary:
            return skip("lint", "eslint not installed")
        if not configs:
            return skip("lint", "eslint has no config in this project")
        cmd = [binary, scope if scope != "." else "."]
    elif kind == "go":
        if not _which("go"):
            return skip("lint", "go not installed")
        cmd = ["go", "vet", "./..."]
    elif kind == "rust":
        if not _which("cargo"):
            return skip("lint", "cargo not installed")
        cmd = ["cargo", "clippy", "-q"]
    else:
        return skip("lint", "no linter known for this project type")
    code, raw = _run_tool(cmd, root)
    if code == 127:
        return skip("lint", "%s could not start" % cmd[0])
    return Phase("lint", "PASS" if code == 0 else "FAIL", ("%s: clean" % os.path.basename(cmd[0])) if code == 0 else _brief(raw))


def _package_has(root: str, key: str) -> bool:
    try:
        with open(os.path.join(root, "package.json"), encoding="utf-8", errors="replace") as fh:
            return key in json.load(fh)
    except (OSError, ValueError):
        return False


def _py_config_has(root: str, marker: str) -> bool:
    for name in ("pyproject.toml", "setup.cfg", "mypy.ini", ".mypy.ini"):
        try:
            with open(os.path.join(root, name), encoding="utf-8", errors="replace") as fh:
                if marker in fh.read() or name in ("mypy.ini", ".mypy.ini"):
                    return True
        except OSError:
            continue
    return False


def phase_types(root: str, kind: str, scope: str) -> Phase:
    if kind == "python":
        if not (_which("mypy") or _have_module("mypy")):
            return skip("types", "mypy not installed")
        if not _py_config_has(root, "mypy"):
            return skip("types", "mypy has no configuration in this project")
        cmd = ["mypy", scope] if _which("mypy") else [sys.executable, "-m", "mypy", scope]
    elif kind == "node":
        if not os.path.exists(os.path.join(root, "tsconfig.json")):
            return skip("types", "no tsconfig.json")
        binary = _node_bin(root, "tsc")
        if not binary:
            return skip("types", "tsc not installed")
        cmd = [binary, "--noEmit"]
    else:
        return skip("types", "no separate type checker for this project type")
    code, raw = _run_tool(cmd, root)
    if code == 127:
        return skip("types", "%s could not start" % cmd[0])
    return Phase("types", "PASS" if code == 0 else "FAIL", "clean" if code == 0 else _brief(raw))


def test_command(root: str, kind: str) -> Optional[List[str]]:
    """The test runner argv for this project, or None when there are no tests / no runner."""
    if kind == "python":
        tests_dir = next((d for d in ("tests", "test") if os.path.isdir(os.path.join(root, d))), None)
        has_cfg = any(os.path.exists(os.path.join(root, n)) for n in ("pytest.ini", "tox.ini", "conftest.py")) or _py_config_has(root, "pytest")
        if _have_module("pytest") and (tests_dir or has_cfg):
            return [sys.executable, "-m", "pytest", "-q"]
        if tests_dir and any(f.startswith("test") and f.endswith(".py") for f in os.listdir(os.path.join(root, tests_dir))):
            return [sys.executable, "-m", "unittest", "discover", "-s", tests_dir]
        if any(f.startswith("test") and f.endswith(".py") for f in os.listdir(root)):
            return [sys.executable, "-m", "unittest", "discover"]
        return None
    if kind == "node":
        try:
            with open(os.path.join(root, "package.json"), encoding="utf-8", errors="replace") as fh:
                script = (json.load(fh).get("scripts") or {}).get("test", "")
        except (OSError, ValueError):
            return None
        return ["npm", "test"] if script and "no test specified" not in script else None
    if kind == "go":
        return ["go", "test", "./..."] if _which("go") else None
    if kind == "rust":
        return ["cargo", "test"] if _which("cargo") else None
    return None


def phase_tests(root: str, kind: str, timeout: float) -> Phase:
    cmd = test_command(root, kind)
    if cmd is None:
        return skip("tests", "no tests or no test runner found")
    if cmd[0] not in (sys.executable,) and not _which(cmd[0]):
        return skip("tests", "%s not installed" % cmd[0])
    from kerno.runner import executor
    rec = executor.run_recorded(cmd, None, timeout, cwd=root, prove=False)      # the gate as a whole decides, not its test phase alone
    tail = [ln.rstrip()[:160] for ln in rec.summary.splitlines() if ln.strip()][-3:]
    ref = ("run #%d, unfold: kerno query \"<term>\" --id %d" % (rec.run_id, rec.run_id)) if rec.run_id else "run not stored"
    detail = "%s (exit %s; %s)" % (" ".join(os.path.basename(c) if i == 0 else c for i, c in enumerate(cmd))[:80], rec.code, ref)
    if rec.code != 0:
        detail += "\n" + "\n".join(tail)
    return Phase("tests", "PASS" if rec.code == 0 else "FAIL", detail, rec.duration_ms)


def phase_security(root: str, scope: str) -> Phase:
    from kerno.verify import scanner
    return _security_phase(scanner.scan(root, scope))


def _security_phase(findings) -> Phase:
    fails = [f for f in findings if f.level == "FAIL"]
    warns = [f for f in findings if f.level == "WARN"]
    status = "FAIL" if fails else ("WARN" if warns else "PASS")
    detail = "%d fail, %d warn" % (len(fails), len(warns)) if findings else "no findings"
    return Phase("security", status, detail, None, [f.as_dict() for f in (fails + warns)[:40]])


def _changed_files(root: str) -> Optional[List[str]]:
    out = project.git(["--no-optional-locks", "status", "--porcelain", "-uall"], root, timeout=10.0)
    if out is None:
        return None
    files = []
    for line in out.splitlines():
        name = line[3:].strip().strip('"')
        if " -> " in name:
            name = name.split(" -> ", 1)[1]
        if name:
            files.append(name.replace("\\", "/"))
    return files


def _hygiene(root: str, changed: List[str]) -> List[Dict]:
    """WARN-only checks on what is about to be committed: a forgotten ``patch_*.py``, a new binary over 2 MB, or a line-ending flip (LF <-> CRLF) in a tracked file."""
    found: List[Dict] = []
    for name in changed[:400]:
        base = os.path.basename(name)
        absolute = os.path.join(root, name)
        if base.startswith("patch_") and base.endswith(".py"):
            found.append({"level": "WARN", "file": name, "line": 0, "rule": "patch-script", "message": "temporary patch_*.py script is about to be committed"})
            continue
        try:
            size = os.path.getsize(absolute)
        except OSError:
            continue
        if size > 2 * 1024 * 1024:
            with open(absolute, "rb") as fh:
                is_binary = bytes([0]) in fh.read(8192)
            if is_binary:
                found.append({"level": "WARN", "file": name, "line": 0, "rule": "big-binary", "message": "binary file over 2 MB (%d KB)" % (size // 1024)})
    for name in changed[:30]:
        absolute = os.path.join(root, name)
        try:
            if os.path.getsize(absolute) > 1024 * 1024:
                continue
            with open(absolute, "rb") as fh:
                now = fh.read()
        except OSError:
            continue
        if bytes([0]) in now[:8192]:
            continue
        before = project.git(["--no-optional-locks", "show", "HEAD:" + name], root, timeout=5.0)
        if before is None:
            continue
        old = before.encode("utf-8", "replace")
        CR, LF = bytes([13]), bytes([10])
        old_crlf, new_crlf = old.count(CR + LF), now.count(CR + LF)
        old_lf, new_lf = old.count(LF) - old_crlf, now.count(LF) - new_crlf
        # A whole-file LF -> CRLF difference is normal with core.autocrlf; the real hazard is a file that was uniform at HEAD and is MIXED now.
        if (old_crlf == 0 or old_lf == 0) and new_crlf > 0 and new_lf > 0:
            found.append({"level": "WARN", "file": name, "line": 0, "rule": "line-ending-shift", "message": "file had uniform line endings at HEAD and now mixes LF and CRLF"})
    return found


def phase_diff(root: str, scope: str) -> Phase:
    if not project._find_git(root):
        return skip("diff", "not a git repository")
    changed = _changed_files(root)
    if changed is None:
        return skip("diff", "git could not report status")
    stat = (project.git(["--no-optional-locks", "diff", "--shortstat", "HEAD"], root, timeout=10.0)
            or project.git(["--no-optional-locks", "diff", "--shortstat"], root, timeout=10.0) or "").strip()
    detail = (stat or "no tracked changes") + "; %d changed/untracked file(s)" % len(changed)
    hygiene = _hygiene(root, changed)
    if hygiene:
        detail += "; hygiene: " + "; ".join("%s %s" % (h["rule"], h["file"]) for h in hygiene[:5]) + (" (+%d)" % (len(hygiene) - 5) if len(hygiene) > 5 else "")
    if scope in (".", ""):
        return Phase("diff", "WARN" if hygiene else "PASS", detail, None, hygiene)
    base = os.path.relpath(scope if os.path.isabs(scope) else os.path.join(root, scope), root).replace("\\", "/")
    outside = [name for name in changed if name != base and not name.startswith(base.rstrip("/") + "/")]
    if outside:
        listed = ", ".join(outside[:8]) + (" (+%d more)" % (len(outside) - 8) if len(outside) > 8 else "")
        return Phase("diff", "WARN", detail + "; outside --scope %s: %s" % (base, listed), None, [{"level": "WARN", "file": n, "line": 0, "rule": "outside-scope", "message": "changed outside --scope"} for n in outside[:40]])
    return Phase("diff", "PASS", detail + "; all inside --scope")


def _findings_phase(name: str, findings, clean: str) -> Phase:
    fails = [f for f in findings if f.level == "FAIL"]
    if not findings:
        return Phase(name, "PASS", clean)
    return Phase(name, "FAIL" if fails else "WARN", "%d fail, %d warn" % (len(fails), len(findings) - len(fails)), None, [f.as_dict() for f in findings[:40]])


def phase_hollow(root: str, scope: str) -> Phase:
    """Every file of a Kerno checkout must be clean. Elsewhere the gate is a ratchet: changed and new files FAIL, older untouched ones only WARN."""
    from kerno.verify import hollow, wiring
    files = hollow.all_python(root, scope)
    if not files:
        return skip("hollow", "no Python files")
    findings = hollow.scan_files(root, files)
    if findings and not wiring.is_kerno_checkout(root):
        try:
            changed = set(changed_set(root))
        except VerifyError:
            changed = set(files)
        for item in findings:
            if item.file not in changed:
                item.level = "WARN"
    return _findings_phase("hollow", findings, "no swallowed errors, fake tests, stubs or silenced tests")


def phase_wiring(root: str, always: bool = False, files=None) -> Phase:
    from kerno.verify import wiring
    if wiring.is_kerno_checkout(root):
        return _findings_phase("wiring", wiring.audit_kerno(root), "every module, command, rule and CLI branch is wired")
    if files is None:
        if not always:
            return skip("wiring", "use --wiring to check that changed modules are imported somewhere")
        try:
            files = changed_set(root)
        except VerifyError as exc:
            return skip("wiring", str(exc))
    if not files:
        return skip("wiring", "no changed files")
    return _findings_phase("wiring", wiring.audit_changed(root, files), "every changed module is imported somewhere")


def phase_hollow_changed(root: str, files) -> Phase:
    from kerno.verify import hollow
    if not [f for f in files if f.endswith(".py")]:
        return skip("hollow", "no changed Python files")
    return _findings_phase("hollow", hollow.scan_files(root, files), "no swallowed errors, fake tests, stubs or silenced tests")


def phase_affected_tests(root: str, files, timeout: float = TEST_TIMEOUT) -> Phase:
    """Run only the test files that reach the changed files (and changed test files themselves)."""
    wanted = _affected_tests(root, files)
    wanted = [t for t in wanted if t.endswith(".py") and os.path.isfile(os.path.join(root, t))]
    if not wanted:
        return skip("tests", "no Python test reaches the changed files")
    workers = _workers(len(wanted))
    started = time.perf_counter()
    results = _run_test_files(root, wanted, workers, timeout)
    elapsed = (time.perf_counter() - started) * 1000
    failed = [r for r in results if r[1] != 0]
    slowest = ", ".join("%s %.0fs" % (r[0].rsplit("/", 1)[-1], r[2]) for r in sorted(results, key=lambda r: -r[2])[:3])
    detail = "%d affected test file(s), %d worker(s), exit %s; slowest: %s" % (len(wanted), workers, failed[0][1] if failed else 0, slowest)
    if failed:
        for name, code, _seconds, output in failed[:3]:
            tail = [ln.rstrip()[:160] for ln in output.splitlines() if ln.strip()][-4:]
            detail += "\n%s (exit %s)\n%s" % (name, code, "\n".join(tail))
        return Phase("tests", "FAIL", detail, elapsed)
    _covered(root, wanted)
    return Phase("tests", "PASS", detail, elapsed)


def _workers(files: int) -> int:
    try:
        asked = int(os.environ.get("KERNO_VERIFY_WORKERS", "0"))
    except ValueError:
        asked = 0
    if asked > 0:
        return min(asked, 8)
    return min(4, os.cpu_count() or 2) if files >= 3 else 1


def _run_test_files(root: str, wanted: list, workers: int, timeout: float) -> list:
    """(file, exit code, seconds, output) per test file, each in its own process. Parallel workers get their own TMP and KERNO_HOME, so two of them
    never fight over one temporary folder or database (a source of false failures on Windows)."""
    import tempfile
    from concurrent.futures import ThreadPoolExecutor
    from kerno.runner import executor
    base = tempfile.mkdtemp(prefix="kerno_w%d_" % os.getpid())
    runner = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"] if _have_module("pytest") else [sys.executable, "-m", "unittest"]

    def one(item):
        index, name = item
        extra = {}
        if workers > 1:
            folder = os.path.join(base, "w%d" % index)
            os.makedirs(folder, exist_ok=True)
            extra = {"TMP": folder, "TEMP": folder, "TMPDIR": folder, "KERNO_HOME": os.path.join(folder, "kerno_home")}
        began = time.perf_counter()
        code, output, _ms = executor.execute(runner + [name], None, timeout, root, extra_env=extra)
        return name, code, time.perf_counter() - began, output

    try:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            return list(pool.map(one, enumerate(wanted)))
    finally:
        shutil.rmtree(base, ignore_errors=True)


def _covered(root: str, tests) -> bool:
    try:
        from kerno import evidence
        return evidence.record_tests(root, "pytest " + " ".join(tests))
    except Exception:
        return False        # bookkeeping must never change a verdict


class VerifyError(ValueError):
    """The requested verification cannot be performed (so it must not be reported as a PASS)."""


LINT_CHUNK = 80                  # files per linter call: Windows command lines are limited to ~32K characters
JS_EXT = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".vue")


def changed_set(root: str, base: Optional[str] = None, scope: str = ".") -> List[str]:
    """Existing files that are modified/staged/untracked in the work tree, plus (with ``base``) those committed in ``base..HEAD``."""
    if not project._find_git(root):
        raise VerifyError("--changed needs a git repository")
    out = project.git(["--no-optional-locks", "status", "--porcelain", "-z", "-uall"], root, timeout=30.0)
    if out is None:
        raise VerifyError("git could not report the work tree status")
    names, entries = [], iter(out.split("\0"))
    for entry in entries:
        if len(entry) < 4:
            continue
        names.append(entry[3:])
        if entry[0] in "RC":
            next(entries, None)              # the old name of a rename/copy follows as its own field
    if base:
        if base.startswith("-") or project.git(["rev-parse", "--verify", "--quiet", base + "^{commit}"], root, timeout=10.0) is None:
            raise VerifyError("--base %r is not a commit in this repository" % base)
        committed = project.git(["--no-optional-locks", "diff", "--name-only", "-z", "--diff-filter=ACMR", base + "..HEAD"], root, timeout=30.0)
        if committed is None:
            raise VerifyError("git could not diff %s..HEAD" % base)
        names.extend(committed.split("\0"))
    prefix = ""
    if scope not in (".", ""):
        prefix = os.path.relpath(scope if os.path.isabs(scope) else os.path.join(root, scope), root).replace("\\", "/").rstrip("/")
    unique = sorted({n.replace("\\", "/") for n in names if n})
    return [n for n in unique if os.path.isfile(os.path.join(root, n)) and (not prefix or n == prefix or n.startswith(prefix + "/"))]


def phase_lint_changed(root: str, kind: str, files: List[str]) -> Phase:
    if not files:
        return skip("lint", "no changed files")
    targets = [f for f in files if f.endswith((".py", ".pyi"))]
    if targets:
        if _which("ruff"):
            label, base_cmd = "ruff", ["ruff", "check", "--force-exclude", "--"]
        elif _have_module("ruff"):
            label, base_cmd = "ruff", [sys.executable, "-m", "ruff", "check", "--force-exclude", "--"]
        else:
            return skip("lint", "ruff not installed")
    else:
        targets = [f for f in files if f.endswith(JS_EXT)]
        binary = _node_bin(root, "eslint") if kind == "node" else None
        if not targets or not binary:
            return skip("lint", "no changed files this machine has a linter for")
        label, base_cmd = "eslint", [binary]
    failures = []
    for start in range(0, len(targets), LINT_CHUNK):
        code, raw = _run_tool(base_cmd + targets[start:start + LINT_CHUNK], root)
        if code == 127:
            return skip("lint", "%s could not start" % label)
        if code != 0:
            failures.append(raw)
    if failures:
        return Phase("lint", "FAIL", _brief("\n".join(failures)))
    return Phase("lint", "PASS", "%s: clean (%d changed file(s))" % (label, len(targets)))


def phase_security_changed(root: str, files: List[str]) -> Phase:
    if not files:
        return skip("security", "no changed files")
    from kerno.verify import scanner
    return _security_phase(scanner.scan_changed(root, files))


def phase_diff_changed(root: str, files: List[str], base: Optional[str]) -> Phase:
    hygiene = _hygiene(root, files)
    detail = "%d changed/untracked file(s)%s" % (len(files), " since %s" % base if base else "")
    if files:
        detail += ": " + ", ".join(files[:5]) + (" (+%d more)" % (len(files) - 5) if len(files) > 5 else "")
    if hygiene:
        detail += "; hygiene: " + "; ".join("%s %s" % (h["rule"], h["file"]) for h in hygiene[:5])
    return Phase("diff", "WARN" if hygiene else "PASS", detail, None, hygiene)


def run_changed(root: str, scope: str = ".", base: Optional[str] = None, skip=(), affected_tests: bool = False, wiring_check: bool = False) -> Dict:
    """Lint, security and diff on the changed files only: older debt in untouched files cannot fail the gate. Types and tests are not run."""
    started_at = time.time()
    files = changed_set(root, base, scope)
    kind = detect_kind(root)

    def not_run(name):
        return lambda: Phase(name, "SKIP", "not run with --changed (use plain `kerno verify` for %s)" % name)

    tests_step = (lambda: phase_affected_tests(root, files)) if affected_tests else not_run("tests")
    steps = (("lint", lambda: phase_lint_changed(root, kind, files)), ("types", not_run("types")), ("tests", tests_step),
             ("security", lambda: phase_security_changed(root, files)), ("diff", lambda: phase_diff_changed(root, files, base)),
             ("wiring", lambda: phase_wiring(root, wiring_check, files if wiring_check else None)), ("hollow", lambda: phase_hollow_changed(root, files)))
    phases = [_skipped(name) if name in skip else _timed(step) for name, step in steps]
    verdict = "FAIL" if any(p.status == "FAIL" for p in phases) else "PASS"
    affected = _affected_tests(root, files)
    if affected:
        for phase in phases:
            if phase.name == "tests" and phase.status == "SKIP":
                phase.detail += "\nrun these first (they depend on the changed files): " + ", ".join(affected[:8])
    _record(root, phases, verdict, "kerno verify --changed", started_at, scope)
    return {"verdict": verdict, "kind": kind, "root": root, "scope": scope, "changed_files": files, "affected_tests": affected, "phases": phases}


def _affected_tests(root: str, files) -> list:
    try:
        from kerno.symbols import impact, indexer, refs
        sources = list(files)
        if not any(indexer.lang_of(f) or f.endswith(refs.ASSET_EXT) for f in sources):
            return []
        report = impact.analyze([os.path.join(root, f) for f in sources[:40]], cwd=root, max_references=0)
        return sorted(set(report["affected_tests"]) | {f for f in sources if impact.is_test(f)})
    except Exception:
        return []           # an extra hint only


def _skipped(name: str) -> Phase:
    return Phase(name, "SKIP", "skipped on request (--skip %s)" % name)


def run(root: str, scope: str = ".", test_timeout: float = TEST_TIMEOUT, skip=(), wiring_check: bool = False) -> Dict:
    """``skip``: phase names left out on request (always an explicit SKIP). ``--skip tests`` is how to verify a repository you must not execute anything in."""
    kind = detect_kind(root)
    started_at = time.time()
    steps = (("lint", lambda: phase_lint(root, kind, scope)), ("types", lambda: phase_types(root, kind, scope)),
             ("tests", lambda: phase_tests(root, kind, test_timeout)), ("security", lambda: phase_security(root, scope)), ("diff", lambda: phase_diff(root, scope)),
             ("wiring", lambda: phase_wiring(root, wiring_check)), ("hollow", lambda: phase_hollow(root, scope)))
    phases = [_skipped(name) if name in skip else _timed(step) for name, step in steps]
    failed = sum(1 for p in phases if p.status == "FAIL")
    verdict = "FAIL" if failed else "PASS"
    _record(root, phases, verdict, "kerno verify" + ("" if scope in (".", "") else " --scope " + scope), started_at, scope)
    return {"verdict": verdict, "kind": kind, "root": root, "scope": scope, "phases": phases}


def _record(root: str, phases, verdict: str, command: str, started_at: float, scope: str = ".") -> bool:
    """Feed the evidence gate and the learning loop. A run that checked nothing, or only part of the tree (``--scope``), proves nothing."""
    try:
        from kerno import evidence
        from kerno.instincts import engine
        owner = project.resolve(root)
        for phase in phases:
            if phase.name in ("lint", "types", "security") and phase.status in ("PASS", "WARN", "FAIL"):
                engine.observe_gate(owner.repo_id, "verify:" + phase.name, phase.status == "FAIL", "`kerno verify` %s" % phase.name,
                                    phase.detail.split("\n")[0][:120])
        if verdict == "FAIL":
            return evidence.record_red(root)
        if scope in (".", "") and any(p.name in ("lint", "types", "tests", "security") and p.status in ("PASS", "WARN") for p in phases):      # static hygiene alone proves nothing
            if any(p.name == "tests" and p.status == "PASS" for p in phases):
                evidence.record_tests(root, "kerno verify")                    # the whole suite ran
            return evidence.record_green(root, command, started_at)
        return False
    except Exception:
        return False        # bookkeeping must never change a verdict


def render(result: Dict) -> str:
    phases = result["phases"]
    lines = ["kerno verify | %s | %s | scope: %s" % (result["kind"], result["root"], result["scope"]), ""]
    lines.append(" #  phase      status  time      detail")
    for number, phase in enumerate(phases, 1):
        first, _, rest = phase.detail.partition("\n")
        ms = "-" if phase.ms is None else "%d ms" % round(phase.ms)
        lines.append("%2d  %-9s  %-6s  %-8s  %s" % (number, phase.name, phase.status, ms, first))
        lines.extend("                                  %s" % extra for extra in rest.splitlines())
    shown = [f for p in phases for f in p.findings][:20]
    if shown:
        lines.append("")
        lines.append("findings:")
        lines.extend("  %s %s:%s %s: %s" % (f["level"], f["file"], f["line"], f["rule"], f["message"]) for f in shown)
    counts = {s: sum(1 for p in phases if p.status == s) for s in ("PASS", "FAIL", "WARN", "SKIP")}
    lines.append("")
    lines.append("VERDICT: %s (%d pass, %d fail, %d warn, %d skip)" % (result["verdict"], counts["PASS"], counts["FAIL"], counts["WARN"], counts["SKIP"]))
    return "\n".join(lines)


def main(argv: List[str]) -> int:
    import argparse
    from kerno import platform_io
    platform_io.setup_utf8()
    parser = argparse.ArgumentParser(prog="kerno verify", description="deterministic verification gate")
    parser.add_argument("--scope", default=".", help="limit lint, types, security and the diff check to this path (relative to the project root)")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument("--root", default=None, help="project root (default: the git work tree, else the current directory)")
    parser.add_argument("--test-timeout", type=float, default=TEST_TIMEOUT)
    parser.add_argument("--skip", action="append", default=[], choices=["lint", "types", "tests", "security", "diff", "wiring", "hollow"],
                        help="leave a phase out (shown as SKIP); e.g. --skip tests to inspect a repository without running anything in it")
    parser.add_argument("--changed", action="store_true", help="lint, security and diff on changed + untracked files only (types and tests are not run)")
    parser.add_argument("--base", default=None, help="also include files committed in <ref>..HEAD (implies --changed)")
    parser.add_argument("--wiring", action="store_true", help="also require every changed module to be imported somewhere (automatic in a Kerno checkout)")
    parser.add_argument("--affected-tests", action="store_true", help="with --changed: run the test files that reach the change")
    ns = parser.parse_args(argv)
    if ns.root:
        root = os.path.realpath(ns.root)
    else:
        owner = project.resolve()
        root = owner.root if owner.in_git else os.path.realpath(os.getcwd())
    if ns.changed or ns.base:
        try:
            result = run_changed(root, ns.scope, ns.base, tuple(ns.skip), ns.affected_tests, ns.wiring)
        except VerifyError as exc:
            print("kerno verify: %s" % exc, file=sys.stderr)
            return 2
    else:
        result = run(root, ns.scope, ns.test_timeout, tuple(ns.skip), ns.wiring)
    if ns.json:
        print(json.dumps({**result, "phases": [p.as_dict() for p in result["phases"]]}, indent=2, ensure_ascii=False))
    else:
        print(render(result))
    return 1 if result["verdict"] == "FAIL" else 0
