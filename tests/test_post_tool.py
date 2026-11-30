import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(__file__)
ROOT = os.path.abspath(os.path.join(HERE, ".."))
ENTRY = os.path.join(ROOT, "bin", "kerno_hook.py")
sys.path.insert(0, HERE)

from test_summarizers import FAKE_KEY, unittest_output  # noqa: E402

RUN_HOME = ""


def post(stdout, command="python -m unittest", tool="Bash", env_extra=None, **resp_extra):
    resp = dict({"stdout": stdout, "stderr": "", "interrupted": False, "isImage": False, "noOutputExpected": False}, **resp_extra)
    payload = {"hook_event_name": "PostToolUse", "permission_mode": "default", "tool_name": tool, "tool_input": {"command": command}, "tool_response": resp}
    env = dict(os.environ, KERNO_HOME=RUN_HOME)
    env.update(env_extra or {})
    return subprocess.run([sys.executable, "-I", "-S", ENTRY, "post-tool"], input=json.dumps(payload).encode("utf-8"), capture_output=True, env=env, timeout=30)


def updated(result):
    return json.loads(result.stdout.decode("utf-8"))["hookSpecificOutput"]["updatedToolOutput"]


class PostToolTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        global RUN_HOME
        cls._tmp = tempfile.TemporaryDirectory()
        RUN_HOME = cls._tmp.name

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_big_failing_run_is_shrunk_and_keeps_exit_code_and_response_shape(self):
        raw = unittest_output() + "\nEXIT_CODE=1"
        r = post(raw)
        self.assertEqual((r.returncode, r.stderr), (0, b""))
        out = updated(r)
        self.assertLess(len(out["stdout"]), len(raw) * 0.2)
        for must in ("FAIL: test_math", "AssertionError: 1 != 2", "EXIT_CODE=1"):
            self.assertIn(must, out["stdout"])
        self.assertEqual(set(out), {"stdout", "stderr", "interrupted", "isImage", "noOutputExpected"})     # shape must match the tool's
        self.assertNotIn(b"updatedInput", r.stdout)

    def test_exit_code_line_survives_even_when_a_summarizer_drops_the_tail(self):
        raw = "\n".join("compiling %d" % i for i in range(1500)) + "\nEXIT_CODE=2"
        self.assertIn("EXIT_CODE=2", updated(post(raw, "make"))["stdout"])

    def test_small_clean_output_is_untouched_and_silent(self):
        r = post("hello\nworld\nEXIT_CODE=0")
        self.assertEqual((r.returncode, r.stdout), (0, b""))

    def test_small_output_with_a_secret_is_redacted(self):
        out = updated(post("OPENAI_API_KEY=%s\nok" % FAKE_KEY, "env"))
        self.assertNotIn(FAKE_KEY, out["stdout"])

    def test_footer_names_the_unfold_command_and_the_raw_line_is_really_retrievable(self):
        import re
        lines = ["compiling module %d" % i for i in range(1500)]
        lines[900] = "ERROR: linker exploded MARKER_9000"
        home = tempfile.mkdtemp()
        r = post("\n".join(lines) + "\nEXIT_CODE=0", "make", env_extra={"KERNO_HOME": home})
        text = updated(r)["stdout"]
        self.assertIn("MARKER_9000", text)                                  # critical lines are rescued into the summary itself
        match = re.search(r'unfold: (.+?) query "<term>" --id (\d+)', text)
        self.assertIsNotNone(match, text[-300:])
        run_id = match.group(2)
        cli = os.path.join(ROOT, "bin", "kerno_cli.py")
        got = subprocess.run([sys.executable, "-I", "-S", cli, "query", "--id", run_id, "--lines", "901-901"], capture_output=True, timeout=30,
                             env=dict(os.environ, KERNO_HOME=home))
        self.assertIn("L901: ERROR: linker exploded MARKER_9000", got.stdout.decode("utf-8"))
        hidden = subprocess.run([sys.executable, "-I", "-S", cli, "query", "module 700", "--id", run_id], capture_output=True, timeout=30,
                                env=dict(os.environ, KERNO_HOME=home))
        self.assertIn("compiling module 700", hidden.stdout.decode("utf-8"))      # a line the summary dropped comes back from the store

    def test_oversized_output_regime_header_first_digest_under_the_preview_budget_and_full_file_indexed(self):
        """Claude Code saves >~30K outputs to a file and shows the model ~2 KB of the hook text; the hook itself only receives the first 30K chars."""
        import re
        lines = ["step %04d: processing batch and writing artifacts to disk" % i for i in range(1100)]
        lines[1000] = "step 1000: orchid-742 anomaly observed (beyond the first 30K chars)"
        lines[300] = "ERROR: disk almost full"
        full = "\n".join(lines) + "\nEXIT_CODE=0"
        home = tempfile.mkdtemp()
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as fh:
            fh.write(full)
        self.addCleanup(os.unlink, fh.name)
        r = post(full[:30000], "python deep.py", env_extra={"KERNO_HOME": home}, persistedOutputPath=fh.name, persistedOutputSize=len(full))
        text = updated(r)["stdout"]
        self.assertTrue(text.startswith("[kerno:"), text[:80])                      # header FIRST: the tail would be cut off in the preview
        self.assertLess(len(text), 2000)
        self.assertIn("->%d bytes" % len(text.encode("utf-8")), text.splitlines()[0])      # the header reports what the model actually received
        self.assertIn("ERROR: disk almost full", text)
        self.assertIn("EXIT_CODE=0", text)
        self.assertNotIn("orchid", text)
        run_id = re.search(r'--id (\d+)', text).group(1)
        got = subprocess.run([sys.executable, "-I", "-S", os.path.join(ROOT, "bin", "kerno_cli.py"), "query", "orchid-742", "--id", run_id],
                             capture_output=True, timeout=30, env=dict(os.environ, KERNO_HOME=home))
        self.assertIn("L1001: step 1000: orchid-742 anomaly", got.stdout.decode("utf-8"))      # the line the hook never even received

    def test_kerno_own_output_is_never_folded_again(self):
        raw = "\n".join("L%d: some unfolded line of text here" % i for i in range(400))
        self.assertEqual(post(raw, 'kerno query "x" --id 3').stdout, b"")
        self.assertEqual(post(raw, "python bin/kerno_cli.py run -- pytest").stdout, b"")

    def test_things_that_must_not_be_touched(self):
        raw = unittest_output()
        for r in (post(raw, tool="Read"), post(raw, isImage=True), post(raw, interrupted=True), post(raw, env_extra={"KERNO_PROFILE": "minimal"})):
            self.assertEqual((r.returncode, r.stdout), (0, b""))

    def test_threshold_is_configurable(self):
        raw = "\n".join("same line over and over" for _ in range(60))        # ~1.4 KB: below the default 2500
        self.assertEqual(post(raw).stdout, b"")
        self.assertTrue(post(raw, env_extra={"KERNO_COMPRESS_MIN": "500"}).stdout)

    def test_malformed_payloads_fail_open(self):
        for raw in (b"", b"{}", b'{"tool_name": "Bash"}', b'{"tool_name": "Bash", "tool_response": "text"}', b'{"tool_name": "Bash", "tool_response": {"stdout": 5}}'):
            r = subprocess.run([sys.executable, "-I", "-S", ENTRY, "post-tool"], input=raw, capture_output=True, timeout=30, env=dict(os.environ, KERNO_HOME=RUN_HOME))
            self.assertEqual((r.returncode, r.stdout), (0, b""), raw)

    def test_small_clean_output_loads_no_regex_engine(self):
        probe = ("import io,sys\nsys.path.insert(0,%r)\nsys.stdin=io.StringIO(%r)\nfrom kerno.hooks import dispatcher\n"
                 "code=dispatcher.main(['k','post-tool'])\nprint(code,[m for m in ('json','re','enum','sqlite3') if m in sys.modules])")
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls"}, "tool_response": {"stdout": "a\nb\n", "stderr": ""}})
        out = subprocess.run([sys.executable, "-I", "-S", "-c", probe % (os.path.join(ROOT, "src"), payload)], capture_output=True, timeout=30)
        self.assertEqual(out.stdout.decode().strip(), "0 []")


if __name__ == "__main__":
    unittest.main()
