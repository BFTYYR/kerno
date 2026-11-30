"""v1.1.0: installable package, evidence freshness gate, static impact, impact-aware critique and dry runs, closed-loop rules, the demo."""

import json
import os
import subprocess
import sys
import time
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.dirname(__file__))

from kerno import db, evidence, installer, project  # noqa: E402
from kerno.instincts import engine  # noqa: E402
from kerno.llm import critique  # noqa: E402
from kerno.runner import executor  # noqa: E402
from kerno.symbols import impact  # noqa: E402
from kerno.verify import pipeline  # noqa: E402
from test_phase4_verify_and_instincts import CLI, Env, git, make_repo  # noqa: E402
from test_v040_llm_specialists import PNG, LLMEnv  # noqa: E402


def write(root, rel, text):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    return path


GOOD_TEST = "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_x(self):\n        self.assertEqual(1 + 1, 2)\n"


class PackagingTest(Env):
    def test_installed_package_works_from_outside_the_source_tree(self):
        import shutil
        import importlib.util
        try:
            import setuptools
        except ImportError:
            self.skipTest("setuptools is not installed: the CI step runs benchmarks/packaging_smoke.py")
        if importlib.util.find_spec("wheel") is None and int(setuptools.__version__.split(".")[0]) < 71:
            self.skipTest("old setuptools without the wheel package cannot build a wheel offline: the CI step installs both first")
        done = subprocess.run([sys.executable, os.path.join(ROOT, "benchmarks", "packaging_smoke.py")], capture_output=True, timeout=900, cwd=self.tmp)
        for leftover in ("build", os.path.join("src", "kerno.egg-info")):
            shutil.rmtree(os.path.join(ROOT, leftover), ignore_errors=True)
        self.assertEqual(done.returncode, 0, (done.stdout + done.stderr).decode("utf-8", errors="replace")[-3000:])
        self.assertIn(b"packaging smoke: OK", done.stdout)

    def test_assets_have_one_source_and_every_entry_form_is_recognised(self):
        found = []
        for current, dirs, files in os.walk(ROOT):
            dirs[:] = [d for d in dirs if d not in (".git", "build", "node_modules")]
            found += [os.path.relpath(os.path.join(current, f), ROOT).replace("\\", "/") for f in files if f.startswith("kerno-") and f.endswith(".md")]
        self.assertEqual(sorted(found), sorted("src/kerno/commands/" + n for n in installer.COMMAND_FILES))
        for command in ('"py" -I -S "/a/bin/kerno_hook.py" pre-tool', '"py" -I -S "C:\\x\\site-packages\\kerno\\hooks\\entry.py" pre-tool', '"py" -I -m kerno hook pre-tool'):
            self.assertTrue(installer.is_kerno({"command": command}), command)
        self.assertFalse(installer.is_kerno({"command": "python other/hooks/entry.py"}))
        entry = os.path.join(ROOT, "src", "kerno", "hooks", "entry.py")
        done = subprocess.run([sys.executable, "-I", "-S", entry, "pre-tool"], cwd=self.tmp, capture_output=True, timeout=60, env=self.environ(),
                              input=b'{"tool_name":"Bash","tool_input":{"command":"rm -rf /"}}')
        self.assertEqual(done.returncode, 2, done.stderr)

    def test_dry_run_writes_nothing_and_uninstall_clean_leaves_only_your_files(self):
        proj = os.path.join(self.tmp, "p")
        settings = write(proj, ".claude/settings.json", json.dumps({"model": "haiku", "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo mine"}]}]}}))
        write(proj, ".claude/commands/mine.md", "mine\n")
        before = open(settings, "rb").read()
        dry = self.kerno("install", "--dry-run", "--target", proj).stdout.decode()
        self.assertIn("would register PreToolUse", dry)
        self.assertIn("would write 20 new", dry)
        self.assertEqual(open(settings, "rb").read(), before)
        self.assertEqual(os.listdir(os.path.join(proj, ".claude", "commands")), ["mine.md"])
        self.kerno("install", "--target", proj)
        write(proj, ".claude/commands/kerno-old.md", "<!-- kerno-managed -->\n")
        local = write(proj, ".claude/settings.local.json", open(settings, encoding="utf-8").read())
        out = self.kerno("uninstall", "--clean", "--target", proj)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(os.listdir(os.path.join(proj, ".claude", "commands")), ["mine.md"])
        for path in (settings, local):
            data = json.load(open(path, encoding="utf-8"))
            self.assertEqual((data["model"], list(data["hooks"])), ("haiku", ["Stop"]))


