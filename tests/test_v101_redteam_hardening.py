"""v1.0.1: the seven hardening points. Hermetic: temporary repositories, a local mock server, no network, no real user settings."""

import hashlib
import json
import os
import subprocess
import sys
import time
import unittest
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.dirname(__file__))

from kerno import budget, db, doctor, doctor_fix, hookaudit, hookconfig, pressure, project, worktree  # noqa: E402
from kerno.hooks import lifecycle  # noqa: E402
from kerno.llm import client, prompts  # noqa: E402
from kerno.memory import events, notes, specs  # noqa: E402
from kerno.runner import search, store  # noqa: E402
from kerno.symbols import indexer, views  # noqa: E402
from test_phase4_verify_and_instincts import ENTRY, Env, git, make_repo  # noqa: E402
from test_v040_llm_specialists import LLMEnv  # noqa: E402

FAKE_SK = "sk-" + "a1B2c3D4" * 4


def write(root, rel, text):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    return path


class TwoWorktrees(Env):
    def setUp(self):
        super().setUp()
        self.main = make_repo(self.tmp, "shop", {"a.py": "A = 1\n", ".gitignore": ".claude/\n"})
        self.a = os.path.join(self.tmp, "wt-a")
        self.b = os.path.join(self.main, ".claude", "worktrees", "chat-b")          # what the desktop app creates
        git(self.main, "worktree", "add", "-q", "-b", "branch-a", self.a)
        git(self.main, "worktree", "add", "-q", "-b", "branch-b", self.b)
        project._CACHE.clear()

    def start(self, where, source="startup"):
        return self.hook("session-start", {"source": source, "cwd": where}, cwd=where).stdout.decode("utf-8")


class BranchIsolationTest(TwoWorktrees):
    def test_parallel_branches_never_see_each_others_spec(self):
        for where, mark in ((self.a, "ALPHA-ONLY"), (self.b, "BRAVO-ONLY")):
            self.assertEqual(self.kerno("spec", "save", "login", "--summary", mark + " details", cwd=where).returncode, 0)
        self.assertEqual(project.resolve(self.a).repo_id, project.resolve(self.b).repo_id)
        for source in ("startup", "compact", "fork"):
            out_a, out_b = self.start(self.a, source), self.start(self.b, source)
            self.assertIn("ALPHA-ONLY", out_a)
            self.assertNotIn("BRAVO", out_a)
            self.assertIn("BRAVO-ONLY", out_b)
            self.assertNotIn("ALPHA", out_b)
        self.assertNotIn("ALPHA", self.start(self.main))
        self.assertNotIn("BRAVO", self.start(self.main))
        shown = self.kerno("spec", "show", "login", cwd=self.a).stdout.decode()
        self.assertIn("ALPHA-ONLY", shown)                                           # same slug on two branches: two rows, not an overwrite
        listed = self.kerno("spec", "list", cwd=self.a).stdout.decode()
        self.assertNotIn("BRAVO", listed)
        everything = self.kerno("spec", "list", "--all-branches", cwd=self.a).stdout.decode()
        self.assertIn("on branch-a", everything)
        self.assertIn("on branch-b", everything)
        self.kerno("spec", "close", "login", cwd=self.a)
        self.assertIn("BRAVO-ONLY", self.start(self.b))

    def test_a_version_8_database_keeps_its_specs_after_migration(self):
        os.makedirs(self.home)
        old = db.MIGRATIONS
        with mock.patch.object(db, "MIGRATIONS", old[:8]), mock.patch.object(db, "LATEST", 8):
            conn = db.connect()
            conn.execute("INSERT INTO spec_capsules(repo_id, slug, gear, status, summary_md, files_json, created_at, updated_at) VALUES ('r','s','deep','active','kept','[]',1,1)")
            conn.close()
        spec = specs.active("r", branch="any-branch")
        self.assertEqual((spec["summary"], spec["branch"], spec["gear"]), ("kept", "", "deep"))


