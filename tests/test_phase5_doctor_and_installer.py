import json
import os
import sys
import time
import unittest
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(ROOT, "benchmarks"))

from kerno import db, doctor, hookconfig, installer, project  # noqa: E402
from kerno.instincts import engine  # noqa: E402
from kerno.runner import search, store  # noqa: E402
from test_phase4_verify_and_instincts import Env, git, make_repo  # noqa: E402

USER_HOOK = {"matcher": "Bash", "hooks": [{"type": "command", "command": "python my_own_hook.py"}]}
USER_SETTINGS = {"permissions": {"allow": ["Bash(ls)"]}, "model": "haiku", "hooks": {"PreToolUse": [USER_HOOK], "Stop": [{"hooks": [{"type": "command", "command": "echo done"}]}]}}


def write_settings(directory, data):
    os.makedirs(os.path.join(directory, ".claude"), exist_ok=True)
    path = os.path.join(directory, ".claude", "settings.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    return path


def read_json(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def kerno_handlers(data):
    return [h for groups in (data.get("hooks") or {}).values() for g in groups for h in g["hooks"] if installer.is_kerno(h)]


class InstallerTest(Env):
    def setUp(self):
        super().setUp()
        self.proj = os.path.join(self.tmp, "proj")
        os.makedirs(self.proj)

    def run_installer(self, action, *extra):
        return self.kerno(action, "--target", self.proj, *extra)

    def test_full_cycle_keeps_user_hooks_makes_a_backup_and_never_duplicates(self):
        path = write_settings(self.proj, USER_SETTINGS)
        with open(path, "rb") as fh:
            before_bytes = fh.read()
        first = self.run_installer("install")
        self.assertEqual(first.returncode, 0, first.stderr)
        data = read_json(path)
        self.assertEqual(len(kerno_handlers(data)), 9)
        self.assertIn(USER_HOOK, data["hooks"]["PreToolUse"])                      # the user's hook survived, Kerno's group sits next to it
        self.assertEqual(data["permissions"], USER_SETTINGS["permissions"])
        backups = [n for n in os.listdir(os.path.dirname(path)) if ".kerno-backup-" in n]
        self.assertEqual(len(backups), 1)
        with open(os.path.join(os.path.dirname(path), backups[0]), "rb") as fh:
            self.assertEqual(fh.read(), before_bytes)                              # byte-identical backup
        with open(path, "rb") as fh:
            after_first = fh.read()
        second = self.run_installer("install")
        self.assertEqual(second.returncode, 0)
        with open(path, "rb") as fh:
            self.assertEqual(fh.read(), after_first)                                # 2nd install: no write, no duplicate lines
        self.assertEqual(len(kerno_handlers(read_json(path))), 9)
        self.assertEqual(len([n for n in os.listdir(os.path.dirname(path)) if ".kerno-backup-" in n]), 1)
        gone = self.run_installer("uninstall")
        self.assertEqual(gone.returncode, 0, gone.stderr)
        self.assertEqual(read_json(path), USER_SETTINGS)                            # back to the user's original content

    def test_hook_commands_use_the_full_interpreter_path_and_the_hook_script_path(self):
        self.run_installer("install")
        for handler in kerno_handlers(read_json(os.path.join(self.proj, ".claude", "settings.json"))):
            command = handler["command"]
            self.assertTrue(command.startswith('"'), command)                       # quoted full path, not a bare `python`
            exe = command.split('"')[1]
            self.assertTrue(os.path.isabs(exe) and os.path.exists(exe), exe)
            self.assertIn("src/kerno/hooks/entry.py", command)      # 1.3.0: one entry path everywhere
            self.assertEqual(hookconfig.validate({"hooks": {"PreToolUse": [{"hooks": [handler]}]}}), [])

    def test_repair_fixes_a_stale_path_a_missing_hook_and_an_unknown_key_without_touching_user_hooks(self):
        path = write_settings(self.proj, USER_SETTINGS)
        broken = json.loads(json.dumps(USER_SETTINGS))
        broken["hooks"]["SessionStart"] = [{"hooks": [{"type": "command", "command": '"C:/gone/python.exe" "C:/old/kerno_hook.py" session-start', "bogusKey": 1}]}]
        write_settings(self.proj, broken)
        fixed = self.run_installer("repair")
        self.assertEqual(fixed.returncode, 0, fixed.stderr)
        data = read_json(path)
        self.assertEqual(len(kerno_handlers(data)), 9)                              # the missing hooks came back
        self.assertNotIn("C:/gone", json.dumps(data))
        self.assertNotIn("bogusKey", json.dumps(data))
        self.assertIn(USER_HOOK, data["hooks"]["PreToolUse"])

    def test_profiles(self):
        self.run_installer("install", "--profile", "minimal")
        data = read_json(os.path.join(self.proj, ".claude", "settings.json"))
        self.assertEqual(list(data["hooks"]), ["PreToolUse"])
        self.assertIn("--profile=minimal", kerno_handlers(data)[0]["command"])
        self.run_installer("install", "--profile", "strict")                        # switching profile replaces, never stacks
        data = read_json(os.path.join(self.proj, ".claude", "settings.json"))
        self.assertEqual(len(kerno_handlers(data)), 9)
        self.assertTrue(all("--profile=strict" in h["command"] for h in kerno_handlers(data)))

    def test_dry_run_writes_nothing_and_corrupt_json_is_never_overwritten(self):
        dry = self.run_installer("install", "--dry-run")
        self.assertEqual(dry.returncode, 0)
        self.assertFalse(os.path.exists(os.path.join(self.proj, ".claude")))
        os.makedirs(os.path.join(self.proj, ".claude"))
        bad = os.path.join(self.proj, ".claude", "settings.json")
        with open(bad, "w", encoding="utf-8") as fh:
            fh.write("{ not json")
        result = self.run_installer("install")
        self.assertEqual(result.returncode, 1)
        with open(bad, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "{ not json")

    def test_slash_commands_installed_removed_and_a_users_own_file_is_never_touched(self):
        commands = os.path.join(self.proj, ".claude", "commands")
        os.makedirs(commands)
        with open(os.path.join(commands, "kerno-doctor.md"), "w", encoding="utf-8") as fh:
            fh.write("my own command\n")
        with open(os.path.join(commands, "mine.md"), "w", encoding="utf-8") as fh:
            fh.write("keep me\n")
        out = self.run_installer("install")
        self.assertIn("skipped", out.stdout.decode("utf-8"))
        names = sorted(os.listdir(commands))
        self.assertEqual(names, sorted(installer.COMMAND_FILES + ("mine.md",)))
        with open(os.path.join(commands, "kerno-doctor.md"), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "my own command\n")
        with open(os.path.join(commands, "kerno-verify.md"), encoding="utf-8") as fh:
            body = fh.read()
        self.assertNotIn("{{KERNO}}", body)
        self.assertIn("kerno_cli.py", body)
        self.run_installer("uninstall")
        self.assertEqual(sorted(os.listdir(commands)), ["kerno-doctor.md", "mine.md"])

    def test_user_scope_target_writes_under_dot_claude_of_that_directory(self):
        out = self.kerno("install", "--scope", "user", "--target", self.proj)
        self.assertEqual(out.returncode, 0)
        self.assertTrue(os.path.exists(os.path.join(self.proj, ".claude", "settings.json")))


class ConflictAndDoctorTest(Env):
    def test_conflict_detection(self):
        data = {"hooks": {
            "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": 'python ".claude/hooks/trim_output.py"'}]},
                           {"matcher": "Bash|Read", "hooks": [{"type": "command", "command": '"C:/Python312/python.exe" "C:/x/tools/ctx_slim/dispatcher.py" --event PreToolUse'}]},
                           {"hooks": [{"type": "command", "command": "rtk hook claude"}]},
                           {"hooks": [{"type": "command", "command": "python rtkit_unrelated.py"}]}]}}
        tokens = sorted(c["token"] for c in installer.detect_conflicts(data))
        self.assertEqual(tokens, ["ctx-slim", "rtk", "trim-output"])
        self.assertEqual(installer.detect_conflicts({"hooks": hookconfig.render()["hooks"]}), [])        # Kerno itself is never a conflict

    def test_doctor_conflict_in_settings_makes_the_verdict_conflict(self):
        proj = os.path.join(self.tmp, "proj")
        write_settings(proj, {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "python trim_output.py"}]}]}})
        with mock.patch.object(doctor.Path, "home", return_value=doctor.Path(self.user_home)):       # not the real ~/.claude of whoever runs this
            report = doctor.collect(proj)
        self.assertEqual(report["verdict"], "CONFLICT")
        self.assertIn("CONFLICT", doctor.render(report))
        self.assertEqual(self.kerno("doctor", "--target", proj).returncode, 1)

    def test_health_is_green_without_a_log_and_red_with_a_recent_error_but_old_errors_do_not_count(self):
        self.assertEqual(doctor.health()["status"], "GREEN")
        os.makedirs(self.home, exist_ok=True)
        log = os.path.join(self.home, "hook_errors.log")
        old = int(time.time()) - 3 * 86400
        with open(log, "w", encoding="utf-8") as fh:
            fh.write("%d pre-tool ValueError: ancient\n" % old)
        self.assertEqual(doctor.health()["status"], "GREEN")
        now = int(time.time())
        with open(log, "a", encoding="utf-8") as fh:
            fh.write("".join("%d post-tool KeyError: boom %d\n" % (now - i, i) for i in range(5)))
        result = doctor.health()
        self.assertEqual((result["status"], result["errors_24h"], len(result["last"])), ("RED", 5, 3))
        proj = os.path.join(self.tmp, "p")
        os.makedirs(proj)
        out = self.kerno("doctor", "--target", proj)
        self.assertEqual(out.returncode, 1)
        self.assertIn("RED", out.stdout.decode("utf-8"))

    def test_net_roi_numbers_latency_and_a_negative_net_are_reported(self):
        self.assertFalse(doctor.roi()["available"])
        db.record_telemetry("post_tool", "compress", bytes_in=50_000, bytes_out=5_000, duration_ms=40.0)
        db.record_telemetry("post_tool", "compress", bytes_in=30_000, bytes_out=3_000, duration_ms=80.0)
        db.record_telemetry("shield", "redact", bytes_in=3)
        db.record_telemetry("session_start", "inject", injected_chars=900, duration_ms=30.0)
        db.record_telemetry("session_end", "write", duration_ms=150.0)
        roi = doctor.roi()
        self.assertEqual((roi["raw_bytes"], roi["seen_bytes"], roi["saved_bytes"]), (80_000, 8_000, 72_000))
        self.assertEqual(roi["saved_pct"], 90.0)
        self.assertEqual((roi["secrets_masked"], roi["injected_chars"], roi["net_bytes"]), (3, 900, 71_100))
        self.assertFalse(roi["negative"])
        latency = {row["hook"]: row for row in doctor.latency()}
        self.assertEqual(latency["PostToolUse fold"]["n"], 2)
        self.assertTrue(latency["SessionEnd"]["within_budget"])
        for _ in range(3):
            db.record_telemetry("session_start", "inject", injected_chars=90_000_000)
        self.assertTrue(doctor.roi()["negative"])
        self.assertIn("NEGATIVE", doctor.render(doctor.collect(os.path.join(self.tmp, "none"))))

    def test_dead_weight_lists_stale_candidates_unused_gates_and_silent_components(self):
        repo = make_repo(self.tmp, "alpha")
        pid = project.resolve(repo).repo_id
        stale = engine.add("candidate nobody decided", "e", pid, source="manual")["id"]
        gate = engine.add("`python gate.py` is a gate in this project: it failed before and passed after a fix.", "e", pid, source="manual", approve=True)["id"]
        conn = db.connect()
        try:
            long_ago = time.time() - 60 * 86400
            conn.execute("UPDATE instincts SET created_at=?, updated_at=?", (long_ago, long_ago))
        finally:
            conn.close()
        db.record_telemetry("post_tool", "compress", bytes_in=10, bytes_out=5)
        text = " | ".join(doctor.dead_weight())
        self.assertIn("instinct #%d is a candidate" % stale, text)
        self.assertIn("instinct #%d (approved)" % gate, text)
        self.assertIn("SessionStart produced 0 events", text)


