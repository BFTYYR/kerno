import multiprocessing as mp
import os
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from kerno import db  # noqa: E402


def worker(args):
    path, n = args
    ok = 0
    for i in range(n):
        ok += bool(db.record_telemetry("pre_tool", "block", path=path, bytes_in=i))
    return ok


class DbTest(unittest.TestCase):
    def test_pragmas_and_migration(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = db.connect(os.path.join(tmp, "k.sqlite"))
            try:
                self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], db.LATEST)
                self.assertEqual(conn.execute("PRAGMA busy_timeout").fetchone()[0], db.BUSY_TIMEOUT_MS)
            finally:
                conn.close()

    def test_fts5_available_for_later_phases(self):
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE VIRTUAL TABLE t USING fts5(x)")        # phase 2 (run/search) depends on this
        conn.execute("INSERT INTO t(x) VALUES ('needle in text')")
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM t WHERE t MATCH 'needle'").fetchone()[0], 1)
        conn.close()

    def test_8_processes_first_run_concurrently_no_locked_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "k.sqlite")
            with mp.get_context("spawn").Pool(8) as pool:
                written = sum(pool.map(worker, [(path, 10)] * 8))
            self.assertEqual(written, 80)
            conn = db.connect(path)
            try:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM telemetry_events").fetchone()[0], 80)
            finally:
                conn.close()

    def test_telemetry_never_raises(self):
        self.assertFalse(db.record_telemetry("x", "y", path=os.path.join(tempfile.gettempdir(), "no_such_dir_kerno", "a", "k.sqlite")))


if __name__ == "__main__":
    unittest.main()
