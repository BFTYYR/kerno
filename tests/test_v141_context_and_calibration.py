"""v1.4.1: the context meter knows the real window, the read guard lets mid-size files through, new staged files reach the commit gate. Hermetic."""

import json
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.dirname(__file__))

from kerno import evidence, gate, pressure, project  # noqa: E402
from kerno.shield import guard  # noqa: E402
from kerno.symbols import impact  # noqa: E402
from test_phase4_verify_and_instincts import Env, git, make_repo  # noqa: E402

CLEAN = ("KERNO_CONTEXT_WINDOW", "KERNO_WINDOW_TOKENS", "CLAUDE_CODE_DISABLE_1M_CONTEXT", "ANTHROPIC_MODEL", "KERNO_READ_GUARD_BYTES")


class Hermetic(Env):
    def setUp(self):
        super().setUp()
        self.config_dir = os.path.join(self.tmp, "claude_config")
        os.makedirs(self.config_dir)
        patch = mock.patch.dict(os.environ, dict({name: "" for name in CLEAN}, CLAUDE_CONFIG_DIR=self.config_dir))
        patch.start()
        self.addCleanup(patch.stop)


class ContextMeterTest(Hermetic):
    def payload(self, tokens, model, session, filler=0):
        path = os.path.join(self.tmp, session + ".jsonl")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"type": "assistant", "message": {"model": model, "usage": {"input_tokens": 10, "cache_read_input_tokens": tokens - 10}}}) + "\n")
            if filler:
                fh.write(json.dumps({"type": "user", "message": {"content": "x" * filler}}) + "\n")
        return {"session_id": session, "transcript_path": path, "tool_name": "Edit"}

    def test_17_percent_of_a_1m_session_is_silent_and_75_percent_names_both_numbers(self):
        for tokens in (151_000, 170_000):                                       # the false "75% of 200K" of 1.4.0, after a compaction
            self.assertIsNone(pressure.advise(self.payload(tokens, "claude-sonnet-5-5", "a%d" % tokens)))
        line = pressure.advise(self.payload(750_000, "claude-sonnet-5-5", "b"))
        self.assertIn("~75% (750K of 1.0M tokens)", line)

    def test_a_200k_model_still_warns_with_its_own_denominator(self):
        line = pressure.advise(self.payload(155_000, "claude-haiku-4-5-20251001", "c"))
        self.assertIn("~77% (155K of 200K tokens)", line)

    def test_window_resolution_order(self):
        native = ("claude-fable-5-2", "claude-opus-4-7", "claude-opus-5", "claude-sonnet-5", "claude-haiku-5-5", "us.anthropic.claude-opus-4-8")
        small = ("claude-opus-4-6", "claude-sonnet-4-6", "claude-sonnet-4-5-20250929", "claude-opus-4-20250514", "claude-haiku-4-5", "claude-3-5-sonnet-20241022", "other-model", None)
        for model in native:
            self.assertEqual(pressure.window_tokens(10, model), 1_000_000, model)
        for model in small:
            self.assertEqual(pressure.window_tokens(10, model), 200_000, model)
        with open(os.path.join(self.config_dir, "settings.json"), "w", encoding="utf-8") as fh:
            json.dump({"model": "opus[1m]"}, fh)
        self.assertEqual(pressure.window_tokens(10, "claude-opus-4-6"), 1_000_000)          # the suffix lives in the settings, not in the transcript
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_DISABLE_1M_CONTEXT": "1"}):
            self.assertEqual(pressure.window_tokens(10, "claude-sonnet-5-5"), 200_000)
        with mock.patch.dict(os.environ, {"KERNO_CONTEXT_WINDOW": "400000"}):
            self.assertEqual(pressure.window_tokens(10, "claude-sonnet-5-5"), 400_000)

    def test_a_large_line_after_the_usage_is_still_read_and_no_transcript_is_silent(self):
        self.assertEqual(pressure.observed(self.payload(90_000, "claude-sonnet-5-5", "d", filler=100_000)), (90_000, "claude-sonnet-5-5"))
        self.assertIsNone(pressure.advise({"session_id": "e", "tool_name": "Edit"}))
        self.assertIsNone(pressure.advise({"session_id": "f", "tool_name": "Edit", "transcript_path": os.path.join(self.tmp, "gone.jsonl")}))


class ReadGuardTest(Hermetic):
    def check(self, size, **extra):
        path = os.path.join(self.tmp, "f%d.py" % size)
        with open(path, "wb") as fh:
            fh.write(b"#" * size)
        return guard.check_read_size(path, dict({"file_path": path}, **extra))

    def test_only_a_blind_read_above_120_kb_is_redirected(self):
        self.assertIsNone(self.check(55 * 1024))
        self.assertIsNone(self.check(100 * 1024))
        self.assertEqual(self.check(130 * 1024).kind, "deny")
        self.assertIsNone(self.check(200 * 1024, offset=1, limit=50))
        with mock.patch.dict(os.environ, {"KERNO_READ_GUARD_BYTES": str(40 * 1024)}):
            self.assertEqual(self.check(55 * 1024).kind, "deny")


class CommitGateTest(Hermetic):
    def seen(self, repo_name, rel, text, stage):
        repo = make_repo(self.tmp, repo_name, {"kept.py": "A = 1\n", "tests/__init__.py": "", "tests/test_x.py": "import unittest\n"})
        impact.refresh(project.resolve(repo).repo_id, repo)
        path = os.path.join(repo, rel)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        edited = os.stat(path).st_mtime + 5                                    # after the last commit, as an edit is in real work
        os.utime(path, (edited, edited))
        if stage:
            git(repo, "add", rel)
        evidence.record_green(repo, "pytest tests/test_x.py", edited + 40)
        return gate.verdict(repo)

    def test_a_newly_staged_file_reaches_the_gate(self):
        self.assertIn("added.py", self.seen("g1", "added.py", "B = 1\n", stage=True)[1])           # status A

    def test_a_tracked_modification_that_only_commit_all_would_stage_reaches_the_gate(self):
        self.assertIn("kept.py", self.seen("g2", "kept.py", "A = 2\n", stage=False)[1])            # git commit -a


if __name__ == "__main__":
    unittest.main()
