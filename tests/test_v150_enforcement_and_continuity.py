"""v1.5.0: Stop proof gate, blob-id commit gate, SubagentStart / compaction hand-back, 1M focus note, field report. Hermetic."""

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

from kerno import db, evidence, field, fieldlog, gate, hookconfig, pressure, project  # noqa: E402
from kerno.hooks import lifecycle, pre_tool  # noqa: E402
from test_phase4_verify_and_instincts import Env, git, make_repo  # noqa: E402


def write(root, rel, text, newline="\n"):
    full = os.path.join(root, rel)
    os.makedirs(os.path.dirname(full) or root, exist_ok=True)
    with open(full, "wb") as fh:
        fh.write(text.replace("\n", newline).encode("utf-8"))
    return full


def verified(repo):
    """A whole-suite green that starts now, as ``kerno verify`` records it."""
    time.sleep(0.06)                                    # the file system clock must be behind the start of the run
    assert evidence.record_green(repo, "kerno verify", time.time())


def telemetry(action):
    conn = db.connect()
    try:
        return conn.execute("SELECT COUNT(*) FROM telemetry_events WHERE action=?", (action,)).fetchone()[0]
    finally:
        conn.close()


class StopGateTest(Env):
    def setUp(self):
        super().setUp()
        self.repo = make_repo(self.tmp, "shop", {"app.py": "def price():\n    return 1\n", "README.md": "shop\n"})

    def edit(self, rel, text, session="s1"):
        full = write(self.repo, rel, text)
        done = self.hook("post-tool", {"tool_name": "Edit", "session_id": session, "cwd": self.repo, "tool_input": {"file_path": full}, "tool_response": {}})
        self.assertEqual(done.returncode, 0, done.stderr)

    def stop(self, session="s1", profile=None, **payload):
        body = dict({"hook_event_name": "Stop", "session_id": session, "cwd": self.repo, "stop_hook_active": False}, **payload)
        with mock.patch.dict(os.environ, {"KERNO_PROFILE": profile} if profile else {}):
            done = self.hook("stop", body)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout) if done.stdout.strip() else None

    def test_active_stop_hook_never_adds_to_the_loop(self):
        self.edit("app.py", "def price():\n    return 2\n")
        self.assertIsNone(self.stop(profile="strict", stop_hook_active=True))

    def test_documents_and_questions_never_trigger(self):
        self.assertIsNone(self.stop(profile="strict"))
        self.edit("README.md", "better docs\n")
        self.assertIsNone(self.stop(profile="strict"))

    def test_unverified_code_is_mentioned_once_per_state_and_per_session(self):
        self.edit("app.py", "def price():\n    return 2\n")
        first = self.stop()
        self.assertEqual(set(first), {"hookSpecificOutput"})
        self.assertEqual(set(first["hookSpecificOutput"]), {"hookEventName", "additionalContext"})
        self.assertEqual(first["hookSpecificOutput"]["hookEventName"], "Stop")
        self.assertNotIn("\n", first["hookSpecificOutput"]["additionalContext"])
        self.assertIsNone(self.stop())                                              # the same state: not repeated
        self.assertIsNone(self.stop(session="other"))                               # a session that edited nothing
        self.assertEqual(telemetry("stop_gate_warn"), 1)

    def test_strict_blocks_once_with_the_documented_shape(self):
        self.edit("app.py", "def price():\n    return 2\n")
        blocked = self.stop(profile="strict")
        self.assertEqual(set(blocked), {"decision", "reason"})
        self.assertEqual(blocked["decision"], "block")
        self.assertIn("verify", blocked["reason"])
        self.assertIsNone(self.stop(profile="strict"))
        self.assertEqual(telemetry("stop_gate_block"), 1)

    def test_green_verification_silences_it(self):
        self.edit("app.py", "def price():\n    return 2\n")
        verified(self.repo)
        self.assertIsNone(self.stop(profile="strict"))

    def test_minimal_profile_bypass_variable_and_running_tests_stay_silent(self):
        self.edit("app.py", "def price():\n    return 2\n")
        self.assertIsNone(self.stop(profile="minimal"))
        self.assertIsNone(self.stop(profile="strict", background_tasks=[{"type": "shell", "status": "running", "command": "pytest -q"}]))
        with mock.patch.dict(os.environ, {"KERNO_ALLOW_UNVERIFIED": "1"}):
            self.assertIsNone(self.stop(profile="strict"))
        self.assertEqual(telemetry("stop_gate_bypass"), 1)


