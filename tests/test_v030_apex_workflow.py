"""v0.3.0: spec capsules, verify --changed, doctor --fix, audit, budget, the 15 workflow commands, rule cards, Grep hint and OSS privacy."""

import json
import os
import re
import subprocess
import sys
import time
import unittest
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.dirname(__file__))

from kerno import audit, budget, db, doctor_fix, hookaudit, hookconfig, installer, project, rules  # noqa: E402
from kerno.instincts import engine  # noqa: E402
from kerno.memory import capsule, specs  # noqa: E402
from kerno.runner import store  # noqa: E402
from kerno.verify import pipeline  # noqa: E402
from test_phase4_verify_and_instincts import Env, git, make_repo  # noqa: E402

FAKE_SK = "sk-" + "a1B2c3D4" * 4


def write(root, rel, text):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)
    return path


class SpecCapsuleTest(Env):
    def setUp(self):
        super().setUp()
        self.repo = make_repo(self.tmp, "proj")
        self.repo_id = project.resolve(self.repo).repo_id

    def test_save_show_close_and_redaction(self):
        saved = self.kerno("spec", "save", "Login Flow", "--gear", "deep", "--summary", "use token " + FAKE_SK, "--files", "a.py, b.py", cwd=self.repo)
        self.assertEqual(saved.returncode, 0, saved.stderr)
        shown = self.kerno("spec", "show", "login-flow", cwd=self.repo).stdout.decode()
        self.assertIn("login-flow [deep, active]", shown)
        self.assertIn("a.py, b.py", shown)
        self.assertNotIn(FAKE_SK, shown)
        with open(os.path.join(self.home, "kerno.sqlite"), "rb") as fh:
            self.assertNotIn(FAKE_SK.encode(), fh.read())
        self.assertEqual(self.kerno("spec", "close", "login-flow", cwd=self.repo).returncode, 0)
        self.assertIn("closed", self.kerno("spec", "list", cwd=self.repo).stdout.decode())
        self.assertIsNone(specs.active(self.repo_id))
        self.assertEqual(self.kerno("spec", "show", "nothing", cwd=self.repo).returncode, 1)

    def test_summary_is_capped_and_gear_is_validated(self):
        self.assertTrue(specs.save(self.repo_id, "big", "standard", "word " * 2000)["truncated"])
        self.assertLessEqual(len(specs.get(self.repo_id, "big")["summary"]), specs.MAX_SUMMARY)
        with self.assertRaises(ValueError):
            specs.save(self.repo_id, "x", "huge", "text")

    def test_session_start_carries_one_small_block_inside_the_cap_and_clear_stays_empty(self):
        specs.save(self.repo_id, "older", "standard", "first")
        specs.save(self.repo_id, "newer", "surgical", "detail " * 300, ["src/a.py"])
        for index in range(10):
            engine.add("rule number %d %s" % (index, "x" * 120), "evidence", self.repo_id, approve=True)
        capsule.write(project.resolve(self.repo).id, "session_end", {"at": time.time(), "label": "p", "branch": "main", "status": ["M " + "f" * 200] * 40})
        for source in ("startup", "compact", "fork"):
            out = self.hook("session-start", {"source": source, "cwd": self.repo}, cwd=self.repo).stdout.decode("utf-8")
            self.assertIn("Active spec: newer [surgical]", out, source)
            self.assertNotIn("older", out)
            self.assertLessEqual(len(out), capsule.START_CAP, source)
        self.assertLessEqual(len(specs.render_active(self.repo_id, "kerno")), specs.BLOCK_CAP)
        self.assertEqual(self.hook("session-start", {"source": "clear", "cwd": self.repo}, cwd=self.repo).stdout, b"")
        specs.close(self.repo_id, "newer")
        specs.close(self.repo_id, "older")
        self.assertNotIn("Active spec", self.hook("session-start", {"source": "startup", "cwd": self.repo}, cwd=self.repo).stdout.decode("utf-8"))


