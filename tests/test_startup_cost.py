import json
import os
import subprocess
import sys
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "src"))

from kerno import fastjson  # noqa: E402

PROBE = r"""
import io, sys
sys.path.insert(0, {src!r})
sys.stdin = io.StringIO({payload!r})
from kerno.hooks import dispatcher
code = dispatcher.main(["kerno", "pre-tool"])
heavy = [m for m in ("json", "re", "enum", "uuid", "random", "pathlib", "sqlite3", "typing") if m in sys.modules]
print(code, heavy)
"""


def probe(payload):
    src = os.path.join(ROOT, "src")
    out = subprocess.run([sys.executable, "-I", "-S", "-c", PROBE.format(src=src, payload=json.dumps(payload))], capture_output=True, timeout=30)
    return out.stdout.decode().strip()


class StartupCostTest(unittest.TestCase):
    """Regression guards for the measured cost: importing json/re costs ~40 ms of a ~50 ms hook."""

    def test_benign_commands_load_no_heavy_modules(self):
        for cmd in ("ls -la", "git status", "git diff --stat", "python -m pytest -q", "npm run build", "docker ps", "git commit -m 'fix'"):
            self.assertEqual(probe({"tool_name": "Bash", "tool_input": {"command": cmd}}), "0 []", cmd)

    def test_normal_file_read_loads_no_heavy_modules(self):
        self.assertEqual(probe({"tool_name": "Read", "tool_input": {"file_path": os.path.join(ROOT, "pyproject.toml")}}), "0 []")

    def test_rule_hit_may_load_re_but_never_the_database(self):
        out = probe({"tool_name": "Bash", "tool_input": {"command": "rm -rf ./build"}})
        self.assertTrue(out.startswith("0 "), out)
        self.assertNotIn("sqlite3", out)


class FastJsonTest(unittest.TestCase):
    def test_equals_stdlib_json(self):
        samples = ['{"a": 1}', '  {"tool_input": {"command": "echo \\"x\\" \\u00e7\\u011f"}, "n": [1, 2.5, null, true]}\n',
                   '[1, "two", {"3": []}]', '"str"', "12", '{"emoji": "\\ud83d\\ude00", "tr": "çğışöü İ"}', "{}"]
        for text in samples:
            self.assertEqual(fastjson.loads(text), json.loads(text), text)

    def test_rejects_garbage_like_json(self):
        for text in ("not json", "{", '{"a": }', '{"a": 1} trailing'):
            with self.assertRaises(ValueError):
                fastjson.loads(text)


if __name__ == "__main__":
    unittest.main()
