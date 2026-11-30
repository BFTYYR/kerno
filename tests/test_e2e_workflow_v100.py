"""v1.0.0 field hardening: the whole core workflow through real CLI calls, BuildKit ignore files in ``audit``, and the push gate. Hermetic, no network."""

import json
import os
import subprocess
import sys
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.dirname(__file__))

from kerno import audit  # noqa: E402
from kerno.shield import guard  # noqa: E402
from test_phase4_verify_and_instincts import CLI, ENTRY, Env, git, make_repo  # noqa: E402


def write(root, rel, text):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    return path


class EndToEndTest(Env):
    def setUp(self):
        super().setUp()
        self.user = os.path.join(self.tmp, "userhome")                     # audit, budget and doctor must not see the real ~/.claude
        os.makedirs(self.user)
        self.environ = {k: v for k, v in os.environ.items() if not (k.startswith("KERNO_") or k.endswith("_API_KEY"))}
        self.environ.update(KERNO_HOME=self.home, HOME=self.user, USERPROFILE=self.user)
        self.repo = make_repo(self.tmp, "shop", {
            "pyproject.toml": "[project]\nname='shop'\n", ".gitignore": "__pycache__/\n",
            "shop/__init__.py": "", "shop/price.py": "def total_price(items):\n    return sum(items) - 1\n",
            "check.py": "import sys\nsys.path.insert(0, '.')\nfrom shop.price import total_price\nassert total_price([2, 3]) == 5, 'AssertionError: wrong total'\n"})

    def cli(self, *args, expect=0):
        done = subprocess.run([sys.executable, "-I", "-S", CLI, *args], cwd=self.repo, env=self.environ, capture_output=True, timeout=180)
        text = (done.stdout + done.stderr).decode("utf-8", errors="replace")
        self.assertEqual(done.returncode, expect, "kerno %s -> %d\n%s" % (" ".join(args), done.returncode, text))
        return text

    def test_map_sym_spec_run_verify_budget_audit_doctor_and_session_start(self):
        self.assertIn("total_price", self.cli("map"))
        self.assertIn("shop/price.py:1-2", self.cli("sym", "total_price"))
        self.cli("spec", "save", "fix-total", "--gear", "surgical", "--summary", "total_price must return the exact sum of the items",
                 "--files", "shop/price.py")
        self.assertIn("AssertionError", self.cli("run", "--", sys.executable, "check.py", expect=1))
        write(self.repo, "shop/price.py", "def total_price(items):\n    return sum(items)\n")
        self.cli("run", "--", sys.executable, "check.py")
        listed = self.cli("instinct", "list")
        self.assertIn("[candidate]", listed)                              # the fail -> pass pair became evidence, nothing was approved
        self.assertIn("check.py", listed)
        verified = self.cli("verify", "--changed")
        self.assertIn("VERDICT: PASS", verified)
        self.assertIn("shop/price.py", verified)
        budget = json.loads(self.cli("budget", "--json"))
        capsule = next(r for r in budget["rows"] if r["item"] == "Kerno SessionStart")
        self.assertGreater(capsule["boot_bytes"], 0)
        self.assertFalse(budget["over_budget"])
        self.assertIn("SECURITY SCORE: 100/100", self.cli("audit"))
        for source in ("startup", "compact"):
            hook = subprocess.run([sys.executable, "-I", "-S", ENTRY, "session-start"], cwd=self.repo, env=self.environ, capture_output=True, timeout=60,
                                  input=json.dumps({"source": source, "cwd": self.repo, "session_id": "e2e"}).encode())
            out = hook.stdout.decode("utf-8")
            self.assertEqual(hook.returncode, 0, hook.stderr)
            self.assertIn("Active spec: fix-total [surgical]", out, source)
            self.assertIn("exact sum of the items", out, source)
            self.assertLessEqual(len(out), 3500, source)
        health = self.cli("doctor", "--target", self.repo)
        self.assertIn("VERDICT: GREEN", health)
        self.assertIn("calls: 0", health)                                  # nothing was sent to any model