class PressureScopeTest(Env):
    def payload(self, cwd, session=None, tool="Edit"):
        data = {"context_tokens": 144_000, "tool_name": tool, "cwd": cwd}
        return dict(data, session_id=session) if session else data

    def test_state_and_boundary_are_not_shared_between_sessions_or_repositories(self):
        os.environ.pop("KERNO_WINDOW_TOKENS", None)
        one, two = make_repo(self.tmp, "one"), make_repo(self.tmp, "two")
        for where, session in ((one, "s1"), (two, "s2"), (one, None), (two, None)):
            self.assertIsNone(pressure.advise(self.payload(where, session)))           # 72%: held
        pressure.mark_boundary(pressure.scope_of(one))                                 # a fail -> pass in repository one only
        self.assertIsNone(pressure.advise(self.payload(two, "s2", "Bash")))
        self.assertIsNone(pressure.advise(self.payload(two, None, "Bash")))
        self.assertIn("~72%", pressure.advise(self.payload(one, "s1", "Bash")))
        self.assertIn("~72%", pressure.advise(self.payload(one, None, "Bash")))        # no session id: keyed by work tree + branch


class SessionAndWorktreeTest(TwoWorktrees):
    def test_save_load_list_captures_branch_status_spec_and_redacts(self):
        write(self.a, "a.py", "A = 2\n")
        self.kerno("spec", "save", "pay", "--summary", "pay must be idempotent", cwd=self.a)
        saved = self.kerno("session", "save", "api", "--note", "next: retries; key=" + FAKE_SK, cwd=self.a)
        self.assertEqual(saved.returncode, 0, saved.stderr)
        loaded = self.kerno("session", "load", "api", cwd=self.b).stdout.decode("utf-8")      # same repository, another work tree
        for needle in ("branch: branch-a", "a.py", "pay must be idempotent", "next: retries"):
            self.assertIn(needle, loaded)
        self.assertNotIn(FAKE_SK, loaded)
        self.assertLessEqual(len(loaded), notes.SNAPSHOT_CHARS + 2)
        self.assertIn("api", self.kerno("session", "list", cwd=self.a).stdout.decode("utf-8"))
        self.assertIn("session:api", events.search(project.resolve(self.a).repo_id, "retries"))
        self.assertEqual(notes.save_snapshot("big", "x" * 9000, cwd=self.a) <= notes.SNAPSHOT_CHARS, True)

    def test_worktree_info_for_main_linked_and_desktop_app_trees(self):
        main = worktree.info(self.main)
        self.assertEqual((main["is_worktree"], main["safe_to_remove"], main["branch"], main["default_branch"], main["dirty_count"]), (False, False, "main", "main", 0))
        linked = worktree.info(self.a)
        self.assertEqual((linked["is_worktree"], linked["is_pc_app_worktree"], linked["safe_to_remove"], linked["branch"]), (True, False, True, "branch-a"))
        app = worktree.info(self.b)
        self.assertEqual((app["is_worktree"], app["is_pc_app_worktree"], app["safe_to_remove"]), (True, True, False))
        write(self.a, "new.py", "N = 1\n")
        self.assertEqual((worktree.info(self.a)["dirty_count"], worktree.info(self.a)["safe_to_remove"]), (1, False))
        git(self.a, "checkout", "-q", "--detach")
        os.remove(os.path.join(self.a, "new.py"))
        self.assertFalse(worktree.info(self.a)["safe_to_remove"])
        out = self.kerno("worktree-info", "--json", cwd=self.b)
        self.assertTrue(json.loads(out.stdout)["is_pc_app_worktree"])
        self.assertEqual(self.kerno("worktree-info", cwd=self.tmp).returncode, 1)
        with open(os.path.join(ROOT, "src", "kerno", "commands", "kerno-finish.md"), "rb") as fh:
            body = fh.read()
        self.assertIn(b"is_pc_app_worktree", body)
        self.assertLessEqual(len(body), 2200)


