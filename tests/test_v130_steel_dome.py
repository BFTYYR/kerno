"""v1.3.0: wiring audit, hollow-code hunter, the git pre-commit gate with real commits, legacy hook migration and the single entry path."""

import json
import os
import shutil
import subprocess
import sys
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.dirname(__file__))

from kerno import evidence, hookconfig, installer  # noqa: E402
from kerno.verify import hollow, pipeline, wiring  # noqa: E402
from test_phase4_verify_and_instincts import CLI, Env, make_repo  # noqa: E402


def write(root, rel, text):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    return path


def rules_of(rel, source):
    return sorted({(f.rule, f.line) for f in hollow.scan_source(rel, source)})


class HollowTest(unittest.TestCase):
    def test_the_four_tricks_fail(self):
        live = ("try:\n    x()\nexcept Exception:\n    pass\n\n\ndef todo():\n    raise NotImplementedError\n\n\ndef later():\n    # TODO_" + "STUB\n    return 1\n")
        self.assertEqual(rules_of("app.py", live), [("stub-body", 7), ("stub-body", 12), ("swallowed-error", 3)])
        fake = ("import unittest\n\n\nclass T(unittest.TestCase):\n    def test_fake(self):\n        assert True\n\n    def test_empty(self):\n        run()\n\n"
                "    def test_tautology(self):\n        self.assertTrue(True)\n\n    @unittest.skip('')\n    def test_hidden(self):\n        self.assertEqual(f(), 1)\n\n"
                "    def test_gone(self):\n        self.skipTest()\n")
        found = rules_of("tests/test_x.py", fake)
        self.assertEqual([r for r, _l in found].count("fake-test"), 3, found)
        self.assertEqual([r for r, _l in found].count("silenced-test"), 2, found)

    def test_honest_code_passes(self):
        live = ("import abc\n\n\nclass Base(abc.ABC):\n    @abc.abstractmethod\n    def run(self):\n        raise NotImplementedError\n\n\n"
                "def safe():\n    try:\n        x()\n    except OSError:\n        return None\n")
        self.assertEqual(rules_of("app.py", live), [])
        tests = ("import unittest\nimport pytest\n\n\ndef expect_ok(v):\n    assert v == 1\n\n\ndef through(v):\n    expect_ok(v)\n\n\n"
                 "class T(unittest.TestCase):\n    def test_a(self):\n        self.assertEqual(f(), 1)\n\n    def test_b(self):\n        through(f())\n\n"
                 "    def test_c(self):\n        with pytest.raises(ValueError):\n            f()\n\n    @unittest.skipUnless(cond, 'needs git')\n    def test_d(self):\n        assert f()\n\n"
                 "    def test_e(self):\n        self.skipTest('no ruff here')\n")
        self.assertEqual(rules_of("tests/test_x.py", tests), [])


class WiringTest(Env):
    def checkout(self):
        copy = os.path.join(self.tmp, "kerno-copy")
        shutil.copytree(os.path.join(ROOT, "src"), os.path.join(copy, "src"), ignore=shutil.ignore_patterns("__pycache__", "*.egg-info"))
        return copy

    def test_this_checkout_is_fully_wired_and_breakage_is_named(self):
        self.assertEqual(wiring.audit_kerno(ROOT), [])
        copy = self.checkout()
        self.assertEqual(wiring.audit_kerno(copy), [])
        write(copy, "src/kerno/orphan_feature.py", "def lonely():\n    return 1\n")
        write(copy, "src/kerno/commands/kerno-extra.md", "x\n")
        os.remove(os.path.join(copy, "src", "kerno", "rules", "testing.md"))
        main = os.path.join(copy, "src", "kerno", "__main__.py")
        with open(main, encoding="utf-8") as fh:
            source = fh.read()
        with open(main, "w", encoding="utf-8") as fh:
            fh.write(source.replace("return demo.main(argv[1:])", "return demo.gone(argv[1:])"))
        found = {(f.rule, f.file.rsplit("/", 1)[-1]) for f in wiring.audit_kerno(copy)}
        self.assertEqual(found, {("orphan-module", "orphan_feature.py"), ("unregistered-asset", "kerno-extra.md"), ("missing-asset", "testing.md"),
                                 ("unwired-command", "__main__.py")})
        self.assertEqual(next(p.status for p in pipeline.run(copy, skip=("lint", "types", "tests", "security", "diff", "hollow"))["phases"] if p.name == "wiring"), "FAIL")

    def test_any_repository_with_the_wiring_flag(self):
        repo = make_repo(self.tmp, "p", {"app.py": "import used\n\nif __name__ == '__main__':\n    pass\n", "used.py": "A = 1\n", ".gitignore": "__pycache__/\n"})
        write(repo, "forgotten.py", "def f():\n    return 1\n")
        write(repo, "used.py", "A = 2\n")
        phase = next(p for p in pipeline.run_changed(repo, skip=("lint",))["phases"] if p.name == "wiring")
        self.assertEqual(phase.status, "SKIP")                                      # opt-in outside a Kerno checkout
        findings = wiring.audit_changed(repo, ["forgotten.py", "used.py"])
        self.assertEqual([f.file for f in findings], ["forgotten.py"])
        self.assertEqual(self.kerno("verify", "--wiring", "--skip", "tests", cwd=repo).returncode, 1)
        write(repo, "app.py", "import used\nimport forgotten\n\nif __name__ == '__main__':\n    pass\n")
        self.assertEqual(self.kerno("verify", "--wiring", "--skip", "tests", cwd=repo).returncode, 0)

    def test_legacy_debt_warns_but_new_debt_fails(self):
        repo = make_repo(self.tmp, "legacy", {"tests/test_old.py": "def test_old():\n    assert True\n"})

        def status():
            return next(p.status for p in pipeline.run(repo, skip=("lint", "types", "tests", "security", "diff"))["phases"] if p.name == "hollow")

        self.assertEqual(status(), "WARN")
        write(repo, "tests/test_new.py", "def test_new():\n    assert True\n")
        self.assertEqual(status(), "FAIL")


