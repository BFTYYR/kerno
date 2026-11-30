import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from kerno.shield import guard  # noqa: E402


def bash(cmd, profile="standard"):
    v = guard.evaluate("Bash", {"command": cmd}, profile)
    return v.kind if v else None


class BashGuardTest(unittest.TestCase):
    def test_deny_tier(self):
        for cmd in ("rm -rf /", "rm -rf ~", "rm -rf ~/", "rm -fr /*", "sudo rm -rf --no-preserve-root /", "rm -rf $HOME",
                    "git push --force origin main", "git push origin master --force", "git push -f origin main",
                    "docker volume rm vale_data", "docker volume prune", "docker compose down -v", "docker-compose down --volumes",
                    "docker system prune -a --volumes", "Remove-Item -Recurse -Force C:\\", "rd /s /q C:\\",
                    'bash -c "rm -rf /"', "echo hi && rm -rf /"):
            self.assertEqual(bash(cmd), "deny", cmd)

    def test_ask_tier_and_minimal_profile(self):
        for cmd in ("git reset --hard HEAD~1", "git clean -fdx", "sqlite3 a.db 'DROP TABLE users'", "psql -c \"DROP DATABASE prod\""):
            self.assertEqual(bash(cmd), "ask", cmd)
            self.assertIsNone(bash(cmd, "minimal"), cmd)

    def test_legitimate_commands_pass(self):
        for cmd in ("rm -rf ./build", "rm -rf node_modules", "rm -rf /tmp/kerno-test", "rm -rf ~/project/dist", "docker compose down",
                    "git push --force-with-lease origin main", "git push origin feature -f", "git push origin main", "git reset --soft HEAD~1",
                    'git commit -m "docs: never run rm -rf / or docker compose down -v"', "echo 'see .env for config'", "ls -la",
                    "cat .env.example", "git add .env.example", "python -m pytest -q", "echo çğışöü"):
            self.assertIsNone(bash(cmd), cmd)

    def test_secret_file_reading_is_denied(self):
        for cmd in ("cat .env", "type .env", "Get-Content .env.production", "grep -r KEY .env", "head -5 ~/.ssh/id_rsa", "cat server.pem",
                    "cp .env /tmp/x", "echo ok; cat .env"):
            self.assertEqual(bash(cmd), "deny", cmd)


class PathGuardTest(unittest.TestCase):
    def test_secret_paths(self):
        self.assertEqual(guard.evaluate("Read", {"file_path": "/repo/.env"}).kind, "deny")
        self.assertEqual(guard.evaluate("Write", {"file_path": "/repo/.env"}).kind, "ask")
        self.assertEqual(guard.evaluate("Edit", {"file_path": "C:/x/id_rsa"}).kind, "ask")
        self.assertIsNone(guard.evaluate("Read", {"file_path": "/repo/.env.example"}))
        self.assertIsNone(guard.evaluate("Edit", {"file_path": "/repo/src/app.py"}))

    def test_read_size_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            big, small = os.path.join(tmp, "big.log"), os.path.join(tmp, "small.log")
            with open(big, "wb") as fh:
                fh.write(b"x" * (121 * 1024))
            with open(small, "wb") as fh:
                fh.write(b"x" * (119 * 1024))
            with open(os.path.join(tmp, "p.png"), "wb") as fh:
                fh.write(b"x" * (200 * 1024))
            v = guard.evaluate("Read", {"file_path": big})
            self.assertEqual(v.kind, "deny")
            self.assertIn("121 KB", v.reason)
            self.assertIsNone(guard.evaluate("Read", {"file_path": big, "limit": 100}))
            self.assertIsNone(guard.evaluate("Read", {"file_path": big, "offset": 5}))
            self.assertIsNone(guard.evaluate("Read", {"file_path": small}))
            self.assertIsNone(guard.evaluate("Read", {"file_path": os.path.join(tmp, "p.png")}))      # images render natively
            self.assertIsNone(guard.evaluate("Read", {"file_path": big}, "minimal"))
            self.assertIsNone(guard.evaluate("Read", {"file_path": os.path.join(tmp, "missing.txt")}))

    def test_other_tools_untouched(self):
        self.assertIsNone(guard.evaluate("Grep", {"pattern": "x"}))
        self.assertIsNone(guard.evaluate("Bash", {}))


if __name__ == "__main__":
    unittest.main()
