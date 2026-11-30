import contextlib
import io
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.dirname(__file__))

from kerno import db  # noqa: E402
from kerno.runner import executor, search, store  # noqa: E402
from test_summarizers import FAKE_KEY  # noqa: E402

CLI = os.path.join(ROOT, "bin", "kerno_cli.py")


def py(code):
    return [sys.executable, "-c", code]


def run_capture(argv, **kw):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = executor.run(argv=argv, **kw)
    return code, buf.getvalue()


class TempDbCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self._tmp.name, "k.sqlite")

    def tearDown(self):
        self._tmp.cleanup()


class ExecutorTest(TempDbCase):
    def test_exit_code_is_preserved_exactly(self):
        for want in (0, 1, 3, 128):
            code, _ = run_capture(py("import sys; sys.exit(%d)" % want), path=self.db)
            self.assertEqual(code, want)

    def test_small_output_is_printed_untouched_without_a_footer_but_the_run_is_recorded(self):
        """Phase 4 changed this on purpose: every run is recorded (exit code = evidence for instincts), a short one just prints no footer."""
        code, out = run_capture(py("print('hello'); import sys; print('warn', file=sys.stderr)"), path=self.db)
        self.assertEqual(code, 0)
        self.assertIn("hello", out)
        self.assertIn("warn", out)                               # stderr merged into the stream
        self.assertNotIn("[kerno run", out)                      # nothing was folded: no footer
        conn = sqlite3.connect(self.db)
        try:
            self.assertEqual(conn.execute("SELECT exit_code, source FROM command_runs").fetchall(), [(0, "run")])
        finally:
            conn.close()

    def test_turkish_output_survives(self):
        _, out = run_capture(py("print('çalışıyor ğüşiöÇ İ')"), path=self.db)
        self.assertIn("çalışıyor ğüşiöÇ İ", out)

    def test_big_failing_run_is_folded_keeps_exit_and_failure_detail_and_names_the_unfold_command(self):
        code_src = ("for i in range(400): print('test_case_%d ... ok' % i)\n"
                    "print('FAIL: test_math'); print('AssertionError: 1 != 2'); print('Ran 401 tests'); print('FAILED (failures=1)')\n"
                    "import sys; sys.exit(1)")
        code, out = run_capture(py(code_src), path=self.db, cli="kerno")
        self.assertEqual(code, 1)
        self.assertLess(len(out), 3000)
        self.assertIn("AssertionError: 1 != 2", out)
        match = re.search(r"\[kerno run #(\d+) \| exit=1 \|", out)
        self.assertIsNotNone(match, out)
        self.assertIn('kerno query "<term>" --id %s' % match.group(1), out)

    def test_secrets_never_reach_stdout_or_the_store(self):
        code_src = "for i in range(300): print('line', i, 'filler filler filler filler')\nprint('KEY=' + " + repr(FAKE_KEY) + ")"
        _, out = run_capture(py(code_src), path=self.db)
        self.assertNotIn(FAKE_KEY, out)
        conn = sqlite3.connect(self.db)
        try:
            blob = " ".join(r[0] for r in conn.execute("SELECT content FROM output_chunks"))
        finally:
            conn.close()
        self.assertNotIn(FAKE_KEY, blob)

    def test_timeout_kills_the_process_tree_and_exits_124(self):
        t = time.perf_counter()
        code, out = run_capture(py("import subprocess,sys,time; subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); time.sleep(60)"),
                                path=self.db, timeout=2)
        self.assertEqual(code, 124)
        self.assertLess(time.perf_counter() - t, 20)
        self.assertIn("timed out", out)

    def test_missing_command_is_127_with_a_reason(self):
        code, out = run_capture(["kerno-no-such-binary-xyz"], path=self.db)
        self.assertEqual(code, 127)
        self.assertIn("cannot start", out)

    @unittest.skipUnless(os.name == "nt", "cmd.exe shims are a Windows concern")
    def test_cmd_shim_with_metacharacters_is_refused_not_escaped(self):
        with tempfile.TemporaryDirectory() as tmp:
            shim = os.path.join(tmp, "tool.cmd")
            with open(shim, "w") as fh:
                fh.write("@echo off\r\necho ok\r\n")
            code, out = run_capture([shim, "a&b"], path=self.db)
            self.assertEqual(code, 127)
            self.assertIn("metacharacters", out)
            code, out = run_capture([shim, "fine"], path=self.db)
            self.assertEqual((code, out.strip()), (0, "ok"))