class RepoIdentityTest(Env):
    def test_linked_worktrees_on_other_branches_share_one_repo_id_but_not_one_project_id(self):
        repo = make_repo(self.tmp, "alpha")
        wt1, wt2 = os.path.join(self.tmp, "wt1"), os.path.join(self.tmp, "wt2")
        git(repo, "worktree", "add", "-q", "-b", "claude/one", wt1)
        git(repo, "worktree", "add", "-q", "-b", "claude/two", wt2)
        a, b, c = (project.resolve(p, use_cache=False) for p in (repo, wt1, wt2))
        self.assertEqual({a.repo_id, b.repo_id, c.repo_id}, {a.repo_id})
        self.assertEqual(len({a.id, b.id, c.id}), 3)
        self.assertEqual(project.resolve(os.path.join(wt1, "sub") if os.path.isdir(os.path.join(wt1, "sub")) else wt1, use_cache=False).repo_id, a.repo_id)
        other = make_repo(self.tmp, "beta")
        self.assertNotEqual(project.resolve(other, use_cache=False).repo_id, a.repo_id)
        clone_like = make_repo(self.tmp, "alpha2")
        self.assertNotEqual(project.resolve(clone_like, use_cache=False).repo_id, a.repo_id)

    def test_an_approved_rule_follows_the_repo_into_a_new_worktree_and_never_into_another_repo(self):
        repo = make_repo(self.tmp, "alpha", {"gate.py": "import sys\nsys.exit(1)\n"})
        other = make_repo(self.tmp, "beta")
        rid = project.resolve(repo).repo_id
        item = engine.add("`python gate.py` is a gate in this project: it failed before and passed after a fix.", "manual", rid, source="manual", approve=True)
        self.assertEqual(item["status"], "approved")
        fresh = os.path.join(self.tmp, "fresh-chat")                                  # what the desktop app does for every new chat
        git(repo, "worktree", "add", "-q", "-b", "claude/throwaway", fresh)

        def start(cwd, source="startup"):
            return self.hook("session-start", {"source": source, "cwd": cwd, "session_id": "s"}, cwd=cwd).stdout.decode("utf-8")
        self.assertIn("gate.py", start(fresh))
        self.assertIn("gate.py", start(repo))
        self.assertEqual(start(other), "")                                           # another repository: nothing leaks
        self.assertEqual(start(fresh, "clear"), "")                                  # clear still means 0 bytes

    def test_kerno_query_default_scope_is_the_repo_across_worktrees_and_not_other_repos(self):
        repo = make_repo(self.tmp, "alpha")
        other = make_repo(self.tmp, "beta")
        wt = os.path.join(self.tmp, "wt")
        git(repo, "worktree", "add", "-q", "-b", "claude/x", wt)
        store.save_run("make", 1, "\n".join(["noise"] * 30 + ["NEEDLE_FROM_FIRST_WORKTREE boom"]), 10, "generic", cwd=repo)
        store.save_run("make", 1, "\n".join(["noise"] * 30 + ["NEEDLE_FROM_OTHER_REPO boom"]), 10, "generic", cwd=other)
        mine = project.resolve(wt).repo_id
        self.assertIn("NEEDLE_FROM_FIRST_WORKTREE", search.query("NEEDLE_FROM_FIRST_WORKTREE", project=mine))
        self.assertIn("no match", search.query("NEEDLE_FROM_OTHER_REPO", project=mine))
        out = self.kerno("query", "NEEDLE_FROM_FIRST_WORKTREE", cwd=wt)
        self.assertIn("NEEDLE_FROM_FIRST_WORKTREE", out.stdout.decode("utf-8"))

    def test_session_capsules_stay_per_work_tree(self):
        repo = make_repo(self.tmp, "alpha")
        wt = os.path.join(self.tmp, "wt")
        git(repo, "worktree", "add", "-q", "-b", "claude/y", wt)
        self.assertNotEqual(project.resolve(repo).id, project.resolve(wt).id)


class BenchmarkSmokeTest(Env):
    def test_benchmark_runs_and_reports_zero_secret_leaks(self):
        import run_bench
        report_dir = os.path.join(self.tmp, "out")
        self.assertEqual(run_bench.main(["--runs", "1", "--out", report_dir]), 0)
        data = read_json(os.path.join(report_dir, "benchmarks.json"))
        self.assertEqual(sum(c["secret_leaks"] for c in data["compression"]), 0)
        self.assertTrue(all(c["saved_pct"] > 50 for c in data["compression"]))
        with open(os.path.join(report_dir, "BENCHMARKS.md"), encoding="utf-8") as fh:
            self.assertIn("| Hook |", fh.read())


if __name__ == "__main__":
    unittest.main()
