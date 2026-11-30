import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.dirname(__file__))

from kerno import db, project  # noqa: E402
from kerno.hooks import post_tool  # noqa: E402
from kerno.instincts import engine  # noqa: E402
from kerno.memory import capsule  # noqa: E402
from kerno.runner import executor, store  # noqa: E402
from kerno.verify import pipeline, scanner  # noqa: E402

ENTRY = os.path.join(ROOT, "bin", "kerno_hook.py")
CLI = os.path.join(ROOT, "bin", "kerno_cli.py")
FAKE_SK = "sk-" + "a1B2c3D4" * 4
FAKE_GH = "ghp_" + "Ab12" * 8


def git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t.invalid", *args], cwd=cwd, check=True, capture_output=True, timeout=60)


def make_repo(parent, name, files=None):
    path = os.path.join(parent, name)
    os.makedirs(path)
    git(path, "init", "-q", "-b", "main")
    for rel, text in (files or {"README.md": "hello\n"}).items():
        full = os.path.join(path, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as fh:
            fh.write(text)
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "init")
    return path


class Env(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = os.path.realpath(self._tmp.name)
        self.home = os.path.join(self.tmp, "home")
        self._old = os.environ.get("KERNO_HOME")
        os.environ["KERNO_HOME"] = self.home
        project._CACHE.clear()
        self.user_home = os.path.join(self.tmp, "user_home")        # subprocesses must not read the real ~/.claude of whoever runs the tests
        os.makedirs(self.user_home)

    def environ(self):
        return dict(os.environ, KERNO_HOME=self.home, HOME=self.user_home, USERPROFILE=self.user_home)

    def tearDown(self):
        if self._old is None:
            os.environ.pop("KERNO_HOME", None)
        else:
            os.environ["KERNO_HOME"] = self._old
        project._CACHE.clear()
        self._tmp.cleanup()

    def hook(self, event, payload, cwd=None):
        return subprocess.run([sys.executable, "-I", "-S", ENTRY, event], input=json.dumps(payload).encode("utf-8"), capture_output=True,
                              env=self.environ(), cwd=cwd or self.tmp, timeout=60)

    def kerno(self, *args, cwd=None):
        return subprocess.run([sys.executable, "-I", "-S", CLI, *args], capture_output=True, env=self.environ(), cwd=cwd or self.tmp, timeout=300)


class InstinctEvidenceTest(Env):
    def gate_repo(self, name="alpha"):
        return make_repo(self.tmp, name, {"gate.py": "import sys\nsys.exit(1)\n"})

    def run_gate(self, repo, ok):
        with open(os.path.join(repo, "gate.py"), "w") as fh:
            fh.write("print('ok')\n" if ok else "import sys\nprint('AssertionError: gate failed')\nsys.exit(1)\n")
        return executor.run_recorded([sys.executable, "gate.py"], cwd=repo)

    def test_fail_then_pass_of_the_same_command_makes_exactly_one_candidate(self):
        repo = self.gate_repo()
        self.assertEqual(self.run_gate(repo, ok=False).code, 1)
        self.assertEqual(engine.list_rules(project.resolve(repo).repo_id), [])                      # a failure alone proves nothing
        self.assertEqual(self.run_gate(repo, ok=True).code, 0)
        rules = engine.list_rules(project.resolve(repo).repo_id)
        self.assertEqual(len(rules), 1)
        self.assertEqual(rules[0]["status"], "candidate")
        self.assertIn("gate.py", rules[0]["rule"])
        self.assertLessEqual(len(rules[0]["rule"]), engine.MAX_RULE)
        self.run_gate(repo, ok=False)
        self.run_gate(repo, ok=True)                                                           # a second fail->pass pair is more evidence, not a duplicate rule
        rules = engine.list_rules(project.resolve(repo).repo_id)
        self.assertEqual((len(rules), rules[0]["evidence"]), (1, 2))
        conn = sqlite3.connect(os.path.join(self.home, "kerno.sqlite"))
        try:
            summary = conn.execute("SELECT summary FROM instinct_evidence ORDER BY id LIMIT 1").fetchone()[0]
        finally:
            conn.close()
        self.assertIn("first error: AssertionError: gate failed", summary)

    def test_no_invented_candidates(self):
        repo = self.gate_repo()
        self.run_gate(repo, ok=True)
        self.run_gate(repo, ok=True)                                                           # pass, pass
        self.assertEqual(engine.list_rules(project.resolve(repo).repo_id), [])
        # a hook-path run has no exit code: it can never be the 'fail' half
        store.save_run("%s gate.py" % sys.executable, None, "x", 1, "generic", source="hook", cwd=repo, command_norm=engine.norm_command("%s gate.py" % sys.executable))
        self.run_gate(repo, ok=True)
        self.assertEqual(engine.list_rules(project.resolve(repo).repo_id), [])
        # 'command not found' and trivial commands are not 'a fix made it pass'
        executor.run_recorded(["kerno-no-such-binary-xyz"], cwd=repo)
        for name in ("echo", "ls"):
            executor.run_recorded([sys.executable, "-c", "print(1)"], cwd=repo)
        self.assertEqual(engine.list_rules(project.resolve(repo).repo_id), [])
        # same command, but the pass happens in ANOTHER project
        other = make_repo(self.tmp, "beta", {"gate.py": "print('ok')\n"})
        self.run_gate(repo, ok=False)
        executor.run_recorded([sys.executable, "gate.py"], cwd=other)
        self.assertEqual(engine.list_rules(project.resolve(other).repo_id), [])

    def test_lifecycle_candidate_never_reaches_a_session_approved_reaches_only_its_project(self):
        repo, other = self.gate_repo("alpha"), make_repo(self.tmp, "beta")
        self.run_gate(repo, ok=False)
        self.run_gate(repo, ok=True)
        pid = project.resolve(repo).repo_id
        rule_id = engine.list_rules(pid)[0]["id"]

        def start(source, cwd):
            return self.hook("session-start", {"source": source, "cwd": cwd, "session_id": "s"}).stdout.decode("utf-8")
        self.assertEqual(start("startup", repo), "")                                          # candidate: invisible to the model
        engine.set_status(rule_id, "approved", pid)
        out = start("startup", repo)
        self.assertIn("[kerno instincts]", out)
        self.assertIn("gate.py", out)
        self.assertIn("[kerno instincts]", start("fork", repo))
        self.assertEqual(start("clear", repo), "")                                            # a clean slate stays clean
        self.assertEqual(start("resume", repo), "")                                           # the resumed conversation already has its rules
        self.assertEqual(start("startup", other), "")                                         # another project: nothing
        git(repo, "checkout", "-q", "-b", "side")
        self.assertIn("[kerno instincts]", start("startup", repo))                            # another branch of the SAME repository keeps the approved rules
        git(repo, "checkout", "-q", "main")
        self.hook("pre-compact", {"trigger": "auto", "cwd": repo})
        compact = start("compact", repo)
        self.assertIn("[kerno snapshot]", compact)
        self.assertIn("[kerno instincts]", compact)

    def test_promotion_gate_needs_two_projects_or_force(self):
        a, b, c = (make_repo(self.tmp, n) for n in ("alpha", "beta", "gamma"))
        ida, idb, idc = (project.resolve(p).repo_id for p in (a, b, c))
        rule = "Run the linter before every commit in a shared style."
        made = engine.add(rule, "linter caught a style error once", ida)
        with self.assertRaises(engine.InstinctError) as caught:
            engine.promote(made["id"], ida)
        self.assertIn("2+", str(caught.exception))
        engine.add(rule, "same rule, other project, same lesson", idb)                         # evidence from a 2nd project attaches to the same rule
        self.assertEqual(engine.list_rules(idb)[0]["id"], made["id"])                         # ... which that project can now see
        self.assertEqual(engine.list_rules(idc), [])                                          # a third project still cannot
        with self.assertRaises(engine.InstinctError):
            engine.promote(made["id"], idc)
        with self.assertRaises(engine.InstinctError) as low:                                  # two projects but only 0.45 + 0.15 = 0.60: not yet trusted enough
            engine.promote(made["id"], idb)
        self.assertIn("0.80", str(low.exception))
        engine.set_status(made["id"], "approved", idb)                                        # a human approval sets 0.85
        self.assertEqual(engine.promote(made["id"], idb)["projects"], 2)
        self.assertEqual(engine.approved_rules(idc), [rule])                                  # global + approved: every project, including c
        forced = engine.add("Never trust a rule nobody confirmed.", "manual note", ida)
        self.assertEqual(engine.promote(forced["id"], ida, force=True)["scope"], "global")

    def test_caps_on_rules_export_and_the_whole_session_start_text(self):
        repo = make_repo(self.tmp, "alpha")
        pid = project.resolve(repo).repo_id
        for i in range(15):
            engine.add("Rule number %02d: %s" % (i, "keep the build green and tell the user about every failing gate " * 2)[:155], "e%d" % i, pid, approve=True)
        self.assertLessEqual(len(engine.approved_rules(pid)), 10)
        self.assertLessEqual(len(engine.render_session(engine.approved_rules(pid))), 1200)
        text, skipped = engine.export_rules(pid, "project")
        self.assertLessEqual(len(text.splitlines()), 10)
        self.assertLessEqual(len(text), 1200)
        self.assertGreaterEqual(skipped, 5)
        with open(os.path.join(repo, "dirty.txt"), "w") as fh:                                  # a fat capsule must not push the total past the ceiling
            fh.write("x")
        for n in range(30):
            with open(os.path.join(repo, "file_with_a_quite_long_name_%02d.txt" % n), "w") as fh:
                fh.write("x")
        self.hook("session-end", {"reason": "other", "cwd": repo, "session_id": "s"})
        out = self.hook("session-start", {"source": "startup", "cwd": repo, "session_id": "s"}).stdout.decode("utf-8")
        self.assertIn("[kerno memory]", out)
        self.assertIn("[kerno instincts]", out)
        self.assertLessEqual(len(out), capsule.START_CAP)

    def test_secrets_and_paths_are_cleaned_and_code_is_refused(self):
        pid = project.resolve(make_repo(self.tmp, "alpha")).repo_id
        made = engine.add("Use token %s only through the vault, never edit D:\\work\\proj\\a.py or /home/alice/x.py directly." % FAKE_GH,
                          "found %s in a log under /root/.cache/app" % FAKE_SK, pid, approve=True)
        conn = sqlite3.connect(os.path.join(self.home, "kerno.sqlite"))
        try:
            stored = " ".join(str(v) for row in conn.execute("SELECT rule_text FROM instincts UNION ALL SELECT summary FROM instinct_evidence") for v in row)
        finally:
            conn.close()
        for secret in (FAKE_GH, FAKE_SK):
            self.assertNotIn(secret, stored)
        self.assertIn("***REDACTED***", stored)
        exported, _ = engine.export_rules(pid)
        for fragment in ("C:\\Users", "bob", "/home/alice", "alice"):
            self.assertNotIn(fragment, exported)
        self.assertIn("<path>", exported)
        for bad in ("```python\nprint(1)\n```", "line one\nline two", "x" * 161, "   "):
            with self.assertRaises(engine.InstinctError):
                engine.add(bad, "evidence", pid)
        with self.assertRaises(engine.InstinctError):
            engine.add("A fine rule.", "   ", pid)                                           # evidence is mandatory
        conn = db.connect()
        conn.execute("INSERT INTO instincts(scope, rule_text, status, confidence_count, created_at, updated_at, confidence, last_active_at) VALUES (?,?,?,?,?,?,0.85,?)",
                     (pid, "has a ``` fence", "approved", 1, time.time(), time.time(), time.time()))
        conn.close()
        self.assertEqual(engine.export_rules(pid)[1], 1)                                      # a code-bearing rule is skipped from exports
        self.assertIsNone(engine.clean_for_export("has a ``` fence"))
        self.assertEqual(made["status"], "approved")

    def test_rejected_rules_are_not_re_proposed_and_cli_round_trip(self):
        repo = make_repo(self.tmp, "alpha")
        add = self.kerno("instinct", "add", "--rule", "Always read the failing test first.", "--evidence", "seen twice", "--approve", cwd=repo)
        self.assertEqual(add.returncode, 0, add.stderr)
        listed = self.kerno("instinct", "list", cwd=repo).stdout.decode("utf-8")
        self.assertIn("[approved]", listed)
        self.assertIn("Always read the failing test first.", self.kerno("instinct", "export", cwd=repo).stdout.decode("utf-8"))
        number = listed.split("#", 1)[1].split(" ", 1)[0]
        self.assertEqual(self.kerno("instinct", "reject", number, cwd=repo).returncode, 0)
        again = self.kerno("instinct", "add", "--rule", "Always read the failing test first.", "--evidence", "again", cwd=repo)
        self.assertEqual(again.returncode, 1)
        self.assertIn("rejected", again.stderr.decode("utf-8"))
        self.assertIn("no approved rules", self.kerno("instinct", "export", cwd=repo).stdout.decode("utf-8"))
        self.assertEqual(self.kerno("instinct", "promote", number, cwd=repo).returncode, 1)
        other = make_repo(self.tmp, "beta")
        self.assertEqual(self.kerno("instinct", "list", "--status", "all", cwd=other).stdout.decode("utf-8").strip(), "no instincts")
        self.assertIn("Always read", self.kerno("instinct", "list", "--status", "all", "--all-projects", cwd=other).stdout.decode("utf-8"))


GOOD_PROJECT = {
    "pyproject.toml": "[project]\nname = 'demo'\nversion = '0.1'\n",
    "demo/__init__.py": "def add(a, b):\n    return a + b\n",
    "tests/test_demo.py": "import unittest\n\nfrom demo import add\n\n\nclass T(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(add(1, 2), 3)\n\n\nif __name__ == '__main__':\n    unittest.main()\n",
}


class VerifyTest(Env):
    def setUp(self):
        super().setUp()
        # hermetic: the result must not depend on whether this machine has ruff, mypy, eslint or pytest installed
        real_which, real_module = pipeline._which, pipeline._have_module
        patches = [mock.patch.object(pipeline, "_which", lambda name: None if name in ("ruff", "mypy", "eslint", "tsc") else real_which(name)),
                   mock.patch.object(pipeline, "_have_module", lambda name: False if name in ("ruff", "mypy", "pytest") else real_module(name))]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def project_with(self, extra=None, name="proj"):
        files = dict(GOOD_PROJECT)
        files.update(extra or {})
        return make_repo(self.tmp, name, files)

    def statuses(self, result):
        return {p.name: p.status for p in result["phases"]}

    def test_clean_project_passes_and_missing_tools_are_an_honest_skip(self):
        root = self.project_with()
        with mock.patch.object(pipeline, "_which", return_value=None), mock.patch.object(pipeline, "_have_module", return_value=False):
            result = pipeline.run(root)
        status = self.statuses(result)
        self.assertEqual(result["verdict"], "PASS")
        self.assertEqual((status["lint"], status["types"]), ("SKIP", "SKIP"))                  # never a silent PASS
        self.assertIn("not installed", next(p.detail for p in result["phases"] if p.name == "lint"))
        self.assertEqual((status["tests"], status["security"], status["diff"]), ("PASS", "PASS", "PASS"))
        self.assertIn("run #", next(p.detail for p in result["phases"] if p.name == "tests"))

    def test_each_dangerous_pattern_fails_the_gate_and_the_cli_exits_1(self):
        cases = {
            "bare except pass": "try:\n    pass\nexcept:\n    pass\n",
            "except Exception pass": "try:\n    x = 1\nexcept Exception:\n    pass\n",
            "eval": "value = eval(input())\n",
            "exec": "exec('x = 1')\n",
            "pickle": "import pickle\nobj = pickle.loads(b'')\n",
            "shell true": "import subprocess\nsubprocess.run('ls', shell=True)\n",
            "syntax": "def broken(:\n",
            "raw secret": "KEY = '%s'\n" % FAKE_SK,
            "github token": "# token %s\n" % FAKE_GH,
        }
        for name, source in cases.items():
            with self.subTest(name):
                root = self.project_with({"demo/bad.py": source}, name="p_" + name.replace(" ", "_"))
                result = pipeline.run(root)
                self.assertEqual(self.statuses(result)["security"], "FAIL", name)
                self.assertEqual(result["verdict"], "FAIL", name)
        root = self.project_with({"demo/bad.py": "value = eval('1')\n"}, name="cli_fail")
        run = self.kerno("verify", "--root", root)
        self.assertEqual(run.returncode, 1)
        self.assertIn("VERDICT: FAIL", run.stdout.decode("utf-8"))
        self.assertIn("eval-exec", run.stdout.decode("utf-8"))
        good = self.kerno("verify", "--root", self.project_with(name="cli_pass"), "--json")
        self.assertEqual(good.returncode, 0, good.stdout[-400:])
        parsed = json.loads(good.stdout.decode("utf-8"))
        self.assertEqual((parsed["verdict"], [p["phase"] for p in parsed["phases"]]), ("PASS", ["lint", "types", "tests", "security", "diff", "wiring", "hollow"]))

    def test_safe_lookalikes_are_not_flagged(self):
        source = ("import ast, subprocess\nx = ast.literal_eval('1')\ntext = 'eval(1) and exec(2) and shell=True'\n"
                  "subprocess.run(['ls'], shell=False, timeout=5)\ntry:\n    y = 1\nexcept OSError:\n    pass\n"
                  "z = eval('2')  # kerno: ignore (test fixture)\n")
        self.assertEqual([f.rule for f in scanner.scan_python("a.py", source)], [])

    def test_tracked_secret_files_fail_but_examples_do_not(self):
        root = self.project_with({".env.example": "KEY=\n"}, name="envs")
        self.assertEqual(self.statuses(pipeline.run(root))["security"], "PASS")
        with open(os.path.join(root, ".env"), "w") as fh:
            fh.write("A=1\n")
        git(root, "add", "-f", ".env")                                                        # staged
        result = pipeline.run(root)
        self.assertEqual(self.statuses(result)["security"], "FAIL")
        self.assertTrue(any(f["rule"] == "tracked-secret-file" for p in result["phases"] for f in p.findings))

    def test_innerhtml_is_a_visible_warning_not_a_failure_and_huge_files_are_flagged_not_run(self):
        root = self.project_with({"web/app.js": "el.innerHTML = userText;\n", "demo/big.py": "x = 1\n" + "# pad\n" * 60000}, name="warn")
        result = pipeline.run(root)
        self.assertEqual(self.statuses(result)["security"], "WARN")
        self.assertEqual(result["verdict"], "PASS")                                           # warnings never break the build
        rules = {f["rule"] for p in result["phases"] for f in p.findings}
        self.assertEqual(rules, {"innerhtml", "too-large"})

    def test_failing_tests_fail_the_gate_keep_the_real_exit_code_and_fail_then_pass_proposes_an_instinct(self):
        root = self.project_with({"tests/test_demo.py": GOOD_PROJECT["tests/test_demo.py"].replace("3)", "4)")}, name="red")
        red = pipeline.run(root)
        tests = next(p for p in red["phases"] if p.name == "tests")
        self.assertEqual((red["verdict"], tests.status), ("FAIL", "FAIL"))
        self.assertIn("exit 1", tests.detail)
        self.assertIn("--id", tests.detail)
        with open(os.path.join(root, "tests", "test_demo.py"), "w") as fh:
            fh.write(GOOD_PROJECT["tests/test_demo.py"])
        later = time.time() + 5                  # same size as the broken file: on a fast machine Python would otherwise run the stale .pyc
        os.utime(os.path.join(root, "tests", "test_demo.py"), (later, later))
        green = pipeline.run(root)
        self.assertEqual(green["verdict"], "PASS")
        rules = engine.list_rules(project.resolve(root).repo_id)
        self.assertEqual(len(rules), 1)                                                        # verify -> kerno run -> evidence: the loop is closed
        self.assertIn("unittest", rules[0]["rule"])

    def test_scope_limits_the_scan_and_reports_changes_outside_it(self):
        root = self.project_with({"other/bad.py": "value = eval('1')\n"}, name="scoped")
        self.assertEqual(self.statuses(pipeline.run(root, scope="demo"))["security"], "PASS")   # the bad file is outside the scope
        self.assertEqual(self.statuses(pipeline.run(root, scope="other"))["security"], "FAIL")
        with open(os.path.join(root, "demo", "__init__.py"), "a") as fh:
            fh.write("# edited inside\n")
        with open(os.path.join(root, "README.md"), "w") as fh:
            fh.write("edited outside\n")
        result = pipeline.run(root, scope="demo")
        diff = next(p for p in result["phases"] if p.name == "diff")
        self.assertEqual(diff.status, "WARN")
        self.assertIn("README.md", diff.detail)
        self.assertNotIn("demo/__init__.py", " ".join(f["file"] for f in diff.findings))
        self.assertEqual(result["verdict"], "PASS")

    def test_non_git_and_empty_projects_skip_honestly(self):
        plain = os.path.join(self.tmp, "plain")
        os.makedirs(plain)
        result = pipeline.run(plain)
        status = self.statuses(result)
        self.assertEqual((status["lint"], status["types"], status["tests"], status["diff"]), ("SKIP", "SKIP", "SKIP", "SKIP"))
        self.assertEqual(result["kind"], "generic")
        self.assertEqual(result["verdict"], "PASS")
        for marker, kind in (("package.json", "node"), ("go.mod", "go"), ("Cargo.toml", "rust"), ("requirements.txt", "python")):
            folder = os.path.join(self.tmp, "k_" + kind)
            os.makedirs(folder, exist_ok=True)
            open(os.path.join(folder, marker), "w").close()
            self.assertEqual(pipeline.detect_kind(folder), kind)


class ReadHookRegressionTest(Env):
    """Phase 4 rule: the Read/Edit tools' results must NEVER be rewritten (a truncated Read breaks the later Edit's exact match)."""

    SOURCE = "".join("def function_number_%d(value):\n    return value * %d  # a perfectly normal line of code\n\n" % (i, i) for i in range(400))

    def test_only_additional_context_may_ever_come_back_for_non_bash_tools(self):
        for tool, response in (("Read", {"type": "text", "file": {"filePath": "a.py", "content": self.SOURCE, "numLines": 1200}}),
                               ("Read", {"stdout": self.SOURCE}), ("Edit", {"stdout": self.SOURCE}), ("Write", {"stdout": self.SOURCE}),
                               ("Grep", {"stdout": self.SOURCE}), ("Glob", {"stdout": self.SOURCE}), ("NotebookEdit", {"stdout": self.SOURCE})):
            payload = {"hook_event_name": "PostToolUse", "session_id": "r", "tool_name": tool, "tool_input": {"file_path": "a.py"}, "tool_response": response}
            self.assertIsNone(post_tool._fold(payload), tool)
            out = self.hook("post-tool", payload).stdout
            self.assertNotIn(b"updatedToolOutput", out, tool)
            self.assertEqual(out, b"", tool)

    def test_pressure_nudge_on_a_read_does_not_touch_the_file_content(self):
        path = os.path.join(self.tmp, "t.jsonl")
        with open(path, "w") as fh:
            fh.write(json.dumps({"type": "assistant", "message": {"usage": {"input_tokens": 2, "cache_read_input_tokens": 170000, "output_tokens": 5}}}) + "\n")
        payload = {"hook_event_name": "PostToolUse", "session_id": "r2", "transcript_path": path, "tool_name": "Read", "tool_input": {"file_path": "a.py"},
                   "tool_response": {"type": "text", "file": {"content": self.SOURCE}}}
        output = json.loads(self.hook("post-tool", payload).stdout.decode("utf-8"))["hookSpecificOutput"]
        self.assertEqual(set(output), {"hookEventName", "additionalContext"})


if __name__ == "__main__":
    unittest.main()