@unittest.skipUnless(pipeline._which("ruff") or pipeline._have_module("ruff"), "ruff not installed")
class VerifyChangedTest(Env):
    def setUp(self):
        super().setUp()
        self.repo = make_repo(self.tmp, "debt", {"pyproject.toml": "[project]\nname='x'\n", "old_bad.py": "import os\nresult = eval('1')\n"})

    def phases(self, result):
        return {p.name: p.status for p in result["phases"]}

    def test_old_debt_is_skipped_new_clean_file_passes_and_new_bad_file_fails(self):
        self.assertEqual(self.phases(pipeline.run(self.repo, skip=("tests",)))["security"], "FAIL")
        nothing = pipeline.run_changed(self.repo)
        self.assertEqual((self.phases(nothing)["lint"], self.phases(nothing)["security"]), ("SKIP", "SKIP"))
        self.assertIn("no changed files", nothing["phases"][0].detail)
        write(self.repo, "new_ok.py", "VALUE = 1\n")
        clean = pipeline.run_changed(self.repo)
        self.assertEqual(clean["verdict"], "PASS")
        self.assertEqual((self.phases(clean)["lint"], self.phases(clean)["security"], self.phases(clean)["tests"]), ("PASS", "PASS", "SKIP"))
        write(self.repo, "new_bad.py", "import sys\neval('2')\n")
        bad = pipeline.run_changed(self.repo)
        self.assertEqual((bad["verdict"], self.phases(bad)["lint"], self.phases(bad)["security"]), ("FAIL", "FAIL", "FAIL"))
        self.assertNotIn("old_bad.py", str([f for p in bad["phases"] for f in p.findings]))

    def test_base_ref_includes_commits_and_a_bad_ref_is_never_a_pass(self):
        write(self.repo, "dir with space/çalışma.py", "eval('3')\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "second")
        self.assertEqual(pipeline.run_changed(self.repo)["changed_files"], [])
        since = pipeline.run_changed(self.repo, base="HEAD~1")
        self.assertEqual(since["changed_files"], ["dir with space/çalışma.py"])
        self.assertEqual(since["verdict"], "FAIL")
        for ref in ("no-such-ref", "--output=x"):
            self.assertEqual(self.kerno("verify", "--base=" + ref, cwd=self.repo).returncode, 2, ref)
        self.assertEqual(self.kerno("verify", "--changed", cwd=self.tmp).returncode, 2)


class DoctorFixTest(Env):
    def seed(self):
        old = time.time() - 120 * 86400
        conn = db.connect()
        for rule, status, confidence, when in (("stale candidate", "candidate", 0.45, old), ("fresh candidate", "candidate", 0.45, time.time()),
                                               ("confirmed candidate", "candidate", 0.60, old), ("old approved", "approved", 0.85, old)):
            conn.execute("INSERT INTO instincts(scope, rule_text, status, created_at, updated_at, confidence, last_active_at) VALUES ('p',?,?,?,?,?,?)",
                         (rule, status, when, when, confidence, when))
        for index in range(60):
            conn.execute("INSERT INTO command_runs(project_id, created_at, command_summary, raw_bytes, summary_bytes, summarizer) VALUES ('p',?,?,10,5,'x')", (old + index, "c"))
        conn.close()

    def state(self):
        conn = db.connect()
        try:
            return (dict(conn.execute("SELECT rule_text, status FROM instincts").fetchall()), conn.execute("SELECT COUNT(*) FROM command_runs").fetchone()[0])
        finally:
            conn.close()

    def test_dry_run_writes_nothing_and_fix_archives_and_prunes(self):
        self.seed()
        proj = os.path.join(self.tmp, "p")
        broken = '"%s" -I -S "%s/gone/kerno_hook.py" pre-tool --profile=strict' % (sys.executable.replace("\\", "/"), self.tmp.replace("\\", "/"))
        mine = {"type": "command", "command": 'python "/nope/mine.py"'}
        settings = write(proj, ".claude/settings.json", json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": broken}, mine]}]}}))
        with open(settings, "rb") as fh:
            before = fh.read()
        before_state = self.state()
        with mock.patch.object(hookaudit.Path, "home", return_value=hookaudit.Path(self.tmp) / "nohome"):
            dry = doctor_fix.fix(proj, dry_run=True)
            self.assertEqual((len(dry["hooks"]), len(dry["archived"]), dry["pruned_runs"]), (1, 1, 60 - store.KEEP_RUNS))
            with open(settings, "rb") as fh:
                self.assertEqual(fh.read(), before)
            self.assertEqual(self.state(), before_state)
            done = doctor_fix.fix(proj)
        self.assertEqual((len(done["archived"]), done["pruned_runs"], done["wal_checkpoint"]), (1, 60 - store.KEEP_RUNS, "done"))
        statuses, runs = self.state()
        self.assertEqual(runs, store.KEEP_RUNS)
        self.assertEqual(statuses, {"stale candidate": "archived", "fresh candidate": "candidate", "confirmed candidate": "candidate", "old approved": "approved"})
        with open(settings, encoding="utf-8") as fh:
            commands = [h["command"] for h in json.load(fh)["hooks"]["PreToolUse"][0]["hooks"]]
        self.assertEqual(commands, [hookconfig.hook_command("pre-tool", profile="strict"), mine["command"]])
        self.assertTrue([n for n in os.listdir(os.path.dirname(settings)) if ".kerno-backup-" in n])


class AuditTest(Env):
    def test_planted_problems_lower_the_score_and_no_secret_value_is_printed(self):
        home = os.path.join(self.tmp, "userhome")
        os.makedirs(home)
        repo = make_repo(self.tmp, "risky", {"app.py": "print(1)\n"})
        self.assertEqual(audit.run(repo, home)["score"], 100)
        value = "Zq9" + "k4Lm" * 6
        write(repo, ".env", "API_KEY=%s\n" % value)
        write(repo, "Dockerfile", "FROM scratch\n")
        write(repo, "data/users.json", json.dumps({"pin_hash": "ab" * 32}))
        write(repo, ".claude/settings.json", json.dumps({"permissions": {"allow": ["Bash(*)"], "defaultMode": "bypassPermissions"},
                                                          "hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": "bash hooks/check.sh"}]}]}}))
        write(repo, ".mcp.json", json.dumps({"mcpServers": {"x": {"command": "npx", "env": {"SERVICE_API_KEY": value, "OK_TOKEN": "${TOKEN}"}}}}, indent=2))
        git(repo, "add", "-f", "-A")
        report = audit.run(repo, home)
        found = {f["rule"] for f in report["findings"]}
        self.assertTrue({"broad-allow", "bypass-permissions", "tracked-secret-file", "tracked-password-hash", "no-dockerignore", "hook-relative-path",
                         "mcp-plaintext-key"} <= found, found)
        self.assertLess(report["score"], 50)
        for text in (audit.render(report), json.dumps(report)):
            self.assertNotIn(value, text)
            self.assertNotIn("ab" * 32, text)
        keys = [f for f in report["findings"] if f["rule"] == "mcp-plaintext-key"]
        self.assertEqual(len(keys), 1)
        self.assertIn("SERVICE_API_KEY", keys[0]["message"])
        self.assertGreater(keys[0]["line"], 1)
        write(repo, ".dockerignore", "**/.env\n")
        self.assertIn("dockerignore-gap", {f["rule"] for f in audit.run(repo, home)["findings"]})
        write(repo, ".dockerignore", ".env\ndata/*.json\n")
        self.assertFalse({"dockerignore-gap", "no-dockerignore"} & {f["rule"] for f in audit.run(repo, home)["findings"]})