class DockerIgnoreTest(Env):
    def findings(self, files):
        root = os.path.join(self.tmp, "repo%d" % len(os.listdir(self.tmp)))
        for rel, text in files.items():
            write(root, rel, text)
        return [(f.rule, f.file, f.message) for f in audit.check_docker(audit.Path(root))]

    SERVICE = "FROM python\nCOPY app/main.py .\nCOPY services/api/ services/api/\nCOPY --from=deps /x /y\n"      # context = repository root

    def test_dockerfile_specific_file_is_recognised_and_its_absence_fails(self):
        base = {"services/api/Dockerfile": self.SERVICE, "services/api/server.py": "", "app/main.py": ""}
        self.assertEqual([f[0] for f in self.findings(base)], ["no-dockerignore"])
        good = dict(base, **{"services/api/Dockerfile.dockerignore": "**\n!app/\n!services/api/\n**/.env\n**/*.sqlite*\n"})
        self.assertEqual(self.findings(good), [])
        self.assertEqual(self.findings(dict(base, **{".dockerignore": "**/.env\n"})), [])                      # context-root .dockerignore
        folder = {"svc/Dockerfile": "FROM x\nCOPY requirements.txt .\nCOPY pkg/ pkg/\n", "svc/requirements.txt": "", "svc/pkg/a.py": ""}
        self.assertEqual(self.findings(dict(folder, **{"svc/.dockerignore": ".env\n**/.env\n"})), [])
        self.assertEqual(self.findings(dict(folder, **{"svc/Dockerfile.dockerignore": "**\n!requirements.txt\n!pkg/\n**/.env\n"})), [])

    def test_a_re_included_folder_without_an_env_exclusion_is_a_gap_and_the_specific_file_wins(self):
        base = {"services/api/Dockerfile": self.SERVICE, "services/api/server.py": "", "app/main.py": "", "services/api/db/live.sqlite": "x"}
        leaky = self.findings(dict(base, **{"services/api/Dockerfile.dockerignore": "**\n!services/api/\nservices/api/db/live.sqlite\n",
                                            ".dockerignore": "**/.env\n**/*.sqlite*\n"}))
        self.assertEqual([(f[0], f[1]) for f in leaky], [("dockerignore-gap", "services/api/Dockerfile.dockerignore")])
        self.assertIn(".env", leaky[0][2])
        only_env = self.findings(dict(base, **{"services/api/Dockerfile.dockerignore": "**\n!services/api/\n**/.env\n"}))
        self.assertIn("*.sqlite*", only_env[0][2])
        self.assertEqual(self.findings(dict(base, **{"services/api/Dockerfile.dockerignore": "**\n!services/api/\n**/.env\n**/*.sqlite*\n"})), [])
        unused = self.findings(dict(base, **{"services/api/.dockerignore": ".env\n**/*.sqlite*\n"}))               # wrong context: Docker ignores it
        self.assertEqual([f[0] for f in unused], ["no-dockerignore"])

    def test_pattern_semantics(self):
        self.assertTrue(audit._ignored_by(["**/.env"], ".env"))
        self.assertTrue(audit._ignored_by(["**/.env"], "a/b/.env"))
        self.assertFalse(audit._ignored_by([".env"], "a/.env"))
        self.assertFalse(audit._ignored_by(["*.sqlite"], "a/x.sqlite"))
        self.assertFalse(audit._ignored_by(["**", "!a/"], "a/.env"))
        self.assertTrue(audit._ignored_by(["**", "!a/", "**/.env"], "a/.env"))


class PushGateTest(Env):
    ASKED = ("git push --tags", "git push origin --tags", "git push --all", "git push --all origin", "git -C sub push --mirror", "git push --follow-tags",
             "git push origin v1.0.0", "git push origin main v0.3.0", "git push origin refs/tags/v1.0.0", "git push origin tag v1.0.0",
             'bash -c "git push --tags"', "cd x && git push --all")
    PASSED = ("git push", "git push origin main", "git push https://example.invalid/r.git release/v1.0.0:main", "git push -u origin feature/v2",
              "git log --all --grep push", 'git commit -m "never git push --tags"', "git fetch --all", "git fetch --tags && git push")

    def test_bulk_and_tag_pushes_ask_in_standard_and_strict(self):
        for profile in ("standard", "strict"):
            for command in self.ASKED:
                verdict = guard.evaluate("Bash", {"command": command}, profile)
                self.assertEqual(getattr(verdict, "kind", None), "ask", (profile, command))
            for command in self.PASSED:
                self.assertIsNone(guard.evaluate("Bash", {"command": command}, profile), (profile, command))
        self.assertIsNone(guard.evaluate("Bash", {"command": "git push --tags"}, "minimal"))
        self.assertEqual(guard.evaluate("Bash", {"command": "git push --force --all main"}, "standard").kind, "deny")

    def test_the_real_hook_asks(self):
        repo = make_repo(self.tmp, "r")
        git(repo, "tag", "v1.0.0")
        done = self.hook("pre-tool", {"tool_name": "Bash", "cwd": repo, "tool_input": {"command": "git push --tags"}})
        self.assertEqual(done.returncode, 0)
        self.assertEqual(json.loads(done.stdout.decode())["hookSpecificOutput"]["permissionDecision"], "ask")


if __name__ == "__main__":
    unittest.main()