class ProviderMatrixTest(LLMEnv):
    def sent(self, **env):
        with mock.patch.dict(os.environ, env):
            result = client.chat("critique", prompts.CRITIQUE, "context", "task", thinking=True)
        return result, json.loads(self.mock.requests[-1]), self.mock.headers[-1]

    def test_ollama_needs_no_key_sends_no_thinking_costs_nothing_and_ignores_paid_caps(self):
        self.mock.reply = {"ok": 1}
        result, body, headers = self.sent(KERNO_LLM_PROVIDER="ollama", DEEPSEEK_API_KEY="", KERNO_LLM_MODEL="local-model",
                                          KERNO_LLM_BASE_URL=self.mock.url + "/v1/chat/completions", KERNO_LLM_DAILY_CAP_USD="0")
        self.assertEqual((result["usd"], body["model"]), (0.0, "local-model"))
        self.assertNotIn("thinking", body)
        self.assertNotIn("response_format", body)
        self.assertNotIn("Authorization", headers)
        self.assertEqual([r[1:3] for r in self.rows()], [("ok", 0.0)])
        self.assertEqual(client.PROVIDER_CAPABILITIES["ollama"]["base_url"], "http://127.0.0.1:11434/v1/chat/completions")
        self.assertEqual(client.Settings({"KERNO_LLM_PROVIDER": "ollama", "KERNO_LLM_MODEL": "m"}).require().endpoint, "http://127.0.0.1:11434/v1/chat/completions")

    def test_openai_cached_tokens_and_deepseek_cache_fields(self):
        self.mock.reply = {"ok": 1}
        self.mock.usage = {"prompt_tokens": 1000, "completion_tokens": 10, "prompt_tokens_details": {"cached_tokens": 800}}
        result, body, _ = self.sent(KERNO_LLM_PROVIDER="openai", OPENAI_API_KEY="k" * 24, KERNO_LLM_MODEL="gpt-x", KERNO_LLM_THINKING="on")
        self.assertNotIn("thinking", body)
        self.assertEqual((result["hit"], result["miss"], result["cache_pct"]), (800, 200, 80.0))
        _result, body, _ = self.sent(KERNO_LLM_PROVIDER="openrouter", OPENROUTER_API_KEY="k" * 24, KERNO_LLM_MODEL="x/y", KERNO_LLM_THINKING="on")
        self.assertNotIn("thinking", body)
        self.mock.usage = {"prompt_cache_hit_tokens": 900, "prompt_cache_miss_tokens": 100, "completion_tokens": 5, "prompt_tokens": 1000}
        result, body, _ = self.sent()
        self.assertEqual((result["hit"], result["miss"], body["thinking"]), (900, 100, {"type": "enabled"}))

    def test_static_prefix_is_identical_across_requests_and_off_never_connects(self):
        self.mock.reply = {"ok": 1}
        for context in ("first repo /a/b 2026-01-01", "second repo /c/d 2027-02-02"):
            client.chat("scout", prompts.SCOUT, context, "task " + context)
        digests = {hashlib.sha256(json.loads(b)["messages"][0]["content"].encode()).hexdigest() for b in self.mock.requests}
        self.assertEqual(digests, {hashlib.sha256(prompts.SCOUT.encode()).hexdigest()})
        before = len(self.mock.requests)
        with mock.patch.dict(os.environ, {"KERNO_LLM_PROVIDER": "off"}):
            with self.assertRaises(client.NotConfigured):
                client.chat("scout", "s", "c", "t")
        self.assertEqual(len(self.mock.requests), before)

    def test_prompts_module_has_nothing_dynamic(self):
        import ast
        import re
        with open(prompts.__file__, encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
        imports = [n for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom)) and getattr(n, "module", "") != "__future__"]
        calls = [n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)]
        self.assertEqual((imports, set(calls) - {"join"}), ([], set()))
        self.assertFalse([n for n in ast.walk(tree) if isinstance(n, ast.JoinedStr)])
        for name in ("SCOUT", "CRITIQUE", "EYE", "DISTILL"):
            self.assertIsNone(re.search(r"\b20\d\d-\d\d|[A-Za-z]:\\|/home/|/Users/|session[_ ]id", getattr(prompts, name)), name)


