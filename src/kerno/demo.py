"""``kerno demo``: four real measurements on a throw-away project in a few seconds. No API key, no network; your settings and data are not touched.

Everything runs against a temporary ``KERNO_HOME`` and a temporary user folder, and both are deleted afterwards. The noisy log is synthetic.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time

FILES = {
    "pyproject.toml": "[project]\nname = 'shop'\n",
    "shop/__init__.py": "",
    "shop/price.py": "def total_price(items):\n    \"\"\"Sum of the item prices.\"\"\"\n    return sum(items)\n",
    "shop/cart.py": "from shop.price import total_price\n\n\ndef checkout(items):\n    return total_price(items)\n",
    "shop/api.py": "from shop.cart import checkout\n\n\ndef handle(request):\n    return checkout(request['items'])\n",
    "tests/test_cart.py": "from shop.cart import checkout\n\n\ndef test_checkout():\n    assert checkout([2, 3]) == 5\n",
}
NEEDLE = "AssertionError: cart total drifted by one cent"


def _remove(folder: str) -> bool:
    """Delete the temporary folder; git marks its objects read-only, which stops a plain rmtree on Windows."""
    for current, _dirs, files in os.walk(folder):
        for name in files:
            try:
                os.chmod(os.path.join(current, name), 0o600)
            except OSError:
                continue
    shutil.rmtree(folder, ignore_errors=True)
    return not os.path.exists(folder)


def _noise() -> str:
    lines = ["tests/test_module_%03d.py::test_case_%02d PASSED   [ %2d%%]" % (i % 120, i % 40, i % 100) for i in range(1100)]
    lines[611] = "E   " + NEEDLE
    lines.append("=================== 1 failed, 1098 passed in 12.31s ===================")
    return "\n".join(lines)


def _git(root, *args):
    from kerno import project
    return project.git(["-c", "user.name=demo", "-c", "user.email=demo@demo.invalid"] + list(args), root, timeout=20.0)


def measure(base: str) -> list:
    """(label, value, behaved) rows. Runs entirely inside ``base``."""
    from kerno import budget, doctor, evidence, project
    from kerno.runner import search, store, summarizers
    from kerno.symbols import impact, views
    root, user = os.path.join(base, "shop"), os.path.join(base, "user")
    os.makedirs(user)
    for rel, text in dict(FILES, **{"CLAUDE.md": "# shop\n" + "- keep prices in integer cents\n" * 20}).items():
        full = os.path.join(root, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as fh:
            fh.write(text)
    has_git = _git(root, "init", "-q", "-b", "main") is not None and _git(root, "add", "-A") is not None and _git(root, "commit", "-q", "-m", "demo") is not None
    project._CACHE.clear()
    rows = []

    raw = _noise()
    folded = summarizers.compress(raw, "pytest -q")
    run_id = store.save_run("pytest -q", 1, raw, len(folded.text), folded.kind, cwd=root)
    found = search.query("cart total drifted", run_id, project=project.resolve(root).repo_id)
    before, after = len(raw.encode("utf-8")), len(folded.text.encode("utf-8"))
    back = NEEDLE.split(": ")[1] in found
    rows.append(("1 output fold", "%d B -> %d B (%.1f%% smaller); hidden line found again: %s" % (
        before, after, 100.0 * (before - after) / before, "yes" if back else "NO"), back and after < before))

    started = time.perf_counter()
    views.build_map(cwd=root)
    mapped = time.perf_counter()
    views.find_symbols("total_price", cwd=root)
    found_at = time.perf_counter()
    report = impact.analyze(["shop/price.py"], cwd=root)
    done = time.perf_counter()
    rows.append(("2 map / sym / impact", "%.0f / %.0f / %.0f ms; changing price.py reaches %d file(s), test: %s" % (
        (mapped - started) * 1000, (found_at - mapped) * 1000, (done - found_at) * 1000, len(report["blast_radius"]), ", ".join(report["affected_tests"]) or "none"),
        len(report["blast_radius"]) >= 2 and bool(report["affected_tests"])))

    if has_git:
        with open(os.path.join(root, "shop", "price.py"), "a", encoding="utf-8") as fh:
            fh.write("\nTAX = 0\n")
        evidence.record_edit(os.path.join(root, "shop", "price.py"), root)
        reason = evidence.stale(root)
        evidence.record_tests(root, "kerno run -- pytest -q")            # the whole suite: every test that reaches the edit is covered
        evidence.record_green(root, "kerno run -- pytest -q", time.time() + 1)
        fresh = evidence.stale(root) is None
        rows.append(("3 evidence gate", "%s; after a green run: %s" % ("STALE_EVIDENCE (%s)" % reason if reason else "NOT DETECTED", "fresh" if fresh else "STILL STALE"),
                     bool(reason) and fresh))
    else:
        rows.append(("3 evidence gate", "skipped: git is not available", True))

    spent = budget.run(root, 200_000, user)
    health = doctor.collect(root)
    rows.append(("4 budget / doctor", "passive boot ~%d tokens (%.1f%% of 200K); doctor: %s" % (spent["boot_tokens"], spent["share_pct"], health["verdict"]),
                 health["verdict"] == "GREEN"))
    return rows


def main(argv) -> int:
    import argparse
    from kerno import platform_io, project
    platform_io.setup_utf8()
    argparse.ArgumentParser(prog="kerno demo", description="four measurements on a temporary project").parse_args(argv)
    started = time.perf_counter()
    base = os.path.realpath(tempfile.mkdtemp(prefix="kerno_demo_"))
    names = ("KERNO_HOME", "HOME", "USERPROFILE")
    saved = {name: os.environ.get(name) for name in names}
    old_cwd = os.getcwd()
    try:
        os.environ.update(KERNO_HOME=os.path.join(base, "home"), HOME=os.path.join(base, "user"), USERPROFILE=os.path.join(base, "user"))
        project._CACHE.clear()
        rows = measure(base)
    finally:
        os.chdir(old_cwd)
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        project._CACHE.clear()
        removed = _remove(base)
    print("kerno demo | temporary project, synthetic log, no network\n")
    for label, value, _ok in rows:
        print("  %-22s %s" % (label, value))
    print("\n  done in %.1f s; temporary folder removed: %s" % (time.perf_counter() - started, "yes" if removed else "NO (" + base + ")"))
    bad = not all(ok for _label, _value, ok in rows) or not removed
    if bad:
        print("kerno demo: a check did not behave as expected", file=sys.stderr)
    return 1 if bad else 0
