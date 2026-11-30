"""v1.2.0: default-deny external models, persisted import graph, impact-linked evidence, thin gate, router, self-test and A/B harness. Hermetic."""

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
sys.path.insert(0, os.path.join(ROOT, "benchmarks"))

from kerno import evidence, gate, hookconfig, project  # noqa: E402
from kerno.hooks import prompt_router  # noqa: E402
from kerno.llm import client, policy  # noqa: E402
from kerno.runner import executor  # noqa: E402
from kerno.shield import guard  # noqa: E402
from kerno.symbols import impact  # noqa: E402
from test_phase4_verify_and_instincts import Env, git, make_repo  # noqa: E402
from test_v040_llm_specialists import PNG, LLMEnv  # noqa: E402


def write(root, rel, text, age=None):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    if age is not None:
        os.utime(path, (time.time() + age,) * 2)
    return path


class PolicyTest(LLMEnv):
    def setUp(self):
        super().setUp()
        policy.put(project.resolve().repo_id, False)                     # the base class allows it; these tests start from "no"
        self.mock.reply = {"ok": 1}

    def test_default_is_deny_with_zero_requests_then_allow_then_deny(self):
        fresh = make_repo(self.tmp, "never-asked")
        self.assertEqual(policy.label(fresh), "DENIED_BY_DEFAULT")
        for provider, extra in (("deepseek", {}), ("openai", {"OPENAI_API_KEY": "k" * 20, "KERNO_LLM_MODEL": "m"}), ("openrouter", {"OPENROUTER_API_KEY": "k" * 20, "KERNO_LLM_MODEL": "m"})):
            with mock.patch.dict(os.environ, dict(extra, KERNO_LLM_PROVIDER=provider)):
                with self.assertRaises(client.RepoDenied) as caught:
                    client.chat("scout", "s", "c", "t")
                self.assertIn("kerno llm allow", str(caught.exception))
        for args in (("scout", "load_user"), ("critique",), ("distill",)):
            self.write("src/users.py", "def load_user(u):\n    return None\n")
            done = self.cli(*args)
            self.assertIn(done.returncode, (4, 0), (args, done.stderr))          # distill with no evidence sends nothing and exits 0
        self.assertEqual(self.mock.requests, [])
        self.assertIn("repo_denied", [r[1] for r in self.rows()])
        dry = self.cli("scout", "x", "--dry-run").stdout.decode()
        self.assertIn("EXTERNAL_LLM: DENIED", dry)
        self.assertEqual(self.cli("llm", "allow", "--note", "mine key=" + "sk-" + "z" * 30).returncode, 0)
        self.assertNotIn("zzzz", self.cli("llm", "status").stdout.decode())
        client.chat("scout", "s", "c", "t")
        self.assertEqual(len(self.mock.requests), 1)
        self.cli("llm", "deny")
        with self.assertRaises(client.RepoDenied):
            client.chat("scout", "s", "c", "t")
        self.assertEqual(len(self.mock.requests), 1)

    def test_a_local_model_needs_no_permission_and_eye_checks_the_screenshots_repository(self):
        with mock.patch.dict(os.environ, {"KERNO_LLM_PROVIDER": "ollama", "KERNO_LLM_MODEL": "local", "KERNO_LLM_BASE_URL": self.mock.url + "/v1"}):
            client.chat("scout", "s", "c", "t")
        self.assertEqual(len(self.mock.requests), 1)
        policy.put(project.resolve().repo_id, True)
        other = make_repo(self.tmp, "client-project")
        with open(os.path.join(other, "shot.png"), "wb") as fh:
            fh.write(PNG)
        done = self.cli("eye", os.path.join(other, "shot.png"))
        self.assertEqual(done.returncode, 4, done.stderr)
        self.assertIn(b"client-project", done.stderr)
        self.assertEqual(len(self.mock.requests), 1)

    def test_an_agent_cannot_grant_itself_permission_without_asking(self):
        for command in ("kerno llm allow", '"C:/py/python.exe" "C:/k/bin/kerno_cli.py" llm allow --note x', "python -m kerno llm allow"):
            for tool in ("Bash", "PowerShell"):
                self.assertEqual(getattr(guard.evaluate(tool, {"command": command}), "kind", None), "ask", (tool, command))
        self.assertIsNone(guard.evaluate("Bash", {"command": "kerno llm status"}))