class BlobGateTest(Env):
    def repo_with(self, name="shop", newline="\n", config=()):
        repo = make_repo(self.tmp, name, {"seed.txt": "x\n"})
        for key, value in config:
            git(repo, "config", key, value)
        write(repo, "a.py", "A = 1\n", newline)
        write(repo, "b.py", "B = 1\n", newline)
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "code")
        return repo

    def staged_before_previous_commit(self, repo, newline="\n"):
        """a.py is changed outside the agent, another file is committed (HEAD moves), only then a.py is added by hand."""
        write(repo, "a.py", "A = 2  # never run\n", newline)
        write(repo, "b.py", "B = 2\n", newline)
        git(repo, "add", "b.py")
        git(repo, "commit", "-q", "-m", "b only")
        git(repo, "add", "a.py")

    def test_catches_what_timestamps_miss_without_starting_a_process(self):
        repo = self.repo_with()
        verified(repo)
        self.staged_before_previous_commit(repo)
        with mock.patch.object(gate, "verified_blobs", return_value={}):
            self.assertIsNone(gate.verdict(repo))                                   # the time-based gate alone does not see it
        with mock.patch.object(subprocess, "Popen", side_effect=AssertionError("the gate started a process")):
            kind, reason = gate.verdict(repo)
        self.assertEqual(kind, "STALE_EVIDENCE")
        self.assertIn("a.py", reason)

    def test_crlf_checkout_with_autocrlf_has_no_false_alarm(self):
        repo = self.repo_with(newline="\r\n", config=(("core.autocrlf", "true"),))
        write(repo, "a.py", "A = 3\nC = 4\n", "\r\n")
        write(repo, "new_module.py", "N = 1\n", "\r\n")                              # untracked while the checks ran
        verified(repo)
        git(repo, "add", "-A")
        self.assertIsNone(gate.verdict(repo))
        self.assertEqual(gate.unverified_staged(repo, os.path.join(repo, ".git"), gate.verified_blobs(project.resolve(repo))), [])
        write(repo, "a.py", "A = 5\n", "\r\n")
        git(repo, "add", "a.py")
        self.assertIn("a.py", gate.verdict(repo)[1])

    def test_committed_content_is_not_treated_as_staged_even_when_packed(self):
        repo = self.repo_with()
        verified(repo)
        write(repo, "a.py", "A = 9\n")
        git(repo, "commit", "-q", "-am", "arrived by commit, merge or pull")
        git(repo, "gc", "-q")
        snapshot = gate.verified_blobs(project.resolve(repo))
        gitdir = os.path.join(repo, ".git")
        self.assertEqual(gate.unverified_staged(repo, gitdir, snapshot), [])
        write(repo, "a.py", "A = 10\n")
        git(repo, "add", "a.py")
        self.assertEqual(gate.unverified_staged(repo, gitdir, snapshot), ["a.py"])

    def test_a_database_without_blob_ids_keeps_the_old_behaviour(self):
        repo = self.repo_with()
        self.assertEqual(gate.verified_blobs(project.resolve(repo)), {})

    def test_both_ways_of_bypassing_the_commit_gate_are_counted(self):
        repo = self.repo_with()
        evidence.record_edit(write(repo, "a.py", "A = 7\n"), repo)
        payload = {"cwd": repo}
        self.assertIsNotNone(pre_tool.commit_gate(payload, "git commit -m x"))
        self.assertIsNone(pre_tool.commit_gate(payload, "KERNO_ALLOW_UNVERIFIED=1 git commit -m x"))
        with mock.patch.dict(os.environ, {"KERNO_ALLOW_UNVERIFIED": "1"}):
            self.assertIsNone(pre_tool.commit_gate(payload, "git commit -m x"))
        self.assertEqual(telemetry("evidence_bypass"), 2)


class ContinuityTest(Env):
    def setUp(self):
        super().setUp()
        self.repo = make_repo(self.tmp, "shop", {"app.py": "X = 1\n"})

    def save_spec(self):
        done = self.kerno("spec", "save", "checkout", "--summary", "Rebuild the checkout flow. " * 60, "--files", "app.py", cwd=self.repo)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_subagent_gets_a_small_anchor_only_with_an_active_spec(self):
        quiet = self.hook("subagent-start", {"cwd": self.repo, "agent_type": "Explore", "agent_id": "a1"})
        self.assertEqual((quiet.returncode, quiet.stdout), (0, b""))
        self.save_spec()
        evidence.record_edit(os.path.join(self.repo, "app.py"), self.repo)
        done = self.hook("subagent-start", {"cwd": self.repo, "agent_type": "Explore", "agent_id": "a1"})
        out = json.loads(done.stdout)["hookSpecificOutput"]
        self.assertEqual(out["hookEventName"], "SubagentStart")
        text = out["additionalContext"]
        self.assertLessEqual(len(text), 600)
        for needle in ("checkout", "verify", "app.py"):
            self.assertIn(needle, text)

    def test_after_compaction_spec_and_proof_state_come_back_through_session_start(self):
        self.save_spec()
        evidence.record_edit(write(self.repo, "app.py", "X = 2\n"), self.repo)
        silent = self.hook("post-compact", {"cwd": self.repo, "trigger": "auto", "compact_summary": "..."})
        self.assertEqual((silent.returncode, silent.stdout), (0, b""))                  # PostCompact output would reach nobody
        owner = project.resolve(self.repo, use_cache=False)
        from kerno.memory import specs
        block = lifecycle.continuity(owner, "kerno", specs.render_active(owner.repo_id, "kerno", branch=owner.branch))
        self.assertLessEqual(len(block), 1200)
        self.assertIn("checkout", block)
        self.assertIn("[kerno state]", block)
        started = self.hook("session-start", {"cwd": self.repo, "source": "compact", "session_id": "s1"})
        text = started.stdout.decode("utf-8")
        self.assertIn("[kerno spec]", text)
        self.assertIn("[kerno state]", text)
        self.assertLessEqual(len(text), 3500)
        cleared = self.hook("session-start", {"cwd": self.repo, "source": "clear", "session_id": "s1"})
        self.assertEqual(cleared.stdout, b"")