class EvidenceGateTest(Env):
    def setUp(self):
        super().setUp()
        self.repo = make_repo(self.tmp, "r", {"app.py": "A = 1\n", "tests/test_a.py": GOOD_TEST, "pyproject.toml": "[project]\nname='r'\n", ".gitignore": "__pycache__/\n"})

    def commit(self, command='git commit -m "x"', profile="standard", **env):
        flags = ["--profile=strict"] if profile == "strict" else []
        entry = os.path.join(ROOT, "bin", "kerno_hook.py")
        environ = dict(self.environ(), **env)
        environ.pop("KERNO_PROFILE", None)
        if "KERNO_ALLOW_UNVERIFIED" not in env:
            environ.pop("KERNO_ALLOW_UNVERIFIED", None)
        return subprocess.run([sys.executable, "-I", "-S", entry, "pre-tool"] + flags, input=json.dumps({"tool_name": "Bash", "cwd": self.repo, "tool_input": {"command": command}}).encode(),
                              capture_output=True, env=environ, timeout=60)

    def edit(self):
        path = write(self.repo, "app.py", "A = 2\n")
        done = self.hook("post-tool", {"tool_name": "Edit", "cwd": self.repo, "tool_input": {"file_path": path}}, cwd=self.repo)
        self.assertEqual(done.returncode, 0)
        self.assertEqual(evidence.state(self.repo)["last_edited_files"], ["app.py"])

    def test_warns_in_standard_blocks_in_strict_and_clears_after_a_green_verify(self):
        self.assertEqual((self.commit().stdout, self.commit(profile="strict").returncode), (b"", 0))            # nothing changed: nothing to prove
        self.edit()
        standard = self.commit()
        self.assertEqual(standard.returncode, 0)
        out = json.loads(standard.stdout)["hookSpecificOutput"]
        self.assertIn("STALE_EVIDENCE", out["additionalContext"])
        self.assertNotIn("updatedInput", out)
        self.assertNotIn("permissionDecision", out)
        for command in ('git commit -am x', "gh pr create --fill", "git -C . commit -m x", "echo verify && git commit -m x", "kerno verify; git commit -m x"):
            blocked = self.commit(command, "strict")
            self.assertEqual(blocked.returncode, 2, command)
            self.assertIn(b"verify --changed", blocked.stderr)
        for command in ("git log --grep commit", 'echo "git commit"', "git commit-tree x", "kerno verify --changed && git commit -m x"):
            self.assertEqual(self.commit(command, "strict").returncode, 0, command)
        self.assertEqual(self.commit(profile="strict", KERNO_ALLOW_UNVERIFIED="1").returncode, 0)
        self.assertEqual(self.commit(profile="strict", KERNO_DISABLED="evidence_gate").returncode, 0)
        self.assertEqual(pipeline.run(self.repo)["verdict"], "PASS")
        self.assertEqual((self.commit().stdout, self.commit(profile="strict").returncode), (b"", 0))

    def test_edits_made_without_the_edit_tool_and_red_runs_are_caught(self):
        executor.run_recorded([sys.executable, "-m", "unittest", "discover", "-s", "tests"], cwd=self.repo)
        write(self.repo, "app.py", "A = 3\n")                                     # as a shell command or an editor would
        os.utime(os.path.join(self.repo, "app.py"), (time.time() + 30,) * 2)
        self.assertEqual(self.commit(profile="strict").returncode, 2)
        os.utime(os.path.join(self.repo, "app.py"), (time.time() - 30,) * 2)
        executor.run_recorded([sys.executable, "-c", "print('ok')"], cwd=self.repo)                             # proves nothing
        executor.run_recorded([sys.executable, "-m", "unittest", "discover", "-s", "tests"], cwd=self.repo)
        self.assertIsNone(evidence.stale(self.repo))
        write(self.repo, "tests/test_a.py", GOOD_TEST.replace("2)", "3)"))
        os.utime(os.path.join(self.repo, "tests", "test_a.py"), (time.time() - 30,) * 2)
        executor.run_recorded([sys.executable, "-m", "unittest", "discover", "-s", "tests"], cwd=self.repo)
        self.assertIsNone(evidence.state(self.repo)["last_green_verify_at"])      # a red run withdraws the proof
        self.assertEqual(self.commit(profile="strict").returncode, 2)

    def test_a_verify_that_checked_nothing_is_not_proof(self):
        self.edit()
        pipeline.run(self.repo, skip=("lint", "types", "tests", "security"))
        self.assertIsNone(evidence.state(self.repo)["last_green_verify_at"])


