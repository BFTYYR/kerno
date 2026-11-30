"""v1.4.0: automatic reference edges, declared rules, UNMAPPED_CHANGE, isolated parallel test runner, quiet router on long pastes. Hermetic."""

import json
import os
import subprocess
import sys
import time
import unittest
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.dirname(__file__))

from kerno import evidence, gate, project  # noqa: E402
from kerno.hooks import prompt_router  # noqa: E402
from kerno.runner import summarizers  # noqa: E402
from kerno.symbols import impact, refs  # noqa: E402
from kerno.verify import pipeline  # noqa: E402
from test_phase4_verify_and_instincts import Env, git, make_repo  # noqa: E402

SMOKE_TEST = ("import os\nimport subprocess\nimport sys\nimport unittest\n\nROOT = '.'\n\n\nclass T(unittest.TestCase):\n    def test_smoke(self):\n"
              "        self.assertEqual(subprocess.run([sys.executable, os.path.join(ROOT, 'tools', 'smoke_run.py')], timeout=60).returncode, 0)\n")
PAGE_TEST = "from pathlib import Path\nimport unittest\n\n\nclass T(unittest.TestCase):\n    def test_page(self):\n        self.assertTrue((Path('.') / 'templates' / 'cart_view.html').exists())\n"


def write(root, rel, text, age=None):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    if age is not None:
        os.utime(path, (time.time() + age,) * 2)
    return path


class Project(Env):
    def setUp(self):
        super().setUp()
        self.repo = make_repo(self.tmp, "r", {"tools/smoke_run.py": "print('ok')\n", "templates/cart_view.html": "<p/>\n", "templates/mail.txt.html": "x\n",
                                              "tests/__init__.py": "", "tests/test_smoke.py": SMOKE_TEST, "tests/test_page.py": PAGE_TEST,
                                              "lonely.py": "A = 1\n", "settings_prod.yml": "a: 1\n", "notes.md": "n\n", ".gitignore": "__pycache__/\n"})
        self.rid = project.resolve(self.repo).repo_id

    def reaching(self, rel):
        return impact.analyze([os.path.join(self.repo, rel)], cwd=self.repo)["affected_tests"]


class ReferenceLayerTest(Project):
    def test_a_subprocess_script_and_a_template_are_linked_without_any_configuration(self):
        self.assertEqual(self.reaching("tools/smoke_run.py"), ["tests/test_smoke.py"])
        self.assertEqual(self.reaching("templates/cart_view.html"), ["tests/test_page.py"])
        self.assertEqual(self.reaching("lonely.py"), [])

    def test_only_real_unambiguous_files_become_edges(self):
        files = {"a/x.json", "b/x.json", "c/only.sql", "app.py", "src/app.py"}
        by_name = refs.basenames(files)
        self.assertEqual(refs.resolve("t.py", "x.json", files, by_name), [])             # ambiguous
        self.assertEqual(refs.resolve("t.py", "a/x.json", files, by_name), ["a/x.json"])
        self.assertEqual(refs.resolve("t.py", "only.sql", files, by_name), ["c/only.sql"])
        self.assertEqual(refs.resolve("t.py", "ghost.sql", files, by_name), [])
        import ast
        found = refs.python_refs(ast.parse("p = os.path.join(R, 'a', 'x.json')\nq = Path(R) / 'c' / 'only.sql'\nr = 'free text about nothing'\n"))
        self.assertTrue({"a/x.json", "c/only.sql"} <= set(found))
        self.assertEqual(refs.text_refs("require('./x.json'); run 'tools/a.sh'"), ["./x.json", "tools/a.sh"])


class NoiseTest(Env):
    def test_a_reference_counts_for_one_hop_and_never_chains(self):
        repo = make_repo(self.tmp, "n", {"core.py": "A = 1\n", "registry.py": "MODULES = ['core.py']\n", "listing.py": "FILES = ['registry.py']\n",
                                         "user.py": "import registry\n", "tests/test_user.py": "import user\n", "tests/test_listing.py": "import listing\n"})
        report = impact.analyze([os.path.join(repo, "core.py")], cwd=repo)
        self.assertEqual(report["affected_tests"], ["tests/test_user.py"])            # registry names core; whoever names registry is not dragged in


class DeclaredLayerTest(Project):
    def test_glob_rules_link_documents_and_a_broken_file_only_warns(self):
        write(self.repo, ".kerno/impact.json", json.dumps({"rules": [{"watch": "templates/**/*.html", "tests": ["tests/test_sm*.py"]}, {"watch": "notes.md", "tests": ["tests/test_page.py"]}]}))
        self.assertEqual(self.reaching("templates/mail.txt.html"), ["tests/test_smoke.py"])
        self.assertEqual(self.reaching("notes.md"), ["tests/test_page.py"])
        write(self.repo, ".kerno/impact.json", "{ broken")
        report = impact.analyze([os.path.join(self.repo, "tools/smoke_run.py")], cwd=self.repo)
        self.assertEqual(report["affected_tests"], ["tests/test_smoke.py"])
        self.assertIn("ignored", report["warnings"][0])
        self.assertIn("warning: ", impact.render(report))


