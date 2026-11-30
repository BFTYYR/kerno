"""v1.4.2: a deliberate read is never cut, the public surface is honest, user-facing lines are English, no rule card is dead. Hermetic."""

import ast
import json
import os
import re
import sys
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "src"))

from kerno import rules  # noqa: E402
from kerno.hooks import post_tool  # noqa: E402

CODE = "".join("def handler_%03d(request):\n    return request.get('field_%03d', %d)\n" % (i, i, i) for i in range(120))   # 240 lines
NOISE = "".join("tests/test_mod_%03d.py::test_case_%02d PASSED [ 1%%]\n" % (i % 150, i % 50) for i in range(1200)) + "1 failed, 1200 passed\n"


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as handle:
        return handle.read()


class DeliberateReadTest(unittest.TestCase):
    def shown(self, command, text):
        return post_tool.shrink(text, command, post_tool.DEFAULT_MIN_CHARS)

    def test_a_code_read_keeps_every_line(self):
        for command in ("sed -n 1,160p app.py", "cat app.py", "head -240 app.py", "grep -n def app.py", "git diff HEAD~1", "git -C . show HEAD:app.py",
                        "cd src && cat a.py; echo ---; rg handler | sort", "Get-Content app.py"):
            self.assertIsNone(self.shown(command, CODE), command)

    def test_noise_still_folds_even_through_a_pipe(self):
        for command in ("python -m pytest -q", "python -m pytest -q 2>&1 | tail -2000", "cat server.log", "npm install", "git log --stat"):
            out = self.shown(command, NOISE)
            self.assertIsNotNone(out, command)
            self.assertLess(len(out), len(NOISE) // 4, command)

    def test_a_huge_read_is_still_bounded_and_secrets_are_masked_in_a_whole_read(self):
        self.assertIsNotNone(self.shown("cat app.py", CODE * 8))
        secret = "ghp_" + "a1B2" * 9
        out = self.shown("cat settings.py", CODE + "token = '%s'\n" % secret)
        self.assertNotIn(secret, out)
        for line in CODE.splitlines():
            self.assertIn(line, out)


class PublicSurfaceTest(unittest.TestCase):
    def test_readme_has_no_placeholder_and_counts_the_commands_correctly(self):
        text = read("README.md")
        count = len([n for n in os.listdir(os.path.join(ROOT, "src", "kerno", "commands")) if n.endswith(".md")])
        self.assertNotIn("<repository-url>", text)
        self.assertEqual({int(n) for n in re.findall(r"(\d+) (?:slash )?commands", text)}, {count})
        self.assertIn("experimental", text)
        self.assertIn("experimental", json.loads(read(".claude-plugin", "plugin.json"))["description"])

    def test_no_turkish_in_shipped_messages(self):
        letters = set("\u00e7\u011f\u0131\u015f\u00f6\u00fc\u00c7\u011e\u0130\u015e\u00d6\u00dc")
        found = []
        for folder, _dirs, files in os.walk(os.path.join(ROOT, "src", "kerno")):
            for name in files:
                if not name.endswith(".py"):
                    continue
                tree = ast.parse(read(folder, name))
                for node in ast.walk(tree):                     # a message starts with a bracket tag or is a sentence; router keywords are single phrases
                    if isinstance(node, ast.Constant) and isinstance(node.value, str) and (node.value.startswith("[") or len(node.value.split()) > 3) \
                            and letters & set(node.value) and not node.value.startswith(('"""', "\n")) and not ast.get_docstring(tree) == node.value:
                        if not any(node is getattr(owner.body[0], "value", None) for owner in ast.walk(tree)
                                   if isinstance(owner, (ast.Module, ast.FunctionDef, ast.ClassDef)) and owner.body):
                            found.append("%s:%d" % (name, node.lineno))
        self.assertEqual(found, [])

    def test_every_rule_card_is_linked_from_a_command(self):
        folder = os.path.join(ROOT, "src", "kerno", "commands")
        bodies = "".join(read(folder, name) for name in os.listdir(folder))
        for card in rules.NAMES:
            self.assertIn("rules show %s" % card, bodies, card)


class TraceTest(unittest.TestCase):
    def test_trace_summary_groups_blocks_by_turn_and_counts_hook_bytes(self):
        sys.path.insert(0, os.path.join(ROOT, "benchmarks"))
        import ab_harness
        message = {"id": "m1", "usage": {"output_tokens": 7}, "content": [{"type": "tool_use", "name": "Bash", "input": {"command": "ls"}}]}
        stream = "\n".join(json.dumps(e) for e in (
            {"type": "assistant", "message": message}, {"type": "assistant", "message": dict(message, content=[{"type": "text", "text": "hi"}])},
            {"type": "system", "subtype": "hook_response", "hook_event": "PreToolUse", "output": "abc", "exit_code": 0},
            {"type": "result", "num_turns": 1, "total_cost_usd": 0.001}))
        out = ab_harness.trace_summary(stream + "\nnot json")
        self.assertEqual((len(out["turns"]), out["turns"][0]["tools"], out["turns"][0]["text"], out["hooks"][0]["bytes"], out["result"]["turns"]),
                         (1, ["Bash ls"], 2, 3, 1))


if __name__ == "__main__":
    unittest.main()