class GraphTest(Env):
    def setUp(self):
        super().setUp()
        self.repo = make_repo(self.tmp, "g", {"a.py": "A = 1\n", "b.py": "import a\n", "c.py": "import b\n"})
        self.rid = project.resolve(self.repo).repo_id

    def dependents(self):
        return [d["file"] for d in impact.analyze([os.path.join(self.repo, "a.py")], cwd=self.repo)["blast_radius"]]

    def test_unchanged_files_are_never_reopened_and_changes_show_at_once(self):
        self.assertEqual(self.dependents(), ["b.py", "c.py"])
        with mock.patch.object(impact, "extract", wraps=impact.extract) as parsed:
            self.assertEqual(self.dependents(), ["b.py", "c.py"])
            self.assertEqual(parsed.call_count, 0)
            write(self.repo, "c.py", "import a\nX = 1\n")
            self.assertEqual({d["depth"] for d in impact.analyze([os.path.join(self.repo, "a.py")], cwd=self.repo)["blast_radius"]}, {1})
            self.assertEqual(parsed.call_count, 1)
            write(self.repo, "d.py", "import a\n")
            self.assertIn("d.py", self.dependents())
            os.remove(os.path.join(self.repo, "b.py"))
            self.assertEqual(self.dependents(), ["c.py", "d.py"])
            self.assertEqual(parsed.call_count, 2)                       # only the new file; deleting parses nothing
        out = self.kerno("map", "--warm", cwd=self.repo)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn(b"0 (re)parsed", out.stdout)


