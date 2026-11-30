import multiprocessing as mp
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from kerno import platform_io  # noqa: E402


def worker(args):
    path, ident, count = args
    payload = (b"%03d|" % ident) * 2000            # 8 KB, distinct per worker: a torn write would mix idents
    errors = 0
    for _ in range(count):
        try:
            platform_io.atomic_write_bytes(path, payload)
        except OSError:
            errors += 1
    return errors


class AtomicWriteTest(unittest.TestCase):
    @staticmethod
    def _read(path):
        with open(path, "rb") as fh:
            return fh.read()

    def test_200_parallel_writes_zero_errors_no_torn_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "state.json")
            with mp.get_context("spawn").Pool(8) as pool:
                errors = sum(pool.map(worker, [(target, i, 25) for i in range(8)]))     # 8 x 25 = 200 writes
            self.assertEqual(errors, 0)
            with open(target, "rb") as fh:
                data = fh.read()
            idents = {data[i:i + 4] for i in range(0, len(data), 4)}
            self.assertEqual(len(idents), 1, "file is a mix of two writers (torn write)")
            self.assertEqual(len(data), 8000)
            self.assertEqual([f for f in os.listdir(tmp) if f.endswith(".tmp")], [])      # no temp leftovers

    def test_bytes_pass_through_crlf_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "a.txt")
            platform_io.atomic_write_bytes(target, b"a\r\nb\r\n")
            self.assertEqual(self._read(target), b"a\r\nb\r\n")
            platform_io.atomic_write_text(target, "ç\nğ")
            self.assertEqual(self._read(target), "ç\nğ".encode("utf-8"))

    def test_creates_missing_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "x", "y", "z.bin")
            platform_io.atomic_write_bytes(target, b"1")
            self.assertTrue(os.path.exists(target))

    def test_setup_utf8_never_raises(self):
        failed = platform_io.setup_utf8()
        self.assertIsInstance(failed, list)
        self.assertTrue(set(failed) <= {"stdin", "stdout", "stderr"})


if __name__ == "__main__":
    unittest.main()