class FoldSafetyTest(unittest.TestCase):
    def test_a_compound_command_is_never_summarized_by_one_tools_rules(self):
        from kerno.runner import summarizers
        for command in ("ruff check . && python smoke.py", "ruff check .; echo x", "python -m pytest -q | tail -3", "pytest\ncat notes", "git log || true"):
            self.assertTrue(summarizers.is_compound(command), command)
        for command in ("ruff check .", "cd repo && python -m pytest -q", 'git commit -m "a && b"', "python -m pytest -q 2>&1"):
            self.assertFalse(summarizers.is_compound(command), command)
        output = "All checks passed!\n" + "\n".join("step %d of the other program" % i for i in range(400)) + "\nRESULT: cache_hit=256 usd=0.001\n"
        folded = summarizers.compress(output, "ruff check . && python smoke.py", frame=False)
        self.assertIn("RESULT: cache_hit=256", folded.text if folded.compressed else output)
        self.assertNotEqual(summarizers.detect_kind(output, "ruff check . && python smoke.py"), "ruff")


class GitHookTest(Env):
    def setUp(self):
        super().setUp()
        test = "import unittest\nfrom price import total\n\n\nclass T(unittest.TestCase):\n    def test_total(self):\n        self.assertEqual(total([2, 3]), 5)\n"
        self.repo = make_repo(self.tmp, "shop", {"price.py": "def total(items):\n    return sum(items)\n", "tests/__init__.py": "", "tests/test_price.py": test,
                                                 ".gitignore": "__pycache__/\n", "pyproject.toml": "[project]\nname='shop'\n"})

    def commit(self, message="x"):
        env = dict(self.environ(), GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t.invalid", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t.invalid")
        env.pop("KERNO_PROFILE", None)
        subprocess.run(["git", "add", "-A"], cwd=self.repo, env=env, check=True, capture_output=True, timeout=60)
        return subprocess.run(["git", "commit", "-m", message], cwd=self.repo, env=env, capture_output=True, timeout=300)

    def head(self):
        return subprocess.run(["git", "rev-list", "--count", "HEAD"], cwd=self.repo, capture_output=True, text=True, timeout=60).stdout.strip()

    def test_a_real_git_commit_is_refused_for_fake_tests_and_broken_code_then_accepted(self):
        self.assertEqual(self.kerno("install-git-hook", cwd=self.repo).returncode, 0)
        write(self.repo, "tests/test_fake.py", "def test_fake():\n    assert True\n")
        refused = self.commit()
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn(b"fake-test", refused.stdout + refused.stderr)
        os.remove(os.path.join(self.repo, "tests", "test_fake.py"))
        write(self.repo, "price.py", "def total(items):\n    return sum(items) + 1\n")
        broken = self.commit()
        self.assertNotEqual(broken.returncode, 0, broken.stdout)                        # the affected test ran and failed
        self.assertEqual(self.head(), "1")
        write(self.repo, "price.py", "def total(items):\n    return sum(items, 0)\n")
        good = self.commit()
        self.assertEqual(good.returncode, 0, (good.stdout + good.stderr).decode("utf-8", errors="replace"))
        self.assertEqual(self.head(), "2")
        self.assertIsNone(evidence.state(self.repo)["required_tests"] or None)

    def test_an_existing_hook_is_chained_and_restored(self):
        hooks = os.path.join(self.repo, ".git", "hooks")
        marker = os.path.join(self.tmp, "ran").replace("\\", "/")
        previous = write(self.repo, ".git/hooks/pre-commit", "#!/bin/sh\necho yes > '%s'\n" % marker)
        os.chmod(previous, 0o755)
        self.assertEqual(self.kerno("install-git-hook", cwd=self.repo).returncode, 0)
        write(self.repo, "notes.md", "docs\n")
        self.assertEqual(self.commit().returncode, 0)
        self.assertTrue(os.path.exists(marker))
        self.assertEqual(self.kerno("install-git-hook", "--uninstall", cwd=self.repo).returncode, 0)
        with open(os.path.join(hooks, "pre-commit"), encoding="utf-8") as fh:
            self.assertIn("echo yes", fh.read())