class ImpactGateTest(Env):
    def setUp(self):
        super().setUp()
        test = "import unittest\nfrom %s import f\n\n\nclass T(unittest.TestCase):\n    def test_f(self):\n        self.assertTrue(f())\n"
        self.repo = make_repo(self.tmp, "r", {"price.py": "def f():\n    return 1\n", "other.py": "def f():\n    return 1\n", "tests/__init__.py": "",
                                              "tests/test_price.py": test % "price", "tests/test_other.py": test % "other", ".gitignore": "__pycache__/\n"})

    def edit(self, rel="price.py"):
        path = write(self.repo, rel, "def f():\n    return 2\n", age=-20)
        self.assertTrue(evidence.record_edit(path, self.repo, now=time.time() - 20))

    def run_tests(self, *args):
        return executor.run_recorded([sys.executable, "-m", "unittest", *args], cwd=self.repo)

    def hook_commit(self, profile="strict", tool="Bash"):
        environ = {k: v for k, v in self.environ().items() if k not in ("KERNO_PROFILE", "KERNO_ALLOW_UNVERIFIED")}
        return subprocess.run([sys.executable, "-I", "-S", os.path.join(ROOT, "bin", "kerno_hook.py"), "pre-tool"] + (["--profile=strict"] if profile == "strict" else []),
                              input=json.dumps({"tool_name": tool, "cwd": self.repo, "tool_input": {"command": "git commit -am x"}}).encode(), capture_output=True, env=environ, timeout=60)

    def test_unrelated_and_filtered_runs_keep_it_red_and_the_affected_test_turns_it_green(self):
        self.edit()
        self.assertEqual(evidence.state(self.repo)["required_tests"], ["tests/test_price.py"])
        self.assertEqual(self.run_tests("tests.test_other").code, 0)
        self.assertEqual(self.run_tests("tests.test_price", "-k", "test_f").code, 0)             # filtered: covers nothing
        blocked = self.hook_commit()
        self.assertEqual(blocked.returncode, 2, blocked.stdout)
        self.assertIn(b"UNVERIFIED_IMPACT", blocked.stderr)
        self.assertIn(b"tests/test_price.py", blocked.stderr)
        warned = self.hook_commit("standard", "PowerShell")
        self.assertEqual(warned.returncode, 0)
        self.assertIn("UNVERIFIED_IMPACT", json.loads(warned.stdout)["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(self.run_tests("tests.test_price").code, 0)
        self.assertEqual((self.hook_commit().returncode, evidence.state(self.repo)["required_tests"]), (0, []))
        self.edit()                                                                              # editing again requires the test again
        write(self.repo, "price.py", "def f():\n    return 3\n")
        self.assertEqual(self.hook_commit().returncode, 2)

    def test_what_a_command_covers(self):
        required = ["tests/test_price.py", "tests/unit/test_x.py"]
        for command in ("pytest", "pytest -q", "python -m pytest tests", "python -m unittest discover -s tests", "kerno run -- pytest"):
            self.assertEqual(evidence.covered_tests(command, required), required, command)
        self.assertEqual(evidence.covered_tests("pytest tests/test_price.py", required), ["tests/test_price.py"])
        self.assertEqual(evidence.covered_tests("pytest tests/unit", required), ["tests/unit/test_x.py"])
        for command in ("pytest -k one", "pytest tests/test_price.py::test_a", "pytest -x", "pytest -m slow", "pytest tests/test_zzz.py", "ruff check .", "echo pytest -q -k z",
                        "python -m unittest discover -s tests -p test_a*.py"):
            self.assertEqual(evidence.covered_tests(command, required), [], command)

    def test_the_gate_imports_neither_subprocess_nor_the_database_layer_and_ignores_docs(self):
        code = ("import sys; sys.path.insert(0, %r); from kerno import gate; gate.verdict(%r); "
                "sys.exit(1 if any(m in sys.modules for m in ('subprocess', 'kerno.db', 'kerno.evidence', 'kerno.symbols.impact', 'kerno.verify.pipeline')) else 0)") % (os.path.join(ROOT, "src"), self.repo)
        self.assertEqual(subprocess.run([sys.executable, "-I", "-S", "-c", code], env=self.environ(), timeout=60).returncode, 0)
        write(self.repo, "README.md", "docs only\n")
        git(self.repo, "add", "README.md")
        self.assertIsNone(gate.verdict(self.repo))
        for version in ("2", "4"):
            git(self.repo, "update-index", "--index-version", version)
            names = [name for name, _m, _s in gate.index_entries(os.path.join(self.repo, ".git"))]
            self.assertEqual(sorted(names), sorted(subprocess.run(["git", "ls-files"], cwd=self.repo, capture_output=True, text=True, timeout=60).stdout.split()), version)


class RouterTest(Env):
    def ask(self, prompt, profile="standard", session="s1", **env):
        environ = dict(self.environ(), **env)
        environ.pop("KERNO_PROFILE", None)
        done = subprocess.run([sys.executable, "-I", "-S", os.path.join(ROOT, "bin", "kerno_hook.py"), "user-prompt"] + (["--profile=minimal"] if profile == "minimal" else []),
                              input=json.dumps({"prompt": prompt, "session_id": session, "cwd": self.tmp}).encode(), capture_output=True, env=environ, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.decode("utf-8")

    def test_silent_for_small_requests_one_short_line_for_heavy_ones(self):
        for prompt in ("saat kaç?", "bu fonksiyonu açıkla", "what is a list comprehension?", "readme dosyasındaki yazım hatasını düzelt", "/kerno-debug x", "hata", ""):
            self.assertEqual(self.ask(prompt), "", prompt)
        hard = "ödeme servisi yine hata veriyor ve nedenini bulamıyorum, bir bak"
        line = self.ask(hard)
        self.assertIn("/kerno-debug", line)
        self.assertLessEqual(len(line), 140)
        self.assertEqual(len(line.splitlines()), 1)
        self.assertEqual(self.ask(hard), "")                                            # once per session
        self.assertIn("/kerno-plan", self.ask("Bildirim sistemi için yeni modül tasarlayalım, mimari nasıl olmalı sence anlat", session="s2"))
        self.assertIn("/kerno-ui-audit", self.ask("tüm ekranları mobilde de kontrol edip denetle lütfen", session="s3"))
        for prompt, kwargs in ((hard, {"profile": "minimal"}), (hard, {"KERNO_ROUTER": "off"}), (hard, {"KERNO_DISABLED": "prompt_router"})):
            self.assertEqual(self.ask(prompt, session="s9", **kwargs), "", kwargs)
        for kind in prompt_router.KINDS:
            self.assertLessEqual(len(kind[3]), 140)
        self.assertIn("UserPromptSubmit", hookconfig.render()["hooks"])


class ProofToolsTest(Env):
    def test_selftest_passes_and_touches_nothing_of_yours(self):
        done = self.kerno("doctor", "--selftest")
        out = done.stdout.decode()
        self.assertEqual(done.returncode, 0, out + done.stderr.decode())
        self.assertIn("SELFTEST: PASS", out)
        self.assertEqual(out.count("  ok "), 5)
        self.assertFalse(os.path.exists(os.path.join(self.home, "kerno.sqlite")))

    def test_ab_harness_is_offline_reproducible_and_reports_the_unflattering_baseline(self):
        import ab_harness
        report = ab_harness.measure()
        self.assertEqual([r["found"] for r in report["scenarios"]], [True, True, True])
        again = ab_harness.measure()
        self.assertEqual(report["totals"]["baseline_tokens"], again["totals"]["baseline_tokens"])
        self.assertLess(report["totals"]["kerno_tokens"], report["totals"]["baseline_tokens"])
        self.assertIn("careful", ab_harness.markdown(report))
        self.assertEqual(report["net_vs_careful"], report["totals"]["baseline2_tokens"] - report["totals"]["kerno_tokens"] - report["boot_tax_tokens"])


if __name__ == "__main__":
    unittest.main()
