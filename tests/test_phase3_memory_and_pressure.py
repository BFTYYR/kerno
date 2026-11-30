import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.dirname(__file__))

from kerno import hookconfig, pressure, project  # noqa: E402
from kerno.memory import capsule  # noqa: E402
from kerno.runner import search, store  # noqa: E402

ENTRY = os.path.join(ROOT, "bin", "kerno_hook.py")
CLI = os.path.join(ROOT, "bin", "kerno_cli.py")
FAKE_GH = "ghp_" + "Ab12" * 8
FAKE_SK = "sk-" + "a1B2c3D4" * 4


def git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t.invalid", *args], cwd=cwd, check=True, capture_output=True, timeout=60)


def make_repo(parent, name, branch="main"):
    path = os.path.join(parent, name)
    os.makedirs(path)
    git(path, "init", "-q", "-b", branch)
    with open(os.path.join(path, "a.txt"), "w") as fh:
        fh.write("one\n")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "first commit")
    return path


class Env(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = os.path.realpath(self._tmp.name)
        self.home = os.path.join(self.tmp, "home")
        self._old = os.environ.get("KERNO_HOME")
        os.environ["KERNO_HOME"] = self.home
        project._CACHE.clear()

    def tearDown(self):
        if self._old is None:
            os.environ.pop("KERNO_HOME", None)
        else:
            os.environ["KERNO_HOME"] = self._old
        project._CACHE.clear()
        self._tmp.cleanup()

    def hook(self, event, payload, cwd=None):
        env = dict(os.environ, KERNO_HOME=self.home)
        return subprocess.run([sys.executable, "-I", "-S", ENTRY, event], input=json.dumps(payload).encode("utf-8"), capture_output=True, env=env,
                              cwd=cwd or self.tmp, timeout=60)


class ProjectIdTest(Env):
    def test_branch_and_repo_and_subdir_identity(self):
        a = make_repo(self.tmp, "alpha")
        id_main = project.resolve(a, use_cache=False).id
        self.assertTrue(id_main.startswith("alpha__main__"))
        os.makedirs(os.path.join(a, "pkg", "deep"))
        self.assertEqual(project.resolve(os.path.join(a, "pkg", "deep"), use_cache=False).id, id_main)        # subdirectory == repo root
        git(a, "checkout", "-q", "-b", "feature/x")
        id_feature = project.resolve(a, use_cache=False).id
        self.assertNotEqual(id_feature, id_main)
        self.assertIn("__feature-x__", id_feature)
        b = make_repo(self.tmp, "beta")
        self.assertNotEqual(project.resolve(b, use_cache=False).id, id_main)

    def test_same_repo_name_in_two_places_is_two_projects(self):
        one = make_repo(os.path.join(self.tmp, "x"), "app") if os.makedirs(os.path.join(self.tmp, "x")) is None else None
        two = make_repo(os.path.join(self.tmp, "y"), "app") if os.makedirs(os.path.join(self.tmp, "y")) is None else None
        self.assertNotEqual(project.resolve(one, use_cache=False).id, project.resolve(two, use_cache=False).id)

    def test_linked_worktree_is_its_own_project_and_a_fresh_repo_without_commits_still_resolves(self):
        a = make_repo(self.tmp, "alpha")
        wt = os.path.join(self.tmp, "alpha-wt")
        git(a, "worktree", "add", "-q", "-b", "wt-branch", wt)
        id_a, id_wt = project.resolve(a, use_cache=False).id, project.resolve(wt, use_cache=False).id
        self.assertNotEqual(id_a, id_wt)
        self.assertIn("__wt-branch__", id_wt)
        empty = os.path.join(self.tmp, "empty")
        os.makedirs(empty)
        git(empty, "init", "-q", "-b", "trunk")
        self.assertIn("__trunk__", project.resolve(empty, use_cache=False).id)

    def test_detached_head_and_non_git_directory(self):
        a = make_repo(self.tmp, "alpha")
        sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=a, capture_output=True, timeout=60).stdout.decode().strip()
        git(a, "checkout", "-q", "--detach", sha)
        self.assertIn("__detached-", project.resolve(a, use_cache=False).id)
        plain = os.path.join(self.tmp, "plain dir")
        os.makedirs(plain)
        pid = project.resolve(plain, use_cache=False)
        self.assertFalse(pid.in_git)
        self.assertIn("__nobranch__", pid.id)

    @unittest.skipUnless(os.name == "nt", "path-case and separator folding is a Windows concern")
    def test_windows_case_and_separator_variants_are_one_project(self):
        a = make_repo(self.tmp, "Alpha")
        base = project.resolve(a, use_cache=False).id
        for variant in (a.upper(), a.lower(), a.replace("\\", "/")):
            self.assertEqual(project.resolve(variant, use_cache=False).id, base, variant)


