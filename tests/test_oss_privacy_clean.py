"""The account that publishes this repository may appear in exactly one form: the official clone URL. Personal paths and project names stay
forbidden by ``test_v030_apex_workflow.OssPrivacyTest``, which this does not relax."""

import os
import re
import subprocess
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
ACCOUNT = "BFT" + "YYR"                                         # built from pieces so that this file does not contain what it forbids
OFFICIAL = "https://github.com/%s/kerno.git" % ACCOUNT


class OfficialUrlOnlyTest(unittest.TestCase):
    def test_account_name_appears_only_inside_the_official_clone_url(self):
        listed = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, timeout=60)
        if listed.returncode != 0:
            self.skipTest("not a git checkout")
        bad = []
        for name in listed.stdout.decode("utf-8").split("\0"):
            path = os.path.join(ROOT, name)
            if not name or not os.path.isfile(path):
                continue
            with open(path, "rb") as fh:
                text = fh.read().decode("utf-8", errors="replace")
            for number, line in enumerate(text.splitlines(), 1):
                if re.search(ACCOUNT, line.replace(OFFICIAL, ""), re.IGNORECASE):
                    bad.append("%s:%d" % (name, number))
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