class FocusNoteTest(Env):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": self.user_home, "ANTHROPIC_MODEL": "", "KERNO_CONTEXT_WINDOW": "",
                                               "KERNO_WINDOW_TOKENS": "", "CLAUDE_CODE_DISABLE_1M_CONTEXT": ""})
        patcher.start()
        self.addCleanup(patcher.stop)

    def advise(self, tokens, model="claude-sonnet-5-5", session="f1"):
        return pressure.advise({"session_id": session, "context_tokens": tokens, "model": model, "tool_name": "Bash"})

    def test_one_calm_note_just_past_200k_on_a_1m_window(self):
        self.assertIsNone(self.advise(151_000))
        self.assertIsNone(self.advise(170_000))
        note = self.advise(205_000)
        self.assertEqual(note, "[kerno] Context ~205K / 1M (20%) — consider /clear or kerno session save before switching tasks.")
        self.assertIsNone(self.advise(215_000))
        pressure.forget("f1")                                                        # compaction does not make it speak again
        self.assertIsNone(self.advise(206_000))
        self.assertIsNone(self.advise(600_000, session="seen-late"))

    def test_200k_models_keep_their_window(self):
        for model in ("claude-sonnet-4-5-20250929", "claude-opus-4-5-20251101"):
            self.assertEqual(pressure.window_tokens(150_000, model), 200_000)
        self.assertNotIn("1M", self.advise(200_000, model="claude-sonnet-4-5-20250929", session="small") or "")


class FieldReportTest(Env):
    def test_latency_friction_savings_and_command_use_from_local_data_only(self):
        for number in range(1, 101):
            fieldlog.append("hook", "pre-tool", float(number))
        fieldlog.append("cli", "verify")
        fieldlog.append("cli", "verify")
        for component, action, count in (("stop", "stop_gate_warn", 3), ("pre_tool", "evidence_block", 1), ("pre_tool", "evidence_bypass", 1),
                                         ("post_tool", "code_read_whole", 2)):
            for _ in range(count):
                db.record_telemetry(component, action)
        db.record_telemetry("post_tool", "compress", bytes_in=5000, bytes_out=1000)
        target = make_repo(self.tmp, "watched")
        before = sorted(os.listdir(target))
        done = self.kerno("report", "--field", "--target", target, "--json")
        self.assertEqual(done.returncode, 0, done.stderr)
        report = json.loads(done.stdout)
        self.assertEqual((report["hook_calls"]["total"], report["hook_calls"]["p50_ms"], report["hook_calls"]["p95_ms"]), (100, 50.0, 95.0))
        self.assertEqual(report["gates"]["stop_gate_warn"], 3)
        self.assertEqual(report["friction_rate"], 0.2)
        self.assertEqual((report["savings"]["fold_bytes_saved"], report["savings"]["code_reads_passed_whole"]), (4000, 2))
        self.assertEqual(report["commands"], {"verify": 2, "report": 1})
        self.assertIn("demo", report["never_used"])
        self.assertEqual(sorted(os.listdir(target)), before)                       # nothing is written into the target
        text = field.render(report)
        self.assertIn("never used", text)

    def test_every_hook_call_is_counted_and_big_code_reads_are_noted(self):
        repo = make_repo(self.tmp, "reads", {"big.py": "x = 1\n" * 900})
        out = {"stdout": "x = 1\n" * 900, "stderr": ""}
        done = self.hook("post-tool", {"tool_name": "Bash", "cwd": repo, "session_id": "r1", "tool_input": {"command": "cat big.py"}, "tool_response": out})
        self.assertEqual((done.returncode, done.stdout), (0, b""))
        self.assertEqual(telemetry("code_read_whole"), 1)
        self.assertEqual([(kind, name) for _w, kind, name, _ms, _r in fieldlog.read(0)], [("hook", "post-tool")])


class PublicTreeTest(unittest.TestCase):
    def test_turkish_notes_are_gone_and_the_readme_shows_the_real_clone_command(self):
        for name in ("DURUM.md", "KANITLAR.md"):
            self.assertFalse(os.path.exists(os.path.join(ROOT, "docs", name)), name)
        with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as fh:
            readme = fh.read()
        self.assertIn("git clone https://github.com/" + "BFT" + "YYR/kerno.git", readme)
        self.assertNotIn("KANITLAR", readme)

    def test_new_events_are_registered_and_shipped(self):
        for event in ("Stop", "SubagentStart", "PostCompact"):
            self.assertIn(event, hookconfig.render()["hooks"])
            self.assertNotIn(event, hookconfig.render(profile="minimal")["hooks"])


if __name__ == "__main__":
    unittest.main()