class IsolationTest(Env):
    def test_query_results_and_run_ids_do_not_cross_projects(self):
        a, b = make_repo(self.tmp, "alpha"), make_repo(self.tmp, "beta")
        id_a, id_b = project.resolve(a).repo_id, project.resolve(b).repo_id
        run_a = store.save_run("make", 1, "\n".join(["noise"] * 30 + ["SECRETLESS_NEEDLE_ALPHA happened"]), 10, "generic", cwd=a)
        run_b = store.save_run("make", 1, "\n".join(["noise"] * 30 + ["SECRETLESS_NEEDLE_BETA happened"]), 10, "generic", cwd=b)
        self.assertIn("ALPHA", search.query("SECRETLESS_NEEDLE_ALPHA", project=id_a))
        self.assertNotIn("ALPHA", search.query("SECRETLESS_NEEDLE_ALPHA", project=id_b))                      # B cannot find A's output
        self.assertIn("not found", search.query("anything", run_a, project=id_b))                             # nor address it by run id
        self.assertIn("not found", search.lines_view(run_a, 1, 5, project=id_b))
        self.assertIn("ALPHA", search.query("SECRETLESS_NEEDLE_ALPHA", project=None))                         # --all-projects is explicit
        self.assertIn("BETA", search.query("SECRETLESS_NEEDLE_BETA", run_b, project=None))

    def test_cli_defaults_to_the_current_project_and_all_projects_is_opt_in(self):
        a, b = make_repo(self.tmp, "alpha"), make_repo(self.tmp, "beta")
        run_a = store.save_run("make", 1, "\n".join(["noise"] * 30 + ["CLI_NEEDLE_ALPHA"]), 10, "generic", cwd=a)
        env = dict(os.environ, KERNO_HOME=self.home)

        def cli(cwd, *args):
            return subprocess.run([sys.executable, "-I", "-S", CLI, "query", *args], cwd=cwd, capture_output=True, env=env, timeout=60).stdout.decode("utf-8")
        self.assertIn("CLI_NEEDLE_ALPHA", cli(a, "CLI_NEEDLE_ALPHA"))
        self.assertNotIn("CLI_NEEDLE_ALPHA", cli(b, "CLI_NEEDLE_ALPHA"))
        self.assertIn("not found", cli(b, "CLI_NEEDLE_ALPHA", "--id", str(run_a)))
        self.assertIn("CLI_NEEDLE_ALPHA", cli(b, "CLI_NEEDLE_ALPHA", "--all-projects"))

    def test_legacy_rows_with_the_old_cwd_hash_are_invisible_by_default(self):
        from kerno import db
        a = make_repo(self.tmp, "alpha")
        store.save_run("make", 1, "legacy_needle line", 10, "generic", cwd=a)
        conn = db.connect()
        conn.execute("UPDATE command_runs SET project_id='0123456789ab', project_label=''")           # what migration 3 finds in an old database
        conn.close()
        self.assertIn("no match", search.query("legacy_needle", project=project.resolve(a).repo_id))
        self.assertIn("legacy_needle", search.query("legacy_needle", project=None))

    def test_memory_capsule_cannot_be_read_across_projects_even_if_the_file_is_copied(self):
        a, b = make_repo(self.tmp, "alpha"), make_repo(self.tmp, "beta")
        id_a, id_b = project.resolve(a).repo_id, project.resolve(b).repo_id
        capsule.write(id_a, "session_end", {"label": "alpha", "branch": "main", "at": time.time(), "status": ["M secret_plan.py"]})
        self.assertIsNone(capsule.read(id_b, "session_end"))
        os.makedirs(capsule.directory(id_b))
        with open(os.path.join(capsule.directory(id_a), "session_end.json"), "rb") as src, open(os.path.join(capsule.directory(id_b), "session_end.json"), "wb") as dst:
            dst.write(src.read())
        self.assertIsNone(capsule.read(id_b, "session_end"))                                                  # the id inside the file does not match
        out = self.hook("session-start", {"source": "startup", "cwd": b}).stdout.decode("utf-8")
        self.assertNotIn("secret_plan", out)


