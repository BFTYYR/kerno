"""Every slash command is a contract: valid front matter, inside the byte budget, only real Kerno subcommands, and no work-tree surgery."""

import os
import re
import sys
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "src"))

import kerno.__main__  # noqa: E402
from kerno import installer, rules  # noqa: E402

FOLDER = os.path.join(ROOT, "src", "kerno", "commands")


def subcommands() -> set:
    with open(kerno.__main__.__file__, encoding="utf-8") as fh:
        source = fh.read()
    names = set(re.findall(r'cmd == "([\w-]+)"', source))
    for group in re.findall(r"cmd in \(([^)]*)\)", source):
        names |= set(re.findall(r'"([\w-]+)"', group))
    return names


def read(name):
    with open(os.path.join(FOLDER, name), "rb") as fh:
        return fh.read()


class CommandContractTest(unittest.TestCase):
    def test_every_command_has_front_matter_budget_and_marker(self):
        self.assertEqual(len(installer.COMMAND_FILES), 20)
        for name in installer.COMMAND_FILES:
            data = read(name)
            text = data.decode("utf-8").replace("\r\n", "\n")
            front = re.match(r"\A---\n(.*?)\n---\n", text, re.S)
            self.assertIsNotNone(front, name)
            self.assertRegex(front.group(1), r"(?m)^description: \S.{5,}$", name)
            self.assertIn("argument-hint:", front.group(1), name)
            self.assertLessEqual(len(data), 2200, name)
            self.assertLessEqual(len(text.splitlines()), 55, name)
            self.assertIn("kerno-managed", text, name)

    def test_every_referenced_kerno_subcommand_and_slash_command_exists(self):
        known = subcommands()
        self.assertIn("verify", known)
        for name in installer.COMMAND_FILES:
            text = read(name).decode("utf-8")
            used = re.findall(r"\{\{KERNO\}\}\s+([a-z][\w-]*)", text)
            used += re.findall(r"`(impact|sym|spec|map|verify|rules) [<\w]", text)
            for command in used:
                self.assertIn(command, known, "%s refers to the missing subcommand %r" % (name, command))
            for slash in re.findall(r"/(kerno-[a-z-]+)", text):
                self.assertIn(slash + ".md", installer.COMMAND_FILES, "%s refers to the missing %s" % (name, slash))
            for card in re.findall(r"rules show ([\w-]+)", text):
                self.assertIn(card, rules.NAMES, name)

    def test_no_command_creates_or_removes_worktrees_and_finish_protects_the_apps_one(self):
        for name in installer.COMMAND_FILES:
            self.assertNotRegex(read(name).decode("utf-8"), r"git worktree (add|remove|prune)", name)
        finish = read("kerno-finish.md").decode("utf-8")
        for needle in ("worktree-info", "is_pc_app_worktree", "never remove it", "safe_to_remove"):
            self.assertIn(needle, finish)

    def test_commands_that_send_code_out_forbid_self_authorisation(self):
        for name in ("kerno-scout.md", "kerno-critique.md", "kerno-eye.md", "kerno-distill.md"):
            self.assertIn("never run `llm allow` yourself", read(name).decode("utf-8"), name)


if __name__ == "__main__":
    unittest.main()