class SearchSafetyTest(Env):
    def test_syntax_characters_never_raise_and_still_find(self):
        repo = make_repo(self.tmp, "r")
        run_id = store.save_run("cmd", 0, "ran foo-bar then a::b and x.y() with \"unclosed quote\nplain line", 10, "x", source="run", cwd=repo)
        events.record("rid", "note", "touched foo-bar and a::b")
        owner = project.resolve(repo).repo_id
        for term in ("foo-bar", "a::b", '"unclosed', "x.y()", "()", "::", "-", '"', "a AND (", "NEAR(", "col:foo", "*", "\x00"):
            out = search.query(term, run_id, project=owner)
            self.assertTrue(out.startswith(("#", "kerno query")), (term, out))
            self.assertTrue(events.search("rid", term))
            views.find_symbols(term, cwd=repo)
        for term in ("foo-bar", "a::b", '"unclosed', "x.y()"):
            self.assertIn("L1:", search.query(term, run_id, project=owner), term)


class SymbolHardeningTest(Env):
    GO = ("package main\n\n// Server serves.\ntype Server struct {\n\tport int\n}\n\ntype Store interface {\n\tGet() int\n}\n\n"
          "func (s *Server) Start(ctx int) error {\n\treturn nil\n}\n\nfunc NewServer(port int) *Server {\n\treturn &Server{port}\n}\n")
    RUST = ("pub struct Cache {\n    size: usize,\n}\n\npub enum Kind { A, B }\n\npub(crate) trait Evict {\n    fn evict(&mut self);\n}\n\n"
            "impl<T> Evict for Cache {\n    pub async fn evict_all(&mut self, n: usize) {\n    }\n}\n\npub fn build_cache() -> Cache {\n    todo!()\n}\n")

    def test_go_rust_and_the_skips(self):
        repo = make_repo(self.tmp, "poly", {"srv/main.go": self.GO, "src/lib.rs": self.RUST})
        write(repo, "web/bundle.min.js", "function hidden(){}" + ";var a=1" * 200 + "\n")
        write(repo, "target/debug/gen.rs", "pub fn generated_thing() {}\n")
        write(repo, "node_modules/x/i.js", "function vendored(){}\n")
        write(repo, ".claude/worktrees/w/c.py", "def copied():\n    pass\n")
        out = views.find_symbols("Server", cwd=repo)
        for needle in ("struct Server", "Server.Start("):
            self.assertIn(needle, out)
        self.assertIn("NewServer(", views.find_symbols("NewServer", cwd=repo))
        rust = views.find_symbols("evict", cwd=repo)
        self.assertIn("Cache.evict_all(", rust)
        self.assertIn("trait Evict", rust)
        names = {r[1] for r in indexer.parse_rust(self.RUST)}
        self.assertTrue({"Cache", "Kind", "Evict", "evict_all", "build_cache"} <= names)
        self.assertIn(("class", "Store", "interface Store"), [r[:3] for r in indexer.parse_go(self.GO)])
        listed = views.build_map(cwd=repo)
        for banned in ("hidden", "generated_thing", "vendored", "copied"):
            self.assertNotIn(banned, listed)
        self.assertTrue(indexer.looks_minified("x" * 500))
        self.assertFalse(indexer.looks_minified("short\n" * 30))

    def test_a_junction_or_symlink_loop_is_not_walked(self):
        repo = make_repo(self.tmp, "loop", {"a.py": "def a():\n    pass\n"})
        link = os.path.join(repo, "again")
        if os.name == "nt":
            made = subprocess.run(["cmd", "/c", "mklink", "/J", link, repo], capture_output=True, timeout=30).returncode == 0
        else:
            os.symlink(repo, link)
            made = True
        self.assertTrue(made)
        self.assertEqual([rel for rel, _abs in indexer.iter_source_files(repo)], ["a.py"])