class UnmappedGateTest(Project):
    def hook(self, profile="strict"):
        environ = {k: v for k, v in self.environ().items() if k not in ("KERNO_PROFILE", "KERNO_ALLOW_UNVERIFIED")}
        return subprocess.run([sys.executable, "-I", "-S", os.path.join(ROOT, "bin", "kerno_hook.py"), "pre-tool"] + (["--profile=strict"] if profile == "strict" else []),
                              input=json.dumps({"tool_name": "Bash", "cwd": self.repo, "tool_input": {"command": "git commit -am x"}}).encode(), capture_output=True, env=environ, timeout=60)

    def test_a_change_no_test_reaches_is_never_silently_green(self):
        impact.refresh(self.rid, self.repo)                                          # a warm graph
        write(self.repo, "lonely.py", "A = 2\n", age=-30)
        evidence.record_green(self.repo, "pytest tests/test_page.py", time.time())     # something passed, but nothing that reaches it
        found = gate.verdict(self.repo)
        self.assertEqual(found[0], "UNMAPPED_CHANGE", found)
        self.assertIn("lonely.py", found[1])
        blocked = self.hook()
        self.assertEqual(blocked.returncode, 2, blocked.stdout)
        self.assertIn(b"UNMAPPED_CHANGE", blocked.stderr)
        warned = self.hook("standard")
        self.assertEqual(warned.returncode, 0)
        self.assertIn(b"UNMAPPED_CHANGE", warned.stdout)
        evidence.record_green(self.repo, "pytest -q", time.time())                    # the whole suite is proof enough
        self.assertEqual((gate.verdict(self.repo), self.hook().returncode), (None, 0))

    def test_documents_never_trigger_it_and_a_mapping_silences_it(self):
        impact.refresh(self.rid, self.repo)
        write(self.repo, "notes.md", "more\n")
        self.assertIsNone(gate.verdict(self.repo))
        git(self.repo, "checkout", "-q", "--", "notes.md")
        write(self.repo, "settings_prod.yml", "a: 2\n", age=-30)
        evidence.record_green(self.repo, "pytest tests/test_page.py", time.time())
        self.assertEqual(gate.verdict(self.repo)[0], "UNMAPPED_CHANGE")
        write(self.repo, ".kerno/impact.json", json.dumps({"rules": [{"watch": "*.yml", "tests": ["tests/test_page.py"]}]}))
        self.assertIsNone(gate.verdict(self.repo))


class ParallelRunnerTest(Env):
    def setUp(self):
        super().setUp()
        body = ("import os\nimport tempfile\nimport time\nimport unittest\n\n\nclass T(unittest.TestCase):\n    def test_isolated(self):\n"
                "        marker = os.path.join(tempfile.gettempdir(), 'same_name.lock')\n        fd = os.open(marker, os.O_CREAT | os.O_EXCL)\n"
                "        time.sleep(0.8)\n        os.close(fd)\n        os.remove(marker)\n        self.assertTrue(os.environ.get('KERNO_HOME', 'x'))\n")
        files = {"tests/__init__.py": "", "mod.py": "V = 1\n"}
        files.update({"tests/test_%d.py" % i: "import mod\n" + body for i in range(4)})
        self.repo = make_repo(self.tmp, "p", files)

    def phase(self):
        return pipeline.phase_affected_tests(self.repo, ["mod.py"])

    def test_workers_are_isolated_failures_are_reported_and_one_worker_is_available(self):
        with mock.patch.dict(os.environ, {"KERNO_VERIFY_WORKERS": ""}):              # hermetic: the outer run may force one worker
            good = self.phase()
        self.assertEqual(good.status, "PASS", good.detail)                            # the same lock file name in four workers: no collision
        self.assertIn("%d worker(s)" % min(4, os.cpu_count() or 1), good.detail)    # the contract; macOS CI runners have three CPUs
        self.assertIn("slowest:", good.detail)
        with mock.patch.dict(os.environ, {"KERNO_VERIFY_WORKERS": "1"}):
            self.assertIn("1 worker(s)", self.phase().detail)
        write(self.repo, "tests/test_2.py", "import mod\nimport unittest\n\n\nclass T(unittest.TestCase):\n    def test_x(self):\n        self.assertEqual(mod.V, 99)\n")
        bad = self.phase()
        self.assertEqual(bad.status, "FAIL")
        self.assertIn("tests/test_2.py (exit 1)", bad.detail)


class SlimOutputTest(unittest.TestCase):
    def test_passing_lines_become_a_count_and_nothing_else_is_lost(self):
        lines = ["tests/test_a.py::test_%03d PASSED [ 1%%]" % i for i in range(400)]
        lines[200:200] = ["tests/test_a.py::test_bad FAILED", "E       AssertionError: drift", "RATE = 4466"]
        body = summarizers.compress("\n".join(lines) + "\n", frame=False).text
        self.assertIn("[400 passing test lines skipped]", body)
        for kept in lines[200:203]:
            self.assertIn(kept, body)
        self.assertNotIn("test_007 PASSED", body)


class QuietRouterTest(unittest.TestCase):
    def test_a_long_pasted_spec_gets_no_hint(self):
        short = "servis yine hata veriyor, neden bulamıyorum"
        self.assertEqual(prompt_router.route(short)[0], "debug")
        self.assertIsNone(prompt_router.route(short + " ayrinti" * 400))
        self.assertIsNone(prompt_router.route('<pasted_content id="1">' + short + "</pasted_content>"))


if __name__ == "__main__":
    unittest.main()