class BudgetTest(Env):
    def test_totals_add_up_and_the_ten_percent_warning(self):
        home = os.path.join(self.tmp, "userhome")
        os.makedirs(home)
        repo = make_repo(self.tmp, "fat")
        write(repo, "CLAUDE.md", "a" * 4000)
        write(repo, ".claude/rules/r.md", "b" * 2000)
        write(repo, ".claude/commands/c.md", "---\ndescription: short\n---\n" + "z" * 9000)
        write(repo, ".mcp.json", json.dumps({"mcpServers": {"one": {}, "two": {}}}))
        report = budget.run(repo, 200_000, home)
        rows = {r["item"]: r for r in report["rows"]}
        self.assertEqual((rows["project CLAUDE.md"]["boot_bytes"], rows["project .claude/rules"]["boot_bytes"]), (4000, 2000))
        self.assertLess(rows["project commands"]["boot_bytes"], 100)                       # only the description loads at start
        self.assertGreater(rows["project commands"]["bytes"], 9000)
        self.assertEqual(report["boot_bytes"], sum(r["boot_bytes"] for r in report["rows"]))
        self.assertEqual(report["boot_tokens"], (report["boot_bytes"] + 3) // 4)
        self.assertEqual((report["over_budget"], report["advice"], report["mcp_servers"]), (False, [], ["one", "two"]))
        write(repo, "CLAUDE.md", "a" * 90_000)
        heavy = budget.run(repo, 200_000, home)
        self.assertTrue(heavy["over_budget"])
        self.assertIn("project CLAUDE.md", heavy["advice"][0])
        self.assertFalse(budget.run(repo, 1_000_000, home)["over_budget"])


class CommandBudgetTest(Env):
    def test_fifteen_commands_fit_the_byte_budget_installed_and_uninstalled(self):
        self.assertEqual(len(installer.COMMAND_FILES), len(set(installer.COMMAND_FILES)))
        source = os.path.join(ROOT, "src", "kerno", "commands")
        self.assertEqual(sorted(installer.COMMAND_FILES[:15]), sorted(set(installer.COMMAND_FILES[:15]) & set(os.listdir(source))))
        proj = os.path.join(self.tmp, "proj")
        folder = os.path.join(proj, ".claude", "commands")
        own = os.path.normpath(write(proj, ".claude/commands/kerno-plan.md", "my own plan command\n"))
        self.assertEqual(self.kerno("install", "--target", proj).returncode, 0)
        names = sorted(n for n in os.listdir(folder) if n.startswith("kerno-"))
        self.assertEqual(names, sorted(installer.COMMAND_FILES))
        for name in installer.COMMAND_FILES:
            for path in (os.path.join(source, name), os.path.join(folder, name)):
                with open(path, "rb") as fh:
                    data = fh.read()
                if os.path.normpath(path) == own:
                    self.assertEqual(data, b"my own plan command\n")
                    continue
                self.assertLessEqual(len(data), 2200, path)
                self.assertLessEqual(len(data.splitlines()), 55, path)
                self.assertIn(b"kerno-managed", data)
                if path.startswith(folder):
                    self.assertNotIn(b"{{KERNO}}", data)
        self.assertEqual(self.kerno("uninstall", "--target", proj).returncode, 0)
        self.assertEqual(os.listdir(folder), ["kerno-plan.md"])

    def test_rule_cards_are_tiny_on_demand_and_never_injected(self):
        total = sum(len(rules.read(name).encode("utf-8")) for name in rules.NAMES)
        self.assertEqual(len(rules.NAMES), 4)
        self.assertLess(total, 3072)
        self.assertIn("ui-density", self.kerno("rules", "list").stdout.decode())
        self.assertIn("RED first", self.kerno("rules", "show", "testing").stdout.decode())
        self.assertEqual(self.kerno("rules", "show", "nope").returncode, 1)
        self.assertEqual(self.hook("session-start", {"source": "startup", "cwd": self.tmp}).stdout, b"")


class GrepHintTest(Env):
    def grep(self, profile="strict", off="", **tool_input):
        args = ["post-tool"] + (["--profile=" + profile] if profile != "standard" else [])
        env = dict(os.environ, KERNO_HOME=self.home, KERNO_DISABLED=off)
        env.pop("KERNO_PROFILE", None)
        payload = {"tool_name": "Grep", "session_id": "s1", "cwd": self.tmp, "tool_input": dict({"pattern": "load_user"}, **tool_input)}
        done = subprocess.run([sys.executable, "-I", "-S", os.path.join(ROOT, "bin", "kerno_hook.py"), *args], input=json.dumps(payload).encode(), capture_output=True, env=env, timeout=60)
        self.assertEqual(done.returncode, 0)
        return done.stdout.decode()

    def test_second_broad_grep_gets_one_hint_only_in_strict(self):
        for kwargs in ({"profile": "standard"}, {"profile": "standard"}, {"off": "grep_nudge"}, {"off": "grep_nudge"}, {"glob": "*.py"}, {"path": "src"}, {"pattern": "a.*b"}):
            self.assertEqual(self.grep(**kwargs), "", kwargs)
        self.assertEqual(self.grep(), "")
        second = self.grep()
        self.assertIn("sym load_user", second)
        self.assertNotIn("permissionDecision", second)
        self.assertEqual(self.grep(), "")


def _private_patterns():
    """Built from pieces so that this file does not contain what it forbids."""
    names = ["bili" + "rler", "me" + "tis", "valem" + "kapida", "desp" + "otes", "nak" + "kas", "tar" + "sus", "beh" + "lu"]
    return (re.compile(r"(?<![A-Za-z])(?:%s)(?![A-Za-z])|(?:%s)_" % ("|".join(names), "|".join(names)), re.IGNORECASE),
            re.compile(r"[A-Za-z]:[\\/]+Users[\\/]", re.IGNORECASE),
            re.compile("ai[_ ]" + "?comp" + "any_|ai_" + "comp" + "any|vale_" + "app|@g" + "mail", re.IGNORECASE),
            re.compile(r"(?<![\w.])(?:\+90[ -]?|0)5\d{2}[ -]?\d{3}[ -]?\d{2}[ -]?\d{2}(?![\w.])"),
            re.compile(r"(?<![A-Za-z0-9])(?:sk-[A-Za-z0-9]{32,}|ghp_[A-Za-z0-9]{36}|AKIA(?!ABCDEFGH)[0-9A-Z]{16})(?![A-Za-z0-9])"))


class OssPrivacyTest(unittest.TestCase):
    def test_oss_privacy_clean(self):
        listed = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, timeout=60)
        if listed.returncode != 0:
            self.skipTest("not a git checkout")
        patterns, bad, checked = _private_patterns(), [], 0
        for name in listed.stdout.decode("utf-8").split("\0"):
            path = os.path.join(ROOT, name)
            if not name or not os.path.isfile(path):
                continue
            with open(path, "rb") as fh:
                text = fh.read().decode("utf-8", errors="replace")
            checked += 1
            for number, line in enumerate(text.splitlines(), 1):
                if any(p.search(line) for p in patterns):
                    bad.append("%s:%d" % (name, number))
        self.assertGreater(checked, 50)
        self.assertEqual(bad, [], "private paths, names, phone numbers or secrets in tracked files")


if __name__ == "__main__":
    unittest.main()