class MaintenanceTest(Env):
    def test_checkpoint_and_prune_trims_logs_and_keeps_knowledge(self):
        conn = db.connect()
        old = time.time() - 120 * 86400
        for created in (old, time.time()):
            conn.execute("INSERT INTO telemetry_events(created_at, component, action) VALUES (?, 'x', 'y')", (created,))
            conn.execute("INSERT INTO session_events(repo_id, created_at, kind, summary) VALUES ('r', ?, 'note', 's')", (created,))
        conn.execute("INSERT INTO spec_capsules(repo_id, slug, gear, summary_md, created_at, updated_at) VALUES ('r','s','deep','keep',?,?)", (old, old))
        conn.execute("INSERT INTO instincts(scope, rule_text, status, created_at, updated_at) VALUES ('r','keep me','approved',?,?)", (old, old))
        done = db.checkpoint_and_prune(conn)
        self.assertEqual((done["telemetry_events"], done["session_events"], done["wal_busy"]), (1, 1, False))
        for index in range(30):
            conn.execute("INSERT INTO telemetry_events(created_at, component, action) VALUES (?, 'x', ?)", (time.time(), str(index)))
        with mock.patch.object(db, "KEEP_ROWS", 10):
            db.checkpoint_and_prune(conn)
        self.assertEqual(conn.execute("SELECT COUNT(*), MIN(CAST(action AS INTEGER)) FROM telemetry_events").fetchone(), (10, 20))
        self.assertEqual([conn.execute("SELECT COUNT(*) FROM " + t).fetchone()[0] for t in ("spec_capsules", "instincts")], [1, 1])
        conn.execute("INSERT INTO telemetry_events(created_at, component, action) VALUES (?, 'x', 'ancient')", (old,))
        conn.close()
        repo = make_repo(self.tmp, "r")
        with mock.patch.object(project, "DEADLINE", project.DEADLINE), mock.patch.object(lifecycle, "SESSION_END_BUDGET", 60.0):              # maintenance only runs when time is left: a slow CI runner skips it
            self.assertEqual(lifecycle.session_end({"cwd": repo, "reason": "other"}), 0)
        conn = db.connect()
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM telemetry_events WHERE action='ancient'").fetchone()[0], 0)
        conn.close()
        with open(os.path.join(self.home, "kerno.sqlite"), "wb") as fh:
            fh.write(b"not a database at all")
        self.assertEqual(self.hook("session-end", {"cwd": repo}, cwd=repo).returncode, 0)          # fail-open


class CrossPlatformFixesTest(Env):
    def test_a_lock_while_opening_is_retried_and_other_errors_are_not(self):
        import sqlite3
        real, failures = db.migrate, [sqlite3.OperationalError("database is locked")] * 2

        def flaky(conn):
            if failures:
                raise failures.pop()
            return real(conn)

        with mock.patch.object(db, "migrate", flaky):
            db.connect().close()
        self.assertEqual(failures, [])
        with mock.patch.object(db, "migrate", side_effect=sqlite3.OperationalError("disk I/O error")) as broken:
            with self.assertRaises(sqlite3.OperationalError):
                db.connect()
        self.assertEqual(broken.call_count, 1)

    def test_a_windows_interpreter_path_never_keeps_backslashes_on_any_system(self):
        command = hookconfig.hook_command("pre-tool", "C:\\Python312\\python.exe")
        self.assertNotIn("\\", command)
        self.assertIn('"C:/Python312/python.exe"', command)