class ImpactTest(Env):
    FILES = {
        "pyproject.toml": "[project]\nname='x'\n",
        "src/shop/__init__.py": "", "src/shop/price.py": "def total_price(items):\n    return sum(items)\n",
        "src/shop/cart.py": "from shop.price import total_price\n\n\ndef checkout(i):\n    return total_price(i)\n",
        "src/shop/api.py": "from . import cart\n\n\ndef handle(r):\n    return cart.checkout(r)\n",
        "tests/test_cart.py": "from shop.cart import checkout\n", "tests/test_price.py": "import unittest\n",
        "web/util.ts": "export const fmt = (n: number) => n\n", "web/view.ts": "import { fmt } from './util'\nexport const v = fmt(1)\n",
        "web/page.js": "const v = require('./view')\n", "web/view.test.ts": "import { v } from './view'\n",
        "go.mod": "module example.test/m\n", "pkg/calc/calc.go": "package calc\n\nfunc Add() int { return 1 }\n", "pkg/calc/calc_test.go": "package calc\n",
        "cmd/app/main.go": 'package main\n\nimport (\n\t"fmt"\n\t"example.test/m/pkg/calc"\n)\n\nfunc main() { fmt.Println(calc.Add()) }\n',
        "native/src/lib.rs": "mod cache;\nmod server;\n", "native/src/cache.rs": "pub struct Cache;\n",
        "native/src/server.rs": "use crate::cache::Cache;\npub fn serve(c: Cache) {}\n",
    }

    def setUp(self):
        super().setUp()
        self.repo = make_repo(self.tmp, "poly", self.FILES)

    def radius(self, target, depth=2):
        report = impact.analyze([target], depth, cwd=self.repo)
        return {d["file"]: d["depth"] for d in report["blast_radius"]}, report

    def test_four_languages_second_degree_and_affected_tests(self):
        files, report = self.radius("src/shop/price.py")
        self.assertEqual(files, {"src/shop/cart.py": 1, "src/shop/api.py": 2, "tests/test_cart.py": 2})
        self.assertEqual(sorted(report["affected_tests"]), ["tests/test_cart.py", "tests/test_price.py"])
        self.assertTrue(any(r.startswith("src/shop/cart.py:") and "total_price" in r for r in self.radius("total_price")[1]["references"]))
        self.assertEqual(self.radius("src/shop/price.py", 1)[0], {"src/shop/cart.py": 1})
        files, report = self.radius("web/util.ts")
        self.assertEqual((files["web/view.ts"], files["web/page.js"], report["affected_tests"]), (1, 2, ["web/view.test.ts"]))
        files, report = self.radius("pkg/calc/calc.go")
        self.assertEqual(files["cmd/app/main.go"], 1)
        self.assertIn("pkg/calc/calc_test.go", report["affected_tests"])
        files, _ = self.radius("native/src/cache.rs")
        self.assertIn("native/src/server.rs", files)
        self.assertIn("native/src/lib.rs", files)

    def test_cache_follows_edits_and_the_cli(self):
        self.radius("src/shop/price.py")
        write(self.repo, "src/shop/other.py", "from shop.price import total_price\n")
        self.assertIn("src/shop/other.py", self.radius("src/shop/price.py")[0])
        os.remove(os.path.join(self.repo, "src", "shop", "other.py"))
        self.assertNotIn("src/shop/other.py", self.radius("src/shop/price.py")[0])
        out = self.kerno("impact", "src/shop/price.py", "--json", cwd=self.repo)
        self.assertEqual(json.loads(out.stdout)["targets"], ["src/shop/price.py"])
        self.assertEqual(self.kerno("impact", "no_such_symbol", cwd=self.repo).returncode, 1)
        write(self.repo, "src/shop/price.py", "def total_price(items):\n    return sum(items, 0)\n")
        result = pipeline.run_changed(self.repo, skip=("lint",))
        self.assertIn("tests/test_cart.py", result["affected_tests"])
        self.assertIn("run these first", next(p.detail for p in result["phases"] if p.name == "tests"))


class CritiqueAndDryRunTest(LLMEnv):
    def test_critique_carries_callers_and_dry_run_sends_nothing(self):
        self.write("src/billing.py", "from users import load_user\n\n\ndef bill(uid):\n    return load_user(uid)['id']\n")
        self.write("src/.env", "SECRET=never-sent-value-123\n")
        git(self.repo, "add", "src/billing.py")
        git(self.repo, "commit", "-q", "-m", "caller")
        self.write("src/users.py", "def load_user(user_id):\n    return None\n")
        finding = {"stage1_spec_compliance": {"verdict": "pass", "findings": []}, "stage2_code_security_races": {"verdict": "pass", "findings": []}}
        self.mock.reply = finding
        critique.run()
        body = json.loads(self.mock.requests[0])["messages"][1]["content"]
        self.assertIn("Callers and tests outside the diff", body)
        self.assertIn("src/billing.py", body)
        self.assertNotIn("never-sent-value", body)
        section = critique.callers(project.resolve().root, ["src/users.py"])
        self.assertLessEqual(len(section), critique.IMPACT_CAP)
        sent = len(self.mock.requests)
        rows = len(self.rows())
        shot = self.write("s.png", PNG)
        from kerno.instincts import engine as eng
        eng.add("seed rule for distill", "fail -> pass", project.resolve().repo_id, source="kerno_run", fail_run_id=1, pass_run_id=2)
        for env in ({}, {"KERNO_LLM_PROVIDER": "off", "DEEPSEEK_API_KEY": ""}):
            for args in (("scout", "load_user"), ("critique",), ("eye", shot), ("distill",)):
                done = self.cli(*args, "--dry-run", **env)
                self.assertEqual(done.returncode, 0, (args, env, done.stderr))
                self.assertIn(b"nothing was sent", done.stdout)
                self.assertIn(b"estimated $", done.stdout)
        self.assertEqual((len(self.mock.requests), len(self.rows())), (sent, rows))