class LifecycleHooksTest(Env):
    def setUp(self):
        super().setUp()
        self.repo = make_repo(self.tmp, "alpha")
        with open(os.path.join(self.repo, "work.py"), "w") as fh:
            fh.write("print(1)\n")

    def end_session(self, cwd=None):
        return self.hook("session-end", {"hook_event_name": "SessionEnd", "reason": "other", "cwd": cwd or self.repo, "session_id": "s1"})

    def start(self, source, cwd=None):
        return self.hook("session-start", {"hook_event_name": "SessionStart", "source": source, "cwd": cwd or self.repo, "session_id": "s1"})

    def test_event_matrix(self):
        self.assertEqual(self.start("startup").stdout, b"")                                  # no capsule yet: zero noise
        self.assertEqual(self.end_session().returncode, 0)
        out = self.start("startup").stdout.decode("utf-8")
        self.assertIn("[kerno memory] alpha/main", out)
        self.assertIn("work.py", out)
        self.assertLessEqual(len(out), capsule.START_CAP)
        self.assertEqual(self.start("clear").stdout, b"")                                    # the user's clean slate is never touched
        resume = self.start("resume").stdout.decode("utf-8")
        self.assertTrue(resume)
        self.assertLessEqual(len(resume), 800)
        self.assertTrue(self.start("fork").stdout)
        self.assertEqual(self.start("compact").stdout, b"")                                  # compact restores the PreCompact snapshot, not the session-end capsule
        self.assertEqual(self.start("something-new").stdout, b"")

    def test_pre_compact_writes_a_snapshot_and_compact_restores_it(self):
        store.save_run("python -m pytest -q", 1, "\n".join(["x"] * 40), 10, "generic", cwd=self.repo)
        out = self.hook("pre-compact", {"hook_event_name": "PreCompact", "trigger": "auto", "custom_instructions": None, "cwd": self.repo})
        self.assertEqual(out.returncode, 0)
        text = out.stdout.decode("utf-8")
        self.assertLessEqual(len(text), capsule.COMPACT_CAP)
        self.assertIn("alpha", text)
        self.assertIn("first commit", text)
        self.assertIn("work.py", text)
        self.assertIn("--id", text)                                                          # failing run referenced with its unfold command
        restored = self.start("compact").stdout.decode("utf-8")
        self.assertIn("[kerno snapshot]", restored)
        self.assertIn("first commit", restored)
        self.assertIn("python -m pytest -q", restored)
        self.assertLessEqual(len(restored), capsule.START_CAP)

    def test_stale_snapshot_is_not_restored(self):
        self.hook("pre-compact", {"trigger": "manual", "cwd": self.repo})
        path = os.path.join(capsule.directory(project.resolve(self.repo).id), "pre_compact.json")
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        data["at"] = time.time() - 7 * 3600
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        self.assertEqual(self.start("compact").stdout, b"")

    def test_another_project_gets_nothing(self):
        other = make_repo(self.tmp, "beta")
        self.end_session()
        self.hook("pre-compact", {"trigger": "auto", "cwd": self.repo})
        self.assertEqual(self.start("startup", cwd=other).stdout, b"")
        self.assertEqual(self.start("compact", cwd=other).stdout, b"")
        git(self.repo, "checkout", "-q", "-b", "other-branch")
        self.assertEqual(self.start("startup").stdout, b"")                                  # same repo, other branch: other project

    def test_secrets_never_reach_the_memory_files_or_the_instructions(self):
        store.save_run("deploy --token %s --key %s" % (FAKE_GH, FAKE_SK), 1, "\n".join(["x"] * 40), 10, "generic", cwd=self.repo)
        with open(os.path.join(self.repo, ".env"), "w") as fh:
            fh.write("API_KEY=%s\n" % FAKE_SK)
        self.end_session()
        pre = self.hook("pre-compact", {"trigger": "auto", "cwd": self.repo}).stdout.decode("utf-8")
        restored = self.start("compact").stdout.decode("utf-8") + self.start("startup").stdout.decode("utf-8")
        directory = capsule.directory(project.resolve(self.repo).id)
        blob = pre + restored
        for name in os.listdir(directory):
            with open(os.path.join(directory, name), encoding="utf-8") as fh:
                blob += fh.read()
        for secret in (FAKE_GH, FAKE_SK):
            self.assertNotIn(secret, blob)
        self.assertIn("***REDACTED***", blob)

    def test_session_end_is_fast_and_records_its_own_duration(self):
        """Best of three rounds: the number is sensitive to whatever else the machine is doing (antivirus, IDE); the guarantee is the 1.0 s self-limit."""
        best_work, best_wall, shown = None, None, None
        for _round in range(3):
            walls = []
            for _ in range(7):
                t = time.perf_counter()
                self.assertEqual(self.end_session().returncode, 0)
                walls.append((time.perf_counter() - t) * 1000)
            data = capsule.read(project.resolve(self.repo).id, "session_end")
            work, wall = data["duration_ms"], statistics.median(walls)
            best_work = work if best_work is None else min(best_work, work)
            best_wall = wall if best_wall is None else min(best_wall, wall)
            shown = (wall, max(walls), work)
            if best_work < 300 and best_wall < 1000:
                break
        print("\n[SessionEnd ms] wall median=%.0f max=%.0f | recorded in-process duration=%.0f" % shown, file=sys.stderr)
        self.assertLess(best_work, 300)                                                       # the work itself
        self.assertLess(best_wall, 1000)                                                      # hard bound incl. interpreter start-up: far below the 1.5 s budget

    def test_hooks_fail_open_on_garbage(self):
        for event in ("session-start", "pre-compact", "session-end"):
            for raw in (b"", b"not json", b"[]", b'{"cwd": 5, "source": 7}'):
                r = subprocess.run([sys.executable, "-I", "-S", ENTRY, event], input=raw, capture_output=True, timeout=60,
                                   env=dict(os.environ, KERNO_HOME=self.home), cwd=self.tmp)
                self.assertEqual(r.returncode, 0, (event, raw))


