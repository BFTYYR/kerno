import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
ENTRY = os.path.join(ROOT, "bin", "kerno_hook.py")
RUN_HOME = ""


def run(event, payload, env_extra=None, raw=None):
    env = dict(os.environ, KERNO_HOME=RUN_HOME, **(env_extra or {}))
    stdin = raw if raw is not None else json.dumps(payload)
    return subprocess.run([sys.executable, "-I", "-S", ENTRY, event], input=stdin.encode("utf-8"), capture_output=True, env=env, timeout=30)


class HookProcessTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        global RUN_HOME
        cls._tmp = tempfile.TemporaryDirectory()
        RUN_HOME = cls._tmp.name           # telemetry goes to a temp dir, never to the real ~/.kerno

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def call(self, tool, tool_input, mode="default", **kw):
        return run("pre-tool", {"hook_event_name": "PreToolUse", "permission_mode": mode, "tool_name": tool, "tool_input": tool_input}, **kw)

    def test_deny_is_exit_2_with_stderr_reason(self):
        r = self.call("Bash", {"command": "rm -rf /"})
        self.assertEqual(r.returncode, 2)
        self.assertIn("Kerno shield", r.stderr.decode("utf-8"))
        self.assertEqual(r.stdout, b"")

    def test_ask_is_json_on_stdout_exit_0(self):
        r = self.call("Bash", {"command": "git reset --hard HEAD~1"})
        self.assertEqual(r.returncode, 0)
        out = json.loads(r.stdout.decode("utf-8"))["hookSpecificOutput"]
        self.assertEqual((out["hookEventName"], out["permissionDecision"]), ("PreToolUse", "ask"))

    def test_pass_is_silent(self):
        r = self.call("Bash", {"command": "python -m pytest -q"})
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, b"", b""))

    def test_auto_mode_never_emits_updated_input(self):
        """The Auto Mode double-turn bug: a hook-edited call is denied after classifier review. Kerno has no code path that edits input."""
        for cmd in ("rm -rf /", "git reset --hard", "ls", "cat .env", "git status"):
            for mode in ("auto", "default", "acceptEdits", "plan", "bypassPermissions"):
                r = self.call("Bash", {"command": cmd}, mode=mode)
                self.assertNotIn(b"updatedInput", r.stdout + r.stderr, (cmd, mode))
                self.assertIn(r.returncode, (0, 2))

    def test_fail_open_on_garbage_input(self):
        for raw in ("", "not json", "[1,2,3]", "null", '{"tool_name": 5, "tool_input": "x"}', "��"):
            r = run("pre-tool", None, raw=raw)
            self.assertEqual(r.returncode, 0, raw)

    def test_unknown_event_is_a_noop(self):
        self.assertEqual(run("session-start", {}).returncode, 0)

    def test_turkish_characters_on_stdin(self):
        r = self.call("Bash", {"command": 'echo "çalışıyor ğüşiöÇ İ"'})
        self.assertEqual(r.returncode, 0)

    def test_profile_minimal_skips_ask_tier(self):
        r = self.call("Bash", {"command": "git reset --hard"}, env_extra={"KERNO_PROFILE": "minimal"})
        self.assertEqual((r.returncode, r.stdout), (0, b""))

    def test_latency_is_sane(self):
        """Informational budget check (real numbers are printed). Python's own start-up is the floor; Kerno should add little."""
        def median_ms(argv, payload):
            times = []
            for _ in range(15):
                t = time.perf_counter()
                subprocess.run(argv, input=payload, capture_output=True, env=dict(os.environ, KERNO_HOME=RUN_HOME), timeout=30)
                times.append((time.perf_counter() - t) * 1000)
            return statistics.median(times)
        bash_payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls"}}).encode()
        read_payload = json.dumps({"tool_name": "Read", "tool_input": {"file_path": ENTRY}}).encode()
        floor = median_ms([sys.executable, "-I", "-S", "-c", "pass"], b"")
        bash_ms = median_ms([sys.executable, "-I", "-S", ENTRY, "pre-tool"], bash_payload)
        read_ms = median_ms([sys.executable, "-I", "-S", ENTRY, "pre-tool"], read_payload)
        print("\n[latency ms, median of 15] python -I floor=%.0f  pre-tool(Bash)=%.0f  pre-tool(Read)=%.0f" % (floor, bash_ms, read_ms), file=sys.stderr)
        self.assertLess(bash_ms, 500)
        self.assertLess(read_ms, 500)


if __name__ == "__main__":
    unittest.main()
