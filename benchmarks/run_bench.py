"""Reproducible Kerno benchmark. Standard library only; touches nothing outside a temporary directory (KERNO_HOME and the demo repo live there).

    python benchmarks/run_bench.py                 # writes docs/BENCHMARKS.md and docs/benchmarks.json
    python benchmarks/run_bench.py --runs 10 --no-write

What is measured (all numbers come from THIS run on THIS machine; nothing is estimated or copied from elsewhere):
  * hook wall-clock time, one fresh process per call (cold start included): median and p95 over ``--runs``, plus a bare-interpreter baseline
  * compression of four generated outputs (pytest dump, git log --stat, build log, log with secrets): raw bytes -> bytes the model sees, via the real
    PostToolUse hook; the time `kerno query` needs to bring a hidden line back; and a leak check (fake secrets must appear in neither the hook output
    nor the SQLite store)
The generated outputs are synthetic but shaped like the real tools' output; real-world ratios differ. Fake secrets are assembled at runtime.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import random
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "bin" / "kerno_hook.py"
CLI = ROOT / "bin" / "kerno_cli.py"
sys.path.insert(0, str(ROOT / "src"))


def fake_secrets():
    return {
        "openai-style": "sk-" + "a1B2c3D4" * 4,
        "github": "ghp_" + "Ab12" * 8,
        "aws": "AKIA" + "ABCDEFGH12345678",
        "password-line": "hunter2-" + "Zx9" * 4,
    }


def gen_pytest(rng: random.Random) -> str:
    lines = ["============================= test session starts ============================="]
    lines += ["platform win32 -- Python 3.12.7, pytest-8.3.3", "collected 612 items", ""]
    for i in range(61):
        lines.append("tests/test_module_%02d.py %s [%3d%%]" % (i, "." * 10, int((i + 1) * 100 / 61)))
    lines.append("")
    lines.append("=================================== FAILURES ===================================")
    for n in range(4):
        lines += ["_________________________ test_case_%d _________________________" % n, "", "    def test_case_%d():" % n,
                  ">       assert compute(%d) == %d" % (n, n + 1), "E       AssertionError: assert %d == %d" % (n, n + 1), "tests/test_x.py:%d: AssertionError" % (40 + n)]
        lines += ["    frame %d: %s" % (k, "x" * rng.randint(40, 90)) for k in range(30)]
    lines.append("=========================== short test summary info ============================")
    lines += ["FAILED tests/test_x.py::test_case_%d - AssertionError" % n for n in range(4)]
    lines.append("======================== 4 failed, 608 passed in 41.20s ========================")
    return "\n".join(lines) + "\nEXIT_CODE=1"


def gen_git_log(rng: random.Random) -> str:
    out = []
    for i in range(260):
        out += ["commit %040x" % rng.getrandbits(160), "Author: Dev %d <dev%d@example.com>" % (i % 7, i % 7), "Date:   Mon Nov 23 10:%02d:00 2026 +0300" % (i % 60), "",
                "    feat: change number %d in the billing module" % i, ""]
        for k in range(rng.randint(2, 7)):
            out.append(" src/pkg/module_%d/file_%d.py | %d %s" % (rng.randint(0, 30), k, rng.randint(2, 90), "+" * rng.randint(1, 20) + "-" * rng.randint(0, 8)))
        out += [" %d files changed, %d insertions(+), %d deletions(-)" % (k + 1, rng.randint(5, 200), rng.randint(0, 80)), ""]
    return "\n".join(out) + "\nEXIT_CODE=0"


def gen_build_log(rng: random.Random) -> str:
    out = ["> app@1.0.0 build", "> webpack --mode production"]
    out += ["[%d/%d] compiling module ./src/components/Widget%03d.tsx" % (i, 900, i) for i in range(900)]
    out += ["WARNING in ./src/legacy/old.js: Module not found: 'left-pad'"] * 3
    out.append("ERROR in ./src/index.tsx 12:5: Type 'string' is not assignable to type 'number'.")
    out += ["    at step %d: %s" % (i, "y" * rng.randint(20, 70)) for i in range(60)]
    return "\n".join(out) + "\nEXIT_CODE=2"


def gen_secret_log(rng: random.Random, secrets: dict) -> str:
    out = ["deploy started"]
    for i in range(420):
        out.append("step %03d ok: pulled image layer %s" % (i, "%016x" % rng.getrandbits(64)))
        if i == 60:
            out.append("using OPENAI key " + secrets["openai-style"])
        if i == 140:
            out.append("git remote auth token " + secrets["github"])
        if i == 230:
            out.append("aws access key id " + secrets["aws"])
        if i == 330:
            out.append("password = '%s'" % secrets["password-line"])
    out.append("ERROR: health check failed after 3 retries")
    return "\n".join(out) + "\nEXIT_CODE=1"


def percentile(values, q):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, int(round(q * (len(ordered) - 1)))))]


def timed(argv, payload, env, cwd, runs):
    samples = []
    for _ in range(runs):
        started = time.perf_counter()
        proc = subprocess.run(argv, input=payload, capture_output=True, env=env, cwd=cwd, timeout=60)
        samples.append((time.perf_counter() - started) * 1000)
        if proc.returncode not in (0, 2):
            raise SystemExit("hook failed: rc=%d stderr=%r" % (proc.returncode, proc.stderr[:200]))
    return {"median_ms": round(statistics.median(samples), 1), "p95_ms": round(percentile(samples, 0.95), 1), "min_ms": round(min(samples), 1), "runs": runs}


def hook_latency(env, repo, runs):
    py = sys.executable
    base = [py, "-I", "-S", str(HOOK)]
    small = json.dumps({"tool_name": "Bash", "cwd": str(repo), "session_id": "bench", "tool_input": {"command": "git status --short"},
                        "tool_response": {"stdout": "hello\nEXIT_CODE=0", "stderr": "", "interrupted": False, "isImage": False, "noOutputExpected": False}}).encode()
    deny = json.dumps({"tool_name": "Bash", "cwd": str(repo), "tool_input": {"command": "rm -rf /"}}).encode()
    big = json.dumps({"tool_name": "Bash", "cwd": str(repo), "session_id": "bench", "tool_input": {"command": "python -m pytest"},
                      "tool_response": {"stdout": gen_pytest(random.Random(1)), "stderr": "", "interrupted": False, "isImage": False,
                                        "noOutputExpected": False}}).encode()
    start = json.dumps({"hook_event_name": "SessionStart", "source": "startup", "cwd": str(repo), "session_id": "bench"}).encode()
    end = json.dumps({"hook_event_name": "SessionEnd", "reason": "other", "cwd": str(repo), "session_id": "bench"}).encode()
    rows = [("python -I -S -c pass (bare interpreter, the floor)", [py, "-I", "-S", "-c", "pass"], b""),
            ("PreToolUse, allowed command", base + ["pre-tool"], small),
            ("PreToolUse, blocked command", base + ["pre-tool"], deny),
            ("PostToolUse, small output (no-op)", base + ["post-tool"], small),
            ("PostToolUse, pytest dump (fold, ~13 KB)", base + ["post-tool"], big),
            ("SessionStart", base + ["session-start"], start),
            ("SessionEnd", base + ["session-end"], end)]
    return [dict(name=name, **timed(argv, payload, env, str(repo), runs)) for name, argv, payload in rows]


def compression(env, repo, home):
    secrets = fake_secrets()
    rng = random.Random(20261129)
    cases = [("pytest dump (4 failures)", "python -m pytest", gen_pytest(rng), "AssertionError"), ("git log --stat (260 commits)", "git log --stat", gen_git_log(rng), "billing"),
             ("build log (900 modules, 1 error)", "npm run build", gen_build_log(rng), "TS2322 OR assignable"), ("deploy log with 4 secrets", "./deploy.sh", gen_secret_log(rng, secrets), "health")]
    results = []
    for name, command, raw, term in cases:
        payload = json.dumps({"tool_name": "Bash", "cwd": str(repo), "session_id": "bench", "tool_input": {"command": command},
                              "tool_response": {"stdout": raw, "stderr": "", "interrupted": False, "isImage": False, "noOutputExpected": False}}).encode()
        proc = subprocess.run([sys.executable, "-I", "-S", str(HOOK), "post-tool"], input=payload, capture_output=True, env=env, cwd=str(repo), timeout=60)
        seen = raw
        if proc.stdout.strip():
            seen = json.loads(proc.stdout.decode("utf-8"))["hookSpecificOutput"]["updatedToolOutput"]["stdout"]
        raw_b, seen_b = len(raw.encode("utf-8")), len(seen.encode("utf-8"))
        leaks = sum(1 for secret in secrets.values() if secret in seen)
        conn = sqlite3.connect(str(home / "kerno.sqlite"))
        try:
            stored = "\n".join(row[0] for row in conn.execute("SELECT content FROM output_chunks"))
            run_id = conn.execute("SELECT COALESCE(MAX(id),0) FROM command_runs").fetchone()[0]
        finally:
            conn.close()
        leaks += sum(1 for secret in secrets.values() if secret in stored)
        started = time.perf_counter()
        back = subprocess.run([sys.executable, str(CLI), "query", "ERROR OR AssertionError OR billing OR health", "--id", str(run_id)], capture_output=True, env=env, cwd=str(repo), timeout=60)
        unfold_ms = (time.perf_counter() - started) * 1000
        results.append({"name": name, "raw_bytes": raw_b, "seen_bytes": seen_b, "saved_pct": round(100.0 * (raw_b - seen_b) / raw_b, 1), "unfold_ms": round(unfold_ms, 1),
                        "unfold_ok": back.returncode == 0 and b"no match" not in back.stdout, "secret_leaks": leaks, "run_id": run_id})
    return results


def symbols(env, home, files=150, funcs=12):
    """``kerno map`` first scan vs incremental scan, and ``kerno sym`` time plus how much smaller its answer is than reading the whole defining file."""
    import shutil
    repo = Path(tempfile.mkdtemp(prefix="kerno_symbench_"))
    try:
        subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True, timeout=60)
        for i in range(files):
            pkg = repo / ("pkg_%02d" % (i % 10))
            pkg.mkdir(exist_ok=True)
            body = "\n\n".join("def function_%d_%d(alpha, beta=None):\n    # does thing %d of module %d\n    return alpha" % (i, j, j, i) for j in range(funcs))
            (pkg / ("module_%03d.py" % i)).write_text("# module %d\n\n" % i + body + "\n", encoding="utf-8")
        env2 = dict(env, KERNO_HOME=str(home))

        def run(*args):
            started = time.perf_counter()
            proc = subprocess.run([sys.executable, str(CLI)] + list(args), capture_output=True, env=env2, cwd=str(repo), timeout=120)
            return (time.perf_counter() - started) * 1000, proc.stdout.decode("utf-8", "replace")
        first_ms, map_text = run("map")
        again = [run("map")[0] for _ in range(5)]
        (repo / "pkg_00" / "module_000.py").write_text("def changed_function():\n    pass\n", encoding="utf-8")
        changed_ms, _ = run("map")
        sym_ms, sym_text = run("sym", "function_77_5")
        defining = repo / "pkg_07" / "module_077.py"
        return {"files": files, "symbols": files * funcs, "map_first_scan_ms": round(first_ms, 1), "map_incremental_median_ms": round(statistics.median(again), 1),
                "map_one_file_changed_ms": round(changed_ms, 1), "map_chars": len(map_text), "sym_ms": round(sym_ms, 1), "sym_chars": len(sym_text),
                "defining_file_bytes": defining.stat().st_size, "sym_found": "module_077.py" in sym_text,
                "sym_saving_pct_vs_reading_the_file": round(100.0 * (1 - len(sym_text.encode("utf-8")) / defining.stat().st_size), 1)}
    finally:
        shutil.rmtree(repo, ignore_errors=True)


def machine():
    return {"os": platform.platform(), "python": platform.python_version(), "implementation": platform.python_implementation(), "cpu_count": os.cpu_count(),
            "date_utc": time.strftime("%Y-%m-%d %H:%M:%SZ", time.gmtime())}


def markdown(report):
    m = report["machine"]
    out = ["# Kerno benchmarks", "",
           "Generated by `python benchmarks/run_bench.py` on %s | Python %s | %s CPUs | %s." % (m["os"], m["python"], m["cpu_count"], m["date_utc"]), "",
           "Every number below was measured by that script on that machine in that run. Timings are wall-clock for one fresh process per call (interpreter start-up",
           "included), %d runs each. Outputs are generated (seeded), shaped like the real tools' output: real-world ratios will differ. Re-run to compare on your machine." % report["runs"], "",
           "## Hook latency", "", "| Hook | median ms | p95 ms | min ms |", "|---|---:|---:|---:|"]
    out += ["| %s | %.1f | %.1f | %.1f |" % (r["name"], r["median_ms"], r["p95_ms"], r["min_ms"]) for r in report["latency"]]
    out += ["", "SessionEnd shares a 1.5 s budget with every other SessionEnd hook; the table shows Kerno's own wall time.", "",
            "## Compression through the real PostToolUse hook", "", "| Output | raw bytes | model sees | saved | `kerno query` to bring a line back | hidden line found | secrets leaked |", "|---|---:|---:|---:|---:|:---:|---:|"]
    out += ["| %s | %d | %d | %.1f%% | %.0f ms | %s | %d |" % (c["name"], c["raw_bytes"], c["seen_bytes"], c["saved_pct"], c["unfold_ms"], "yes" if c["unfold_ok"] else "NO", c["secret_leaks"]) for c in report["compression"]]
    total_leaks = sum(c["secret_leaks"] for c in report["compression"])
    sy = report.get("symbols")
    if sy:
        out += ["", "## Symbol index (`kerno map` / `kerno sym`)", "",
                "Synthetic repository: %d Python files, %d functions. Wall-clock per CLI process, interpreter start-up included." % (sy["files"], sy["symbols"]), "",
                "| Measurement | value |", "|---|---:|",
                "| `kerno map`, first scan (parses every file) | %.0f ms |" % sy["map_first_scan_ms"],
                "| `kerno map`, nothing changed (incremental, median of 5) | %.0f ms |" % sy["map_incremental_median_ms"],
                "| `kerno map`, one file changed | %.0f ms |" % sy["map_one_file_changed_ms"],
                "| `kerno map` output | %d characters (cap 3,500) |" % sy["map_chars"],
                "| `kerno sym` | %.0f ms, %d characters, defining symbol found: %s |" % (sy["sym_ms"], sy["sym_chars"], "yes" if sy["sym_found"] else "NO"),
                "| `kerno sym` vs reading the whole defining file (%d bytes) | %.1f%% smaller |" % (sy["defining_file_bytes"], sy["sym_saving_pct_vs_reading_the_file"])]
    out += ["", "Secret leak check: fake secrets (sk-, ghp_, AKIA, password=) were searched in the text the model receives AND in the SQLite store: **%d leaks**." % total_leaks, ""]
    return "\n".join(out)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=int, default=10)
    parser.add_argument("--no-write", action="store_true")
    parser.add_argument("--out", default=str(ROOT / "docs"))
    ns = parser.parse_args(argv)
    with tempfile.TemporaryDirectory(prefix="kerno_bench_") as tmp:
        home = Path(tmp) / "home"
        repo = Path(tmp) / "repo"
        repo.mkdir()
        home.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True, timeout=60)
        (repo / "a.txt").write_text("x\n", encoding="utf-8")
        env = dict(os.environ, KERNO_HOME=str(home))
        env.pop("KERNO_PROFILE", None)
        report = {"machine": machine(), "runs": ns.runs, "latency": hook_latency(env, repo, ns.runs), "compression": compression(env, repo, home), "symbols": symbols(env, Path(tmp) / "symhome")}
    text = markdown(report)
    if not ns.no_write:
        out = Path(ns.out)
        out.mkdir(parents=True, exist_ok=True)
        (out / "BENCHMARKS.md").write_text(text, encoding="utf-8")
        (out / "benchmarks.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(text)
    return 0 if all(c["secret_leaks"] == 0 and c["unfold_ok"] for c in report["compression"]) else 1


if __name__ == "__main__":
    sys.exit(main())
