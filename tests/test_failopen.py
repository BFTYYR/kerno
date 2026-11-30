import io
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from kerno.hooks import dispatcher, pre_tool  # noqa: E402


class FailOpenTest(unittest.TestCase):
    def test_internal_error_exits_0_and_leaves_a_breadcrumb(self):
        """Fail-open must not mean fail-silent: a broken guard that allows everything has to be discoverable (`doctor` reads this file)."""
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"KERNO_HOME": tmp}):
            with mock.patch.object(pre_tool, "handle", side_effect=RuntimeError("boom")), mock.patch("sys.stdin", io.StringIO('{"tool_name": "Bash"}')):
                self.assertEqual(dispatcher.main(["kerno", "pre-tool"]), 0)
            with open(os.path.join(tmp, "hook_errors.log"), encoding="utf-8") as fh:
                line = fh.read()
            self.assertIn("pre-tool", line)
            self.assertIn("RuntimeError: boom", line)

    def test_breadcrumb_log_is_capped(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"KERNO_HOME": tmp}):
            path = os.path.join(tmp, "hook_errors.log")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("x" * 70000)
            dispatcher._breadcrumb("pre-tool", ValueError("again"))
            self.assertLess(os.path.getsize(path), 1000)


if __name__ == "__main__":
    unittest.main()