class PressureTest(Env):
    def transcript(self, tokens_by_turn, sidechain_last=None):
        path = os.path.join(self.tmp, "t.jsonl")
        with open(path, "w", encoding="utf-8") as fh:
            for n in tokens_by_turn:
                fh.write(json.dumps({"type": "assistant", "message": {"usage": {"input_tokens": 2, "cache_creation_input_tokens": 0,
                                                                                "cache_read_input_tokens": n - 7, "output_tokens": 5}}}) + "\n")
                fh.write(json.dumps({"type": "user", "message": {"content": "x"}}) + "\n")
            if sidechain_last:
                fh.write(json.dumps({"type": "assistant", "isSidechain": True, "message": {"usage": {"input_tokens": sidechain_last}}}) + "\n")
        return path

    def payload(self, tokens, session="sess-1", tool="Bash"):
        return {"session_id": session, "transcript_path": self.transcript([tokens]), "tool_name": tool}

    def explore_then_edit(self, tokens, session="sess-1"):
        """Three reads, then the first Edit: the exploration -> editing phase boundary."""
        out = [pressure.advise(self.payload(tokens, session, "Read")) for _ in range(3)]
        out.append(pressure.advise(self.payload(tokens, session, "Edit")))
        return out

    def test_window_detection(self):
        os.environ.pop("KERNO_WINDOW_TOKENS", None)
        self.assertEqual(pressure.window_tokens(150_000), 200_000)
        self.assertEqual(pressure.window_tokens(200_000), 200_000)
        self.assertEqual(pressure.window_tokens(200_001), 1_000_000)                          # past 200K it can only be a 1M window
        os.environ["KERNO_WINDOW_TOKENS"] = "500000"
        try:
            self.assertEqual(pressure.window_tokens(10), 500_000)
        finally:
            os.environ.pop("KERNO_WINDOW_TOKENS", None)

    def test_thresholds_are_locked_per_window_regime(self):
        self.assertEqual(pressure.thresholds_for(200_000), (70, 75))
        self.assertEqual(pressure.thresholds_for(1_000_000), (70, 75))

    def test_observed_tokens_from_transcript_ignores_subagent_lines_and_prefers_direct_field(self):
        path = self.transcript([40_000, 90_000], sidechain_last=999_999)
        self.assertEqual(pressure.observed_tokens({"transcript_path": path}), 90_000)
        self.assertEqual(pressure.observed_tokens({"transcript_path": path, "context_tokens": 123}), 123)
        self.assertIsNone(pressure.observed_tokens({"transcript_path": os.path.join(self.tmp, "missing.jsonl")}))
        self.assertIsNone(pressure.observed_tokens({}))

    def test_suggestion_is_held_until_a_phase_boundary_and_fires_once(self):
        os.environ.pop("KERNO_WINDOW_TOKENS", None)
        self.assertIsNone(pressure.advise(self.payload(90_000)))                              # 45%: silent
        for _ in range(4):
            self.assertIsNone(pressure.advise(self.payload(143_000, tool="Edit")))            # 71%, mid-edit: held, silent
        out = self.explore_then_edit(144_000)                                                 # boundary: the held suggestion is delivered
        self.assertEqual([x is not None for x in out], [False, False, False, True])
        self.assertIn("~72%", out[-1])
        self.assertEqual(len(out[-1].splitlines()), 1)
        self.assertEqual(self.explore_then_edit(145_000), [None] * 4)                         # never twice

    def test_critical_level_is_never_held_and_says_wrap_up(self):
        first = pressure.advise(self.payload(165_000, tool="Edit"))                           # 82% mid-edit: speaks anyway
        self.assertIn("~82%", first)
        self.assertIn("/compact", first)
        self.assertIn("/clear", first)
        self.assertIsNone(pressure.advise(self.payload(166_000, tool="Edit")))

    def test_1m_window_is_silent_until_70_percent(self):
        os.environ["KERNO_WINDOW_TOKENS"] = "1000000"
        try:
            self.assertIsNone(pressure.advise(self.payload(600_000, tool="Edit")))            # 60%: silent
            self.assertIsNone(pressure.advise(self.payload(710_000, tool="Edit")))            # 71%, mid-edit: held
            out = self.explore_then_edit(712_000)
            self.assertIn("~71%", out[-1])
            self.assertIn("1.0M", out[-1])
            self.assertIn("~76%", pressure.advise(self.payload(760_000, tool="Edit")))
        finally:
            os.environ.pop("KERNO_WINDOW_TOKENS", None)

    def test_kerno_run_fail_to_pass_is_a_boundary(self):
        self.assertIsNone(pressure.advise(self.payload(144_000, tool="Edit")))                # 72%, held
        self.assertIsNone(pressure.advise(self.payload(144_000, tool="Edit")))
        pressure.mark_boundary()
        self.assertIn("~72%", pressure.advise(self.payload(144_000, tool="Bash")))

    def test_200k_to_1m_switch_does_not_shout_100_percent_and_rearms(self):
        os.environ.pop("KERNO_WINDOW_TOKENS", None)
        self.assertIn("~85%", pressure.advise(self.payload(170_000, tool="Edit")))
        self.assertIsNone(pressure.advise(self.payload(260_000, tool="Edit")))                # 26% of 1M: silent, no fake 130%
        self.assertIsNone(pressure.advise(self.payload(710_000, tool="Edit")))                # 71% of 1M: held for a boundary
        self.assertIn("~71%", self.explore_then_edit(712_000)[-1])

    def test_compaction_rearms_the_warning(self):
        self.assertIsNotNone(pressure.advise(self.payload(170_000)))
        self.assertIsNone(pressure.advise(self.payload(60_000)))                              # after compaction: 30%, state re-armed
        self.assertIsNotNone(pressure.advise(self.payload(170_000)))
        pressure.forget("sess-1")
        self.assertIsNotNone(pressure.advise(self.payload(170_000)))

    def test_sessions_are_independent(self):
        self.assertIsNotNone(pressure.advise(self.payload(170_000, "s-a")))
        self.assertIsNotNone(pressure.advise(self.payload(170_000, "s-b")))

    def test_post_tool_process_adds_additional_context_once_and_coexists_with_folding(self):
        path = self.transcript([165_000])
        base = {"hook_event_name": "PostToolUse", "session_id": "proc-1", "transcript_path": path, "tool_name": "Read", "tool_input": {}, "tool_response": {}}
        first = self.hook("post-tool", base)
        out = json.loads(first.stdout.decode("utf-8"))["hookSpecificOutput"]
        self.assertIn("~82%", out["additionalContext"])
        self.assertNotIn("updatedToolOutput", out)
        self.assertEqual(self.hook("post-tool", base).stdout, b"")                            # second call: silent
        bash = dict(base, session_id="proc-2", tool_name="Bash", tool_input={"command": "make"},
                    tool_response={"stdout": "\n".join("compiling module %d" % i for i in range(1500)), "stderr": "", "interrupted": False, "isImage": False})
        both = json.loads(self.hook("post-tool", bash).stdout.decode("utf-8"))["hookSpecificOutput"]
        self.assertIn("updatedToolOutput", both)
        self.assertIn("additionalContext", both)

class HooksConfigPhase3Test(unittest.TestCase):
    def test_all_five_lifecycle_hooks_are_registered_with_safe_timeouts_and_valid(self):
        config = hookconfig.render()
        self.assertEqual(hookconfig.validate(config), [])
        self.assertEqual(set(config["hooks"]), {"SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PreCompact", "SessionEnd",
                                                "Stop", "SubagentStart", "PostCompact"})
        self.assertLessEqual(config["hooks"]["SessionEnd"][0]["hooks"][0]["timeout"], 1.5)
        with open(os.path.join(ROOT, "hooks", "hooks.json"), encoding="utf-8") as fh:
            shipped = json.load(fh)
        self.assertEqual(hookconfig.validate(shipped), [])
        self.assertEqual(set(shipped["hooks"]), set(config["hooks"]))


if __name__ == "__main__":
    unittest.main()