class MigrateAndEntryTest(Env):
    def test_dry_run_names_legacy_hooks_in_both_files_and_changes_nothing(self):
        proj = os.path.join(self.tmp, "p")
        main = write(proj, ".claude/settings.json", json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "python trim_output.py"}]}]}}))
        local = write(proj, ".claude/settings.local.json", json.dumps({"hooks": {"PostToolUse": [{"hooks": [{"type": "command", "command": "python tools/ctx_slim/dispatcher.py"}]},
                                                                                               {"hooks": [{"type": "command", "command": "python mine.py"}]}]}}))
        before = [open(p, "rb").read() for p in (main, local)]
        out = self.kerno("install", "--scope", "project", "--migrate", "--dry-run", "--target", proj).stdout.decode("utf-8")
        for needle in ("would remove PreToolUse (trim-output)", "would remove PostToolUse (ctx-slim)", "settings.local.json"):
            self.assertIn(needle, out)
        self.assertEqual([open(p, "rb").read() for p in (main, local)], before)
        self.assertEqual(self.kerno("install", "--migrate", "--target", proj).returncode, 0)
        with open(local, encoding="utf-8") as fh:
            self.assertEqual([h["command"] for g in json.load(fh)["hooks"]["PostToolUse"] for h in g["hooks"]], ["python mine.py"])
        self.assertTrue([n for n in os.listdir(os.path.dirname(local)) if n.startswith("settings.local.json.kerno-backup-")])

    def test_migrate_does_not_register_kerno_twice_when_the_user_already_has_it(self):
        self.assertEqual(self.kerno("install", "--scope", "user", "--target", self.user_home).returncode, 0)
        proj = os.path.join(self.tmp, "p2")
        write(proj, ".claude/settings.json", json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "rtk hook"}]}]}}))
        out = self.kerno("install", "--scope", "project", "--migrate", "--target", proj).stdout.decode("utf-8")
        self.assertIn("already register Kerno", out)
        with open(os.path.join(proj, ".claude", "settings.json"), encoding="utf-8") as fh:
            self.assertNotIn("entry.py", fh.read())

    def test_source_checkout_installs_the_packaged_entry_point(self):
        command = hookconfig.render()["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        self.assertIn("src/kerno/hooks/entry.py", command)
        self.assertNotIn("kerno_hook.py", command)
        self.assertTrue(installer.is_kerno({"command": command}))
        with open(os.path.join(ROOT, ".claude-plugin", "plugin.json"), encoding="utf-8") as fh:
            manifest = json.load(fh)
        self.assertLessEqual(set(manifest), {"name", "version", "description", "author", "homepage", "repository", "license", "keywords"})
        self.assertEqual((manifest["name"], manifest["version"]), ("kerno", __import__("kerno").__version__))
        with open(os.path.join(ROOT, "hooks", "hooks.json"), encoding="utf-8") as fh:
            self.assertNotIn("kerno_hook.py", fh.read())
        done = subprocess.run([sys.executable, "-I", "-S", os.path.join(ROOT, "bin", "kerno_hook.py"), "pre-tool"], input=b'{"tool_name":"Bash","tool_input":{"command":"rm -rf /"}}',
                              capture_output=True, env=self.environ(), timeout=60)
        self.assertEqual(done.returncode, 2)                                           # older installations keep working through the wrapper
        self.assertTrue(os.path.exists(CLI))


if __name__ == "__main__":
    unittest.main()