class StoreSearchTest(TempDbCase):
    def _store(self, lines, command="make"):
        return store.save_run(command, 1, "\n".join(lines), 100, "generic", path=self.db)

    def test_unfold_finds_the_exact_hidden_line_and_ranges(self):
        lines = ["compiling module %d" % i for i in range(1000)]
        lines[612] = "linker: undefined reference to flux_capacitor_init in object 612"
        run_id = self._store(lines)
        hit = search.query("flux_capacitor_init", run_id, path=self.db)
        self.assertIn("#%d L613:" % run_id, hit)
        self.assertIn("undefined reference to flux_capacitor_init", hit)
        view = search.lines_view(run_id, 612, 614, path=self.db)
        self.assertEqual(view.splitlines()[1].split(": ", 1)[1], lines[612])
        self.assertEqual(len(view.splitlines()), 3)

    def test_id_filter_and_or_fallback_and_cap(self):
        a = self._store(["alpha beta"] * 30 + ["needle in run a"])
        b = self._store(["gamma delta"] * 30 + ["needle in run b"])
        self.assertIn("run b", search.query("needle", b, path=self.db))
        self.assertNotIn("run a", search.query("needle", b, path=self.db))
        self.assertIn("run a", search.query("needle nonexistentword", a, path=self.db))      # AND fails, OR fallback finds it
        big = self._store(["repeated token line %d with padding text to make it long enough" % i for i in range(2000)])
        self.assertLessEqual(len(search.query("repeated", big, limit=100, path=self.db)), search.MAX_OUT)

    def test_fts_syntax_characters_do_not_break_the_query(self):
        run_id = self._store(["error: foo:bar failed", "plain"] * 20)
        for term in ('foo:bar', '"quoted"', "a AND OR NOT", "x*y", "(paren", "a-b-c", "--flag"):
            self.assertIsInstance(search.query(term, run_id, path=self.db), str)
        self.assertIn("foo:bar", search.query("foo:bar", run_id, path=self.db))

    def test_messages_for_missing_things(self):
        self.assertIn("not found", search.query("x", 99, path=self.db))
        run_id = self._store(["one"])
        self.assertIn("no match", search.query("zzzz", run_id, path=self.db))
        self.assertIn("no lines", search.lines_view(run_id, 50, 60, path=self.db))
        self.assertIn("needs A-B", search.lines_view(run_id, 5, 2, path=self.db))

    def test_only_the_last_50_runs_are_kept_and_fts_stays_in_sync(self):
        first = None
        for i in range(55):
            rid = self._store(["run number %d unique_marker_%d" % (i, i)])
            first = first or rid
        conn = db.connect(self.db)
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM command_runs").fetchone()[0], 50)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM output_chunks").fetchone()[0], 50)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM output_chunks_fts WHERE output_chunks_fts MATCH 'unique_marker_0'").fetchone()[0], 0)
        finally:
            conn.close()
        self.assertIn("not found", search.query("unique_marker_0", first, path=self.db))
        self.assertIn("unique_marker_54", search.query("unique_marker_54", path=self.db))

    def test_store_is_best_effort(self):
        self.assertIsNone(store.save_run("x", 0, "y", 1, "generic", path=os.path.join(self._tmp.name, "no", "such", "dir", "k.sqlite")))


class CliRoundTripTest(unittest.TestCase):
    def test_run_then_query_through_the_real_cli(self):
        with tempfile.TemporaryDirectory() as home:
            env = dict(os.environ, KERNO_HOME=home)
            src = ("for i in range(600): print('build step %d ok' % i)\nprint('NEEDLE_LINE: gamma ray burst detected')\n"
                   "for i in range(600): print('post step %d ok' % i)\nimport sys; sys.exit(2)")
            run = subprocess.run([sys.executable, "-I", "-S", CLI, "run", "--", sys.executable, "-c", src], capture_output=True, env=env, timeout=60)
            out = run.stdout.decode("utf-8")
            self.assertEqual(run.returncode, 2)
            self.assertNotIn("NEEDLE_LINE", out)                                     # folded away
            run_id = re.search(r"\[kerno run #(\d+) ", out).group(1)
            q = subprocess.run([sys.executable, "-I", "-S", CLI, "query", "gamma ray", "--id", run_id], capture_output=True, env=env, timeout=60)
            self.assertEqual(q.returncode, 0)
            self.assertIn("NEEDLE_LINE: gamma ray burst detected", q.stdout.decode("utf-8"))
            lines = subprocess.run([sys.executable, "-I", "-S", CLI, "query", "--id", run_id, "--lines", "601-603"], capture_output=True, env=env, timeout=60)
            self.assertIn("L601: NEEDLE_LINE", lines.stdout.decode("utf-8"))

    def test_cli_usage_errors(self):
        env = dict(os.environ, KERNO_HOME=tempfile.gettempdir())
        self.assertEqual(subprocess.run([sys.executable, "-I", "-S", CLI, "run"], capture_output=True, env=env, timeout=30).returncode, 2)
        self.assertEqual(subprocess.run([sys.executable, "-I", "-S", CLI, "query", "--lines", "1-2"], capture_output=True, env=env, timeout=30).returncode, 2)
        self.assertEqual(subprocess.run([sys.executable, "-I", "-S", CLI, "bogus"], capture_output=True, env=env, timeout=30).returncode, 2)


if __name__ == "__main__":
    unittest.main()