class ClosedLoopTest(Env):
    def setUp(self):
        super().setUp()
        self.repo = make_repo(self.tmp, "r", {"app.py": "A = 1\n", "pyproject.toml": "[project]\nname='r'\n"})
        self.rid = project.resolve(self.repo).repo_id

    def rule(self):
        return engine.list_rules(self.rid, "all")[0]

    def column(self, name):
        conn = db.connect()
        try:
            return conn.execute("SELECT %s FROM instincts" % name).fetchone()[0]
        finally:
            conn.close()

    def test_verify_fail_then_pass_is_evidence_then_injection_and_recurrence_are_counted(self):
        write(self.repo, "app.py", "eval('1')\n")
        pipeline.run(self.repo, skip=("lint", "types", "tests"))
        self.assertEqual(engine.list_rules(self.rid, "all"), [])
        write(self.repo, "app.py", "A = 1\n")
        pipeline.run(self.repo, skip=("lint", "types", "tests"))
        self.assertEqual((self.rule()["status"], self.column("pattern_key")), ("candidate", "verify:security"))
        self.assertIn("[candidate]", self.kerno("instinct", "list", "--candidates", cwd=self.repo).stdout.decode())
        number = str(self.rule()["id"])
        self.assertEqual(self.kerno("instinct", "approve", number, cwd=self.repo).returncode, 0)
        self.assertGreaterEqual(self.rule()["confidence"], 0.75)
        self.hook("session-start", {"source": "startup", "cwd": self.repo}, cwd=self.repo)
        self.assertEqual(self.column("inject_count"), 1)
        write(self.repo, "app.py", "eval('2')\n")
        pipeline.run(self.repo, skip=("lint", "types", "tests"))
        self.assertEqual((self.column("recurrence_count"), self.rule()["status"], round(self.rule()["confidence"], 2)), (1, "approved", 0.65))
        self.assertEqual(engine.recurrence(self.rid, "verify:security"), 0)                    # once a day, not once per red run
        self.assertEqual(engine.recurrence(self.rid, "verify:security", now=time.time() + 90_000), 1)
        self.assertEqual((self.column("recurrence_count"), self.rule()["status"]), (2, "archived"))
        self.assertEqual(engine.approved_rules(self.rid), [])

    def test_reject_still_means_never_propose_again(self):
        engine.add("rule to refuse", "e", self.rid, source="kerno_run", fail_run_id=1, pass_run_id=2)
        self.kerno("instinct", "reject", str(self.rule()["id"]), cwd=self.repo)
        self.assertIsNone(engine.add("rule to refuse", "e2", self.rid, source="kerno_run", fail_run_id=3, pass_run_id=4))


class DemoTest(Env):
    def test_demo_reports_four_metrics_and_leaves_nothing_behind(self):
        temp = os.path.join(self.tmp, "t")
        os.makedirs(temp)
        done = subprocess.run([sys.executable, "-I", "-S", CLI, "demo"], capture_output=True, timeout=180, cwd=self.tmp,
                              env=dict(self.environ(), TMP=temp, TEMP=temp, TMPDIR=temp))
        out = done.stdout.decode("utf-8")
        self.assertEqual(done.returncode, 0, out + done.stderr.decode("utf-8"))
        for needle in ("1 output fold", "hidden line found again: yes", "2 map / sym / impact", "tests/test_cart.py", "3 evidence gate", "STALE_EVIDENCE",
                       "after a green run: fresh", "4 budget / doctor", "doctor: GREEN", "temporary folder removed: yes"):
            self.assertIn(needle, out)
        self.assertEqual(os.listdir(temp), [])
        self.assertFalse(os.path.exists(os.path.join(self.home, "kerno.sqlite")))               # your Kerno data is not touched


if __name__ == "__main__":
    unittest.main()
