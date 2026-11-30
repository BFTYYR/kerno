"""``kerno doctor --selftest``: does each core mechanism really act on this machine, right now? Temporary data only; nothing is sent anywhere."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time


def _checks(base: str):
    from kerno import evidence, gate, project
    from kerno.llm import client, policy
    from kerno.runner import search, store, summarizers
    from kerno.shield import redactor

    secret = "sk-" + "selftest" * 4
    yield "redactor", secret not in redactor.redact("token " + secret)

    repo = os.path.join(base, "repo")
    os.makedirs(repo)
    with open(os.path.join(repo, "app.py"), "w", encoding="utf-8") as fh:
        fh.write("def f():\n    return 1\n")
    with open(os.path.join(repo, "test_app.py"), "w", encoding="utf-8") as fh:
        fh.write("import app\n")
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "x"]):
        project.git(["-c", "user.name=s", "-c", "user.email=s@s.invalid"] + args, repo, timeout=15.0)
    project._CACHE.clear()

    raw = "\n".join("line %d ok" % i for i in range(600)) + "\nERROR selftest needle\n"
    folded = summarizers.compress(raw, "pytest")
    run_id = store.save_run("pytest", 1, raw, len(folded.text), folded.kind, cwd=repo)
    yield "fold and unfold", folded.compressed and "needle" in search.query("selftest needle", run_id, project=project.resolve(repo).repo_id)

    owner = project.resolve(repo)
    settings = client.Settings({"KERNO_LLM_PROVIDER": "deepseek", "DEEPSEEK_API_KEY": "selftest-key-never-sent"})
    denied = False
    old = os.getcwd()
    try:
        os.chdir(repo)
        client.check_repository(settings, "scout", "deepseek-flash")
    except client.RepoDenied:
        denied = True
    finally:
        os.chdir(old)
    yield "external LLM default deny", denied and not policy.get(owner.repo_id)["allowed"]

    evidence.record_edit(os.path.join(repo, "app.py"), repo)
    before = gate.verdict(repo)
    evidence.record_tests(repo, "pytest -k nothing")
    still = gate.verdict(repo)
    evidence.record_tests(repo, "pytest test_app.py")
    evidence.record_green(repo, "pytest test_app.py", time.time() + 1)
    yield "impact-linked evidence gate", bool(before and before[0] == "UNVERIFIED_IMPACT" and still and gate.verdict(repo) is None)

    entry = os.path.join(os.path.dirname(os.path.abspath(__file__)), "hooks", "entry.py")
    done = subprocess.run([sys.executable, "-I", "-S", entry, "pre-tool"], input=json.dumps({"tool_name": "Bash", "tool_input": {"command": "rm -rf /"}}).encode(),
                          capture_output=True, timeout=30, env=dict(os.environ))
    yield "hook entry point blocks", done.returncode == 2


def run() -> int:
    from kerno import project
    started = time.perf_counter()
    base = os.path.realpath(tempfile.mkdtemp(prefix="kerno_selftest_"))
    names = ("KERNO_HOME", "HOME", "USERPROFILE")
    saved = {n: os.environ.get(n) for n in names}
    failed = 0
    try:
        os.environ.update(KERNO_HOME=os.path.join(base, "home"), HOME=base, USERPROFILE=base)
        project._CACHE.clear()
        try:
            for label, good in _checks(base):
                failed += 0 if good else 1
                print("  %-4s %s" % ("ok" if good else "FAIL", label))
        except Exception as exc:
            failed += 1
            print("  FAIL self-test crashed: %s: %s" % (type(exc).__name__, str(exc)[:200]))
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        project._CACHE.clear()
        for current, _dirs, files in os.walk(base):
            for name in files:
                try:
                    os.chmod(os.path.join(current, name), 0o600)
                except OSError:
                    continue
        shutil.rmtree(base, ignore_errors=True)
    print("SELFTEST: %s (%.1f s)" % ("PASS" if not failed else "FAIL", time.perf_counter() - started))
    return 0 if not failed else 1
