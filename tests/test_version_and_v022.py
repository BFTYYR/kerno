import json
import os
import re
import sys
import unittest
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.dirname(__file__))

import kerno  # noqa: E402
from kerno import config, doctor  # noqa: E402
from kerno.shield import guard  # noqa: E402
from test_phase4_verify_and_instincts import Env  # noqa: E402

BIG = ("x = 1" + chr(10)) * 20000
SECRET_CMD = "cat " + ".env"


def read(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as handle:
        return handle.read()


class VersionConsistencyTest(unittest.TestCase):
    def test_every_file_names_the_same_version(self):
        package = kerno.__version__
        self.assertEqual(re.search(r'^version\s*=\s*"([^"]+)"', read("pyproject.toml"), re.M).group(1), package)
        self.assertEqual(json.loads(read(".claude-plugin/plugin.json"))["version"], package)
        self.assertEqual(re.search(r"^## v(\S+)", read("CHANGELOG.md"), re.M).group(1), package)       # newest changelog heading
        self.assertIn("Version %s." % package, read("README.md"))
        self.assertEqual(package, "1.2.0")


class ConfigProtectionTest(unittest.TestCase):
    def verdict(self, tool, path, profile="standard", off=(), **tool_input):
        return guard.evaluate(tool, dict(tool_input, file_path=path), profile, off)

    def test_gate_configs_ask_in_standard_and_strict(self):
        for name in ("ruff.toml", ".ruff.toml", ".pre-commit-config.yaml", ".eslintrc.json", "eslint.config.js", "tsconfig.json", ".flake8", "mypy.ini"):
            for tool in ("Edit", "Write"):
                for profile in ("standard", "strict"):
                    v = self.verdict(tool, "/repo/" + name, profile, content="x")
                    self.assertEqual((v.kind, v.reason, v.avoided), ("ask", guard.CONFIG_REASON, 0), (name, tool, profile))
        self.assertEqual(self.verdict("Write", "C:\\repo\\ruff.toml").kind, "ask")

    def test_minimal_profile_and_kill_switch_let_it_pass(self):
        self.assertIsNone(self.verdict("Edit", "/repo/ruff.toml", "minimal"))
        self.assertIsNone(self.verdict("Write", "/repo/.pre-commit-config.yaml", off=("config_guard",)))

    def test_reading_a_config_and_editing_ordinary_files_pass(self):
        self.assertIsNone(self.verdict("Read", "/repo/ruff.toml"))
        self.assertIsNone(self.verdict("Edit", "/repo/src/app.py", old_string="a", new_string="b"))

    def test_pyproject_only_when_it_carries_gate_settings(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            plain = os.path.join(tmp, "pyproject.toml")
            with open(plain, "w", encoding="utf-8") as handle:
                handle.write('[project]\nname = "x"\nversion = "1"\n')
            self.assertIsNone(self.verdict("Edit", plain, old_string='version = "1"', new_string='version = "2"'))
            self.assertEqual(self.verdict("Edit", plain, old_string="a", new_string="[tool.ruff]\nselect = []").kind, "ask")
            self.assertEqual(self.verdict("Edit", plain, "strict", old_string="a", new_string="b").kind, "ask")
            gated = os.path.join(tmp, "sub", "pyproject.toml")
            os.makedirs(os.path.dirname(gated))
            with open(gated, "w", encoding="utf-8") as handle:
                handle.write("[tool.ruff]\nline-length = 100\n")
            self.assertEqual(self.verdict("Edit", gated, old_string="100", new_string="300").kind, "ask")       # loosening inside an existing table
            self.assertIsNone(self.verdict("Edit", gated, "minimal", old_string="100", new_string="300"))


class HookEndToEndTest(Env):
    def run_hook(self, payload, **env):
        with mock.patch.dict(os.environ, env):
            return self.hook("pre-tool", payload)

    def config_write(self, name):
        return {"tool_name": "Write", "cwd": self.tmp, "tool_input": {"file_path": os.path.join(self.tmp, name), "content": "x"}}

    def test_config_edit_asks_and_is_counted_as_ask_not_penalty(self):
        r = self.run_hook(self.config_write("ruff.toml"))
        self.assertEqual(r.returncode, 0)
        out = json.loads(r.stdout.decode())["hookSpecificOutput"]
        self.assertEqual((out["permissionDecision"], out["permissionDecisionReason"]), ("ask", guard.CONFIG_REASON))
        self.assertEqual(self.run_hook(self.config_write(".flake8"), KERNO_PROFILE="minimal").stdout, b"")
        self.assertEqual(self.run_hook(self.config_write(".flake8"), KERNO_DISABLED="config_guard").stdout, b"")
        roi = doctor.roi()
        self.assertEqual((roi["shield_asks"], roi["shield_blocks"], roi["denial_penalty_tokens"]), (1, 0, 0))


class KernoDisabledTest(Env):
    def big_read(self, **env):
        path = os.path.join(self.tmp, "big.py")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(BIG)
        with mock.patch.dict(os.environ, env):
            return self.hook("pre-tool", {"tool_name": "Read", "cwd": self.tmp, "tool_input": {"file_path": path}})

    def test_read_guard_off_lets_a_big_read_through_but_other_shields_stay(self):
        self.assertEqual(self.big_read().returncode, 2)
        off = {"KERNO_DISABLED": "read_guard"}
        self.assertEqual(self.big_read(**off).returncode, 0)
        with mock.patch.dict(os.environ, off):
            self.assertEqual(self.hook("pre-tool", {"tool_name": "Bash", "cwd": self.tmp, "tool_input": {"command": "rm -rf /"}}).returncode, 2)
            r = self.hook("pre-tool", {"tool_name": "Write", "cwd": self.tmp, "tool_input": {"file_path": os.path.join(self.tmp, "ruff.toml"), "content": "x"}})
            self.assertIn(b'"ask"', r.stdout)
            self.assertEqual(self.hook("pre-tool", {"tool_name": "Read", "cwd": self.tmp, "tool_input": {"file_path": os.path.join(self.tmp, ".env")}}).returncode, 2)

    def test_each_guard_switches_off_alone(self):
        self.assertIsNone(guard.evaluate("Bash", {"command": "rm -rf /"}, "standard", ("destructive_guard",)))
        self.assertIsNone(guard.evaluate("Bash", {"command": "git reset --hard"}, "standard", ("destructive_guard",)))
        self.assertEqual(guard.evaluate("Bash", {"command": SECRET_CMD}, "standard", ("destructive_guard",)).kind, "deny")
        self.assertIsNone(guard.evaluate("Bash", {"command": SECRET_CMD}, "standard", ("secret_guard",)))
        self.assertIsNone(guard.evaluate("Read", {"file_path": "/home/u/.env"}, "standard", ("secret_guard",)))
        self.assertEqual(guard.evaluate("Bash", {"command": "rm -rf /"}, "standard", ("secret_guard",)).kind, "deny")

    def test_parsing_and_unknown_names_reach_doctor_as_warn(self):
        with mock.patch.dict(os.environ, {"KERNO_DISABLED": " Read_Guard, bogus ,,compact_nudge"}):
            self.assertEqual(config.disabled(), frozenset({"read_guard", "compact_nudge"}))
            self.assertEqual(config.unknown_disabled(), ["bogus"])
            report = doctor.collect(self.tmp)
            self.assertEqual(report["disabled"], ["compact_nudge", "read_guard"])
            self.assertEqual(len(report["warnings"]), 1)
            self.assertIn("WARN  KERNO_DISABLED: unknown component name 'bogus'", doctor.render(report))
        with mock.patch.dict(os.environ, {"KERNO_DISABLED": ""}):
            self.assertEqual((config.disabled(), config.unknown_disabled()), (frozenset(), []))

    def test_post_fold_switch(self):
        stdout = "".join("line of output number %d with some filler text here" % i + chr(10) for i in range(3000))
        payload = {"tool_name": "Bash", "cwd": self.tmp, "tool_input": {"command": "python -m something"}, "tool_response": {"stdout": stdout, "stderr": ""}}
        with mock.patch.dict(os.environ, {"KERNO_DISABLED": ""}):
            self.assertIn(b"updatedToolOutput", self.hook("post-tool", payload).stdout)
        with mock.patch.dict(os.environ, {"KERNO_DISABLED": "post_fold"}):
            self.assertEqual(self.hook("post-tool", payload).stdout, b"")


if __name__ == "__main__":
    unittest.main()
