"""A/B token measurement: what does the model have to read WITHOUT Kerno and WITH Kerno, for the same three tasks? Deterministic, offline, 0 USD.

    python benchmarks/ab_harness.py [--json FILE] [--markdown FILE]
    python benchmarks/ab_harness.py --live-haiku        # optional, spends real money; only when you ask for it

Tokens are bytes / 4, an ESTIMATE, the same on both sides. The fixtures are synthetic. Kerno's side includes what Kerno itself puts into the context:
its slash command descriptions (every new chat) and the folded-output header. Two baselines are reported where the harness or a careful model would do
better than the naive one, so that the saving is not inflated.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLI = str(ROOT / "bin" / "kerno_cli.py")
NATIVE_LIMIT, NATIVE_PREVIEW = 30_000, 2_000          # Claude Code 2.1.x keeps only a ~2 KB preview of outputs above ~30K characters (docs/KANITLAR.md D8)


def tokens(size: int) -> int:
    return (size + 3) // 4


def boot_tax() -> int:
    """Bytes Kerno adds to every new chat: name + description of each slash command."""
    total = 0
    for path in (ROOT / "src" / "kerno" / "commands").glob("kerno-*.md"):
        line = next((ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.startswith("description:")), "")
        total += len(path.stem) + len(line.encode("utf-8"))
    return total


class Lab:
    def __init__(self, base: Path):
        self.base = base
        self.env = dict(os.environ, KERNO_HOME=str(base / "home"), HOME=str(base / "user"), USERPROFILE=str(base / "user"))
        (base / "user").mkdir()

    def repo(self, name: str, files: dict) -> Path:
        root = self.base / name
        for rel, text in files.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text, encoding="utf-8")
        for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "init"]):
            subprocess.run(["git", "-c", "user.name=ab", "-c", "user.email=ab@ab.invalid", *args], cwd=root, check=True, capture_output=True, timeout=120)
        return root

    def kerno(self, root: Path, *args) -> bytes:
        done = subprocess.run([sys.executable, CLI, *args], cwd=root, env=self.env, capture_output=True, timeout=300)
        return done.stdout + done.stderr


def native(size: int) -> int:
    return NATIVE_PREVIEW if size > NATIVE_LIMIT else size


def scenario_noisy_log(lab: Lab) -> dict:
    needle = "AssertionError: invoice total drifted by one cent"
    lines = ["tests/test_mod_%03d.py::test_case_%02d PASSED [%2d%%]" % (i % 150, i % 50, i % 100) for i in range(1500)]
    lines[800:800] = ["tests/test_billing.py::test_total FAILED", "    def test_total():", ">       assert total([10, 20]) == 30", "E       " + needle,
                      "tests/test_billing.py:12: AssertionError"]
    script = "import sys\nsys.stdout.write(open('log.txt', encoding='utf-8').read())\nsys.exit(1)\n"
    root = lab.repo("log", {"log.txt": "\n".join(lines) + "\n1 failed, 1499 passed in 31.2s\n", "run_tests.py": script})
    raw = len((root / "log.txt").read_bytes())
    started = time.perf_counter()
    folded = lab.kerno(root, "run", "--", sys.executable, "run_tests.py")
    seen = len(folded)
    unfold = b"" if needle.encode() in folded else lab.kerno(root, "query", "invoice total drifted")
    seen += len(unfold)
    return {"name": "debug a noisy ~80 KB failing test log", "baseline_bytes": raw, "baseline_note": "whole output in context",
            "baseline2_bytes": native(raw) + len(needle) + 400, "baseline2_note": "harness preview, then one search of the saved file",
            "kerno_bytes": seen, "found": needle.encode() in folded + unfold, "refusals": 0, "ms": (time.perf_counter() - started) * 1000}


def scenario_symbol_impact(lab: Lab) -> dict:
    filler = "".join("\n\ndef helper_%d(value):\n    \"\"\"Helper %d.\"\"\"\n    return value + %d\n" % (i, i, i) for i in range(60))
    files = {"shop/__init__.py": "", "shop/price.py": "def total_price(items):\n    \"\"\"Sum in cents.\"\"\"\n    return sum(items)\n" + filler,
             "shop/cart.py": "from shop.price import total_price\n\n\ndef checkout(items):\n    return total_price(items)\n" + filler,
             "shop/api.py": "from shop.cart import checkout\n\n\ndef handle(request):\n    return checkout(request['items'])\n" + filler,
             "tests/test_cart.py": "from shop.cart import checkout\n\n\ndef test_checkout():\n    assert checkout([2, 3]) == 5\n"}
    files.update({"shop/other_%d.py" % i: filler for i in range(8)})
    root = lab.repo("sym", files)
    users = [rel for rel, text in files.items() if re.search(r"\b(total_price|checkout)\b", text)]
    grep = sum(len("%s:%d: %s\n" % (rel, n, line)) for rel, text in files.items() for n, line in enumerate(text.splitlines(), 1) if "total_price" in line or "checkout" in line)
    read_all = grep + sum(len(files[rel].encode()) for rel in users)
    started = time.perf_counter()
    out = lab.kerno(root, "sym", "total_price") + lab.kerno(root, "impact", "shop/price.py")
    window = sum(len(files[rel].split("\n\ndef helper_")[0].encode()) for rel in ("shop/price.py", "shop/cart.py"))
    return {"name": "find a symbol and what a change would break", "baseline_bytes": read_all, "baseline_note": "grep, then read every matching file",
            "baseline2_bytes": grep + window, "baseline2_note": "grep, then read only the matching functions",
            "kerno_bytes": len(out) + window, "found": b"tests/test_cart.py" in out and b"shop/cart.py" in out, "refusals": 0,
            "ms": (time.perf_counter() - started) * 1000}


def scenario_big_file(lab: Lab) -> dict:
    rows = ["RATE_%04d = %d  # tariff row %d of the generated table" % (i, i * 7, i) for i in range(900)]
    rows[640] = "SPECIAL_RATE_CODE = 'ZX-81'  # the one value the task needs"
    root = lab.repo("big", {"rates.py": "\n".join(rows) + "\n"})
    raw = len((root / "rates.py").read_bytes())
    grep = len("rates.py:641: %s\n" % rows[640])
    started = time.perf_counter()
    refusal = len("Kerno shield: rates.py is large; use `kerno query --file rates.py \"<term>\"` instead of reading it whole.")
    out = lab.kerno(root, "query", "--file", "rates.py", "SPECIAL_RATE_CODE")
    return {"name": "find one value in a ~50 KB file", "baseline_bytes": raw, "baseline_note": "read the whole file",
            "baseline2_bytes": grep, "baseline2_note": "plain grep for the name (a careful model needs no tool for this)",
            "kerno_bytes": len(out) + refusal, "found": b"ZX-81" in out, "refusals": 1, "ms": (time.perf_counter() - started) * 1000}


def measure() -> dict:
    base = Path(os.path.realpath(tempfile.mkdtemp(prefix="kerno_ab_")))
    try:
        lab = Lab(base)
        rows = [scenario_noisy_log(lab), scenario_symbol_impact(lab), scenario_big_file(lab)]
    finally:
        for current, _dirs, names in os.walk(base):
            for name in names:
                try:
                    os.chmod(os.path.join(current, name), 0o600)
                except OSError:
                    continue
        shutil.rmtree(base, ignore_errors=True)
    tax = boot_tax()
    for row in rows:
        row["baseline_tokens"], row["baseline2_tokens"], row["kerno_tokens"] = tokens(row["baseline_bytes"]), tokens(row["baseline2_bytes"]), tokens(row["kerno_bytes"])
    totals = {k: sum(r[k] for r in rows) for k in ("baseline_tokens", "baseline2_tokens", "kerno_tokens")}
    return {"scenarios": rows, "boot_tax_tokens": tokens(tax), "totals": totals,
            "net_vs_naive": totals["baseline_tokens"] - totals["kerno_tokens"] - tokens(tax),
            "net_vs_careful": totals["baseline2_tokens"] - totals["kerno_tokens"] - tokens(tax)}


def markdown(report: dict) -> str:
    lines = ["| Scenario | Without Kerno (naive) | Without Kerno (careful) | With Kerno | refusals | answer found |", "|---|---:|---:|---:|---:|:---:|"]
    for r in report["scenarios"]:
        lines.append("| %s | %d | %d | %d | %d | %s |" % (r["name"], r["baseline_tokens"], r["baseline2_tokens"], r["kerno_tokens"], r["refusals"], "yes" if r["found"] else "NO"))
    t = report["totals"]
    lines.append("| **total** | **%d** | **%d** | **%d** | | |" % (t["baseline_tokens"], t["baseline2_tokens"], t["kerno_tokens"]))
    lines += ["", "Kerno's fixed cost per new chat: about %d tokens (command descriptions)." % report["boot_tax_tokens"],
              "Net saving over the three tasks after that cost: **%+d tokens against the naive way, %+d against the careful way** (estimates, bytes/4)." % (
                  report["net_vs_naive"], report["net_vs_careful"]), ""]
    lines += ["Careful baselines: " + "; ".join("%s: %s" % (r["name"], r["baseline2_note"]) for r in report["scenarios"]) + "."]
    return "\n".join(lines)


LIVE_CAP_USD = 0.20


def _tasks() -> list:
    """(name, files, prompt, check script). Each check exits 0 only when the task was really done."""
    noisy = ["tests/test_mod_%03d.py::test_case_%02d PASSED [%2d%%]" % (i % 150, i % 50, i % 100) for i in range(1100)]
    log_runner = ("import sys\nfrom billing import total\nfor line in open('noise.txt', encoding='utf-8'):\n    sys.stdout.write(line)\n"
                  "got = total([10, 20])\nif got != 30:\n    print('E       AssertionError: total([10, 20]) returned %s, expected 30' % got)\n    sys.exit(1)\nprint('ok')\n")
    log = {"noise.txt": "\n".join(noisy) + "\n", "run_tests.py": log_runner, "billing.py": "def total(items):\n    return sum(items) - 1\n"}
    callers = {"pkg/__init__.py": "", "pkg/price.py": "def price(amount):\n    return round(amount * 1.2, 2)\n"}
    callers.update({"pkg/user_%02d.py" % i: "from pkg.price import price\n\n\ndef run_%02d():\n    return price(%d)\n" % (i, 10 + i) for i in range(12)})
    signature_check = ("import importlib, inspect\nfrom pkg.price import price\nassert 'rate' in inspect.signature(price).parameters\n"
                       "assert inspect.signature(price).parameters['rate'].default is inspect.Parameter.empty\n"
                       "for i in range(12):\n    assert getattr(importlib.import_module('pkg.user_%02d' % i), 'run_%02d' % i)() == round((10 + i) * 1.2, 2)\n")
    rules = []
    for i in range(620):
        rules.append("def rule_%03d(order):\n    return order.get('field_%03d', 0) + %d\n" % (i, i, i))
    rules[431] = "def shipping_fee(order):\n    # free shipping from 500 and above\n    return 0 if order['total'] > 500 else 39\n"
    big = {"rules.py": "\n".join(rules) + "\n"}
    return [
        ("1 find a bug in a noisy 60 KB log", log, "Run `python run_tests.py`, find the real bug and fix it in the source. Keep the answer to one line.",
         "from billing import total\nassert total([10, 20]) == 30\nassert total([1]) == 1\n"),
        ("2 change a signature with 12 callers", callers,
         "Change pkg/price.py so that price takes a required second parameter `rate` (price(amount, rate) returns round(amount * rate, 2)) and update every caller to pass 1.2. One line answer.",
         signature_check),
        ("3 one-line fix in a 55 KB file", big, "In rules.py shipping must be free from 500 AND ABOVE (a total of exactly 500 pays nothing). Fix it. One line answer.",
         "from rules import shipping_fee\nassert shipping_fee({'total': 500}) == 0\nassert shipping_fee({'total': 499}) == 39\nassert shipping_fee({'total': 501}) == 0\n"),
    ]


def live_haiku(report_path: str = "") -> int:
    """Three real tasks, each without and with Kerno, with a real model. Spends money (hard cap); never run by tests."""
    base = Path(os.path.realpath(tempfile.mkdtemp(prefix="kerno_live_ab_")))
    lab = Lab(base)
    spent, rows = 0.0, []
    try:
        for number, (name, files, prompt, check) in enumerate(_tasks(), 1):
            for arm in ("A without", "B with"):
                if spent >= LIVE_CAP_USD:
                    print("cost cap %.2f USD reached: remaining runs skipped" % LIVE_CAP_USD)
                    break
                root = lab.repo("t%d_%s" % (number, arm[0]), dict(files, **{".gitignore": ".claude/\n__pycache__/\n"}))
                environ = dict(os.environ, KERNO_HOME=str(base / ("home_%d%s" % (number, arm[0]))))
                if arm.startswith("B"):
                    subprocess.run([sys.executable, CLI, "install", "--scope", "project", "--target", str(root)], cwd=root, env=environ, check=True, capture_output=True, timeout=120)
                else:
                    environ["KERNO_DISABLED"] = "1"
                started = time.perf_counter()
                done = subprocess.run(["claude", "-p", prompt, "--model", "haiku", "--permission-mode", "auto", "--setting-sources", "project", "--output-format", "json",
                                       "--max-turns", "30"], cwd=root, env=environ, capture_output=True, timeout=420, stdin=subprocess.DEVNULL)
                seconds = time.perf_counter() - started
                try:
                    data = json.loads(done.stdout.decode("utf-8", errors="replace"))
                except ValueError:
                    data = {}
                usage = data.get("usage") or {}
                (base / "check.py").write_text(check, encoding="utf-8")
                verdict = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, '.'); exec(open(r'%s', encoding='utf-8').read())" % (base / "check.py")],
                                         cwd=root, capture_output=True, timeout=60).returncode
                usd = float(data.get("total_cost_usd") or 0.0)
                spent += usd
                row = {"task": name, "arm": arm, "input": usage.get("input_tokens", 0), "cache_read": usage.get("cache_read_input_tokens", 0),
                       "cache_write": usage.get("cache_creation_input_tokens", 0), "output": usage.get("output_tokens", 0), "turns": data.get("num_turns", 0),
                       "seconds": round(seconds, 1), "usd": round(usd, 5), "passed": verdict == 0}
                rows.append(row)
                print("%-36s %-9s in=%-6d cache_read=%-7d cache_write=%-6d out=%-5d turns=%-3d %6.1fs usd=%.5f %s" % (
                    name, arm, row["input"], row["cache_read"], row["cache_write"], row["output"], row["turns"], row["seconds"], row["usd"], "PASS" if row["passed"] else "FAIL"), flush=True)
    finally:
        shutil.rmtree(base, ignore_errors=True)
    print("total spent: $%.4f (cap $%.2f)" % (spent, LIVE_CAP_USD))
    if report_path:
        Path(report_path).write_text(json.dumps({"rows": rows, "usd": spent}, indent=2), encoding="utf-8")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", default="")
    parser.add_argument("--markdown", default="")
    parser.add_argument("--live-haiku", action="store_true", help="spend real money on one with/without comparison")
    ns = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    if ns.live_haiku:
        return live_haiku(ns.json)
    report = measure()
    print(markdown(report))
    if ns.json:
        Path(ns.json).write_text(json.dumps(report, indent=2), encoding="utf-8")
    if ns.markdown:
        Path(ns.markdown).write_text(markdown(report) + "\n", encoding="utf-8")
    return 0 if all(r["found"] for r in report["scenarios"]) else 1


if __name__ == "__main__":
    sys.exit(main())