class BudgetAndHookRepairTest(Env):
    def setUp(self):
        super().setUp()
        self.user = os.path.join(self.tmp, "user")
        self.proj = os.path.join(self.tmp, "proj")
        os.makedirs(self.user)
        os.makedirs(self.proj)
        patcher = mock.patch.object(hookaudit.Path, "home", return_value=hookaudit.Path(self.user))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_budget_lists_the_whole_stack_and_never_keeps_a_secret_value(self):
        secret = "Zq9" + "k4Lm" * 6
        write(self.proj, ".mcp.json", json.dumps({"mcpServers": {"alpha": {"command": "x", "env": {"API_KEY": secret}, "args": [secret]}}}))
        write(self.user, ".claude.json", json.dumps({"oauthAccount": {"token": secret}, "mcpServers": {"beta": {"headers": {"Authorization": secret}}},
                                                     "projects": {self.proj: {"mcpServers": {"gamma": {"url": secret}}}}}))
        write(self.proj, ".claude/agents/reviewer.md", "---\nname: reviewer\ndescription: reviews\n---\nbody" * 1)
        write(self.proj, ".claude/commands/mine.md", "---\ndescription: mine\n---\n")
        write(self.user, ".claude/commands/kerno-plan.md", "---\ndescription: k\n---\n<!-- kerno-managed -->\n")
        report = budget.run(self.proj, 200_000, self.user)
        rows = {r["item"]: r["files"] for r in report["rows"]}
        self.assertEqual((rows["project commands"], rows["project commands (Kerno)"], rows["user commands (Kerno)"], rows["project .claude/agents"]), (1, 0, 1, 1))
        self.assertEqual(report["mcp_servers"], ["alpha", "beta", "gamma"])
        self.assertNotIn(secret, budget.render(report) + json.dumps(report))
        with open(os.path.join(self.proj, ".mcp.json"), "rb") as fh:
            parsed = json.loads(fh.read(), object_pairs_hook=budget._names_only)
        self.assertNotIn(secret, json.dumps(parsed))

    def kerno_groups(self, event, command=None, matcher=None):
        group = dict(hookconfig.render()["hooks"][event][0])
        if command:
            group["hooks"] = [dict(group["hooks"][0], command=command)]
        if matcher:
            group["matcher"] = matcher
        return group

    def commands(self, path):
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return [(event, h["command"]) for event, groups in data.get("hooks", {}).items() for g in groups for h in g["hooks"]]

    def test_duplicates_dead_python_and_drift_are_reported_then_repaired(self):
        dead = '"%s/no/python.exe" -I -S "%s" pre-tool' % (self.tmp.replace("\\", "/"), hookconfig.ENTRY.as_posix())
        mine = {"type": "command", "command": "python my_hook.py"}
        user = write(self.user, ".claude/settings.json", json.dumps({"hooks": {"PreToolUse": [self.kerno_groups("PreToolUse", dead)],
                                                                              "PostToolUse": [self.kerno_groups("PostToolUse", matcher="Bash")]}}))
        local = write(self.proj, ".claude/settings.local.json", json.dumps({"hooks": {"PreToolUse": [self.kerno_groups("PreToolUse"), {"hooks": [mine]}],
                                                                                    "SessionStart": [self.kerno_groups("SessionStart"), self.kerno_groups("SessionStart")]}}))
        kinds = sorted({(i["kind"], i["event"]) for i in hookaudit.inspect(self.proj)[0]})
        self.assertEqual(kinds, [("DEAD_PATH", "PreToolUse"), ("DUPLICATE", "PreToolUse"), ("DUPLICATE", "SessionStart"), ("HOOK_DRIFT", "PostToolUse")])
        report = doctor.collect(self.proj)
        self.assertEqual(report["verdict"], "HOOK_DRIFT")
        self.assertIn("DUPLICATE PreToolUse", doctor.render(report))
        before = self.commands(user), self.commands(local)
        doctor_fix.repair_hooks(self.proj, dry_run=True)
        self.assertEqual((self.commands(user), self.commands(local)), before)
        doctor_fix.repair_hooks(self.proj, dry_run=False)
        self.assertEqual(hookaudit.inspect(self.proj)[0], [])
        self.assertEqual(sorted(self.commands(user))[1], ("PreToolUse", hookconfig.hook_command("pre-tool")))
        self.assertEqual(sorted(c for _e, c in self.commands(local)), sorted([mine["command"], hookconfig.hook_command("session-start")]))
        for folder in (os.path.dirname(user), os.path.dirname(local)):
            self.assertTrue([n for n in os.listdir(folder) if ".kerno-backup-" in n])

    def test_last_hook_seen_at(self):
        self.assertIsNone(doctor.last_hook_seen_at())
        done = subprocess.run([sys.executable, "-I", "-S", ENTRY, "post-tool"], input=b'{"tool_name":"Read"}', capture_output=True,
                              env=dict(os.environ, KERNO_HOME=self.home), timeout=60)
        self.assertEqual(done.returncode, 0)
        self.assertRegex(doctor.last_hook_seen_at(), r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$")
        self.assertIn("last_hook_seen_at: 2", doctor.render(doctor.collect(self.proj)))


if __name__ == "__main__":
    unittest.main()
