import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from kerno.runner import summarizers as sm  # noqa: E402

FAKE_KEY = "sk-" + "a1B2c3D4" * 4


def unittest_output(passing=400):
    return "\n".join(["test_case_%d (module.Tests) ... ok" % i for i in range(passing)] + [
        "======================================================================",
        "FAIL: test_math (module.Tests)", "----------------------------------------------------------------------",
        "Traceback (most recent call last):", '  File "module.py", line 3, in test_math', "    self.assertEqual(1, 2)", "AssertionError: 1 != 2", "",
        "Ran %d tests in 1.2s" % (passing + 1), "", "FAILED (failures=1)"])


def pytest_output(passing=300):
    lines = ["============================= test session starts =============================", "collected %d items" % (passing + 1)]
    lines += ["tests/test_a.py::test_ok_%d PASSED [%3d%%]" % (i, i * 100 // passing) for i in range(passing)]
    lines += ["================================== FAILURES ===================================", "_______________________________ test_boom ________________________________",
              "    def test_boom():", ">       assert add(1, 1) == 3", "E       assert 2 == 3", "tests/test_a.py:9: AssertionError",
              "=========================== short test summary info ============================", "FAILED tests/test_a.py::test_boom - assert 2 == 3",
              "========================= 1 failed, %d passed in 2.10s =========================" % passing]
    return "\n".join(lines)


class SummarizerTest(unittest.TestCase):
    def test_unittest_big_run_shrinks_and_keeps_every_failure_detail(self):
        text = unittest_output()
        r = sm.compress(text, "python -m unittest discover", frame=False)
        self.assertEqual(r.kind, "unittest")
        self.assertTrue(r.compressed)
        self.assertGreaterEqual(r.saved_ratio, 0.85)
        for must in ("FAIL: test_math", "AssertionError: 1 != 2", "Ran 401 tests", "FAILED (failures=1)"):
            self.assertIn(must, r.text)

    def test_pytest_big_run_shrinks_and_keeps_failures(self):
        r = sm.compress(pytest_output(), "python -m pytest -q", frame=False)
        self.assertEqual(r.kind, "pytest")
        self.assertGreaterEqual(r.saved_ratio, 0.85)
        for must in ("FAILED tests/test_a.py::test_boom", "assert 2 == 3", "1 failed, 300 passed"):
            self.assertIn(must, r.text)

    def test_critical_line_in_the_middle_of_noise_is_never_lost(self):
        lines = ["compiling module %d" % i for i in range(1500)]
        lines[700] = "ERROR: linker exploded at object 700"
        lines[1100] = "Traceback (most recent call last):"
        r = sm.compress("\n".join(lines), "make", frame=False)
        self.assertIn("ERROR: linker exploded at object 700", r.text)
        self.assertIn("Traceback (most recent call last):", r.text)
        self.assertGreater(r.saved_ratio, 0.5)

    def test_repeated_lines_are_folded_with_a_count(self):
        r = sm.compress("\n".join(["waiting for service..."] * 800 + ["ready"]), "wait", frame=False)
        self.assertIn("×800", r.text)
        self.assertIn("ready", r.text)

    def test_secrets_are_redacted_even_when_nothing_else_changes(self):
        r = sm.compress("config loaded\nOPENAI=%s\ndone" % FAKE_KEY, "env", frame=False)
        self.assertTrue(r.compressed)
        self.assertNotIn(FAKE_KEY, r.text)

    def test_ratio_gate_returns_the_original_when_saving_is_small(self):
        text = "\n".join("distinct line number %d with unique words %d" % (i, i * 7919) for i in range(20))
        r = sm.compress(text, "echo", frame=False)
        self.assertFalse(r.compressed)
        self.assertEqual(r.text, text)

    def test_frame_flag(self):
        text = unittest_output()
        self.assertIn(sm.OPEN, sm.compress(text, "python -m unittest", frame=True).text)
        self.assertNotIn(sm.OPEN, sm.compress(text, "python -m unittest", frame=False).text)

    def test_multi_language_kinds_are_detected(self):
        tsc = "\n".join(["src/a.ts(%d,5): error TS2322: Type 'string' is not assignable to type 'number'." % i for i in range(60)] + ["Found 60 errors."])
        self.assertEqual(sm.compress(tsc, "npx tsc", frame=False).kind, "tsc")
        go = "\n".join(["ok  \tpkg/p%d\t0.01s" % i for i in range(100)] + ["--- FAIL: TestX (0.00s)", "FAIL\tpkg/bad\t0.02s"])
        r = sm.compress(go, "go test ./...", frame=False)
        self.assertEqual(r.kind, "go_test")
        self.assertIn("--- FAIL: TestX", r.text)


if __name__ == "__main__":
    unittest.main()
