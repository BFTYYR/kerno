import json
import os
import sys
import time
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.dirname(__file__))

from kerno import db, doctor, installer, project  # noqa: E402
from kerno.instincts import engine  # noqa: E402
from kerno.memory import events, notes  # noqa: E402
from kerno.shield import redactor  # noqa: E402
from kerno.symbols import indexer, views  # noqa: E402
from kerno.verify import pipeline, scanner  # noqa: E402
from test_phase4_verify_and_instincts import FAKE_GH, Env, git, make_repo  # noqa: E402

PY_SOURCE = '''"""Billing module."""
import os


class Invoice(Base):
    """An invoice."""

    def total(self, tax: float = 0.2) -> float:
        """Sum with tax."""
        return 1

    async def send(self):
        return 2


def compute_total(items, discount=0):
    """Add the items up."""
    return sum(items)


async def fetch_rate(currency):
    return 1.0
'''
JS_SOURCE = '''// Cart helpers
export function addToCart(item, qty) {
  return [item, qty];
}

/** The cart store */
export class CartStore extends Store {
  clear() {}
}

export const priceOf = async (item) => {
  return 1;
};
'''


def seed(root):
    for rel, text in {"billing/invoice.py": PY_SOURCE, "web/cart.js": JS_SOURCE, "README.md": "# demo\n"}.items():
        full = os.path.join(root, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as fh:
            fh.write(text)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "seed")


class NetRoiTest(Env):
    def test_negative_net_roi_after_subtracting_injected_tokens_and_denial_penalty_is_flagged(self):
        db.record_telemetry("post_tool", "compress", bytes_in=40_000, bytes_out=4_000, duration_ms=50)        # gross: 36,000 B = 9,000 tokens
        roi = doctor.roi()
        self.assertEqual((roi["gross_saved_tokens"], roi["net_roi_tokens"], roi["flags"]), (9000, 9000, []))
        db.record_telemetry("session_start", "inject", injected_chars=8_000)                                    # -2,000 tokens
        db.record_telemetry("pre_tool", "deny", denial_penalty=8000)                                            # -8,000 tokens (one refused turn)
        roi = doctor.roi()
        self.assertEqual((roi["injected_tokens"], roi["denial_penalty_tokens"], roi["net_roi_tokens"]), (2000, 8000, -1000))
        self.assertEqual(roi["flags"], ["NET_NEGATIVE"])
        self.assertIn("NET_NEGATIVE", doctor.render(doctor.collect(os.path.join(self.tmp, "none"))))

    def test_a_shield_deny_in_the_hook_is_charged_the_default_8000_token_penalty(self):
        repo = make_repo(self.tmp, "alpha")
        result = self.hook("pre-tool", {"tool_name": "Bash", "cwd": repo, "tool_input": {"command": "rm -rf /"}})
        self.assertEqual(result.returncode, 2)
        self.assertEqual(doctor.roi()["denial_penalty_tokens"], 8000)

    def test_a_blocked_huge_read_is_a_redirect_not_a_penalty_and_never_a_fake_net_negative(self):
        repo = make_repo(self.tmp, "alpha")
        big = os.path.join(repo, "huge.py")
        with open(big, "w", encoding="utf-8") as fh:
            fh.write(("x = 1" + chr(10)) * 30000)
        size = os.path.getsize(big)
        for _ in range(2):                                                                     # twice: a redirect must not turn into a guard_block rule either
            result = self.hook("pre-tool", {"tool_name": "Read", "cwd": repo, "tool_input": {"file_path": big}})
            self.assertEqual(result.returncode, 2)
            self.assertIn("query --file", result.stderr.decode("utf-8"))
        db.record_telemetry("post_tool", "compress", bytes_in=20_000, bytes_out=2_000, duration_ms=30)     # some real saving as well
        roi = doctor.roi()
        self.assertEqual((roi["redirect_count"], roi["avoided_bytes"], roi["denial_penalty_tokens"]), (2, 2 * size, 0))
        self.assertEqual(roi["shield_blocks"], 0)
        self.assertEqual(roi["flags"], [])
        self.assertGreater(roi["net_roi_tokens"], 0)
        text = doctor.render(doctor.collect(os.path.join(self.tmp, "none")))
        self.assertNotIn("NET_NEGATIVE", text)
        self.assertIn("redirects: 2", text)
        self.assertIn("kept out of the context", text)
        self.assertEqual(engine.list_rules(project.resolve(repo).repo_id, "all"), [])
        only = self.tmp + "/only_redirects"
        os.makedirs(only)
        os.environ["KERNO_HOME"] = os.path.join(self.tmp, "home2")                                # a home with ONLY redirects: still no fake NET_NEGATIVE
        try:
            import subprocess
            payload = json.dumps({"tool_name": "Read", "cwd": repo, "tool_input": {"file_path": big}}).encode("utf-8")
            subprocess.run([sys.executable, "-I", "-S", os.path.join(ROOT, "bin", "kerno_hook.py"), "pre-tool"], input=payload, capture_output=True, timeout=60,
                           env=dict(os.environ, KERNO_HOME=os.path.join(self.tmp, "home2")))
            fresh = doctor.roi()
            self.assertEqual((fresh["redirect_count"], fresh["net_roi_tokens"], fresh["flags"]), (1, 0, []))
        finally:
            os.environ["KERNO_HOME"] = self.home

    def test_a_real_denial_is_still_charged_and_flagged_even_next_to_redirects(self):
        repo = make_repo(self.tmp, "alpha")
        big = os.path.join(repo, "huge.py")
        with open(big, "w", encoding="utf-8") as fh:
            fh.write(("x = 1" + chr(10)) * 30000)
        self.hook("pre-tool", {"tool_name": "Read", "cwd": repo, "tool_input": {"file_path": big}})
        self.assertEqual(self.hook("pre-tool", {"tool_name": "Bash", "cwd": repo, "tool_input": {"command": "rm -rf /"}}).returncode, 2)
        roi = doctor.roi()
        self.assertEqual((roi["redirect_count"], roi["shield_blocks"], roi["denial_penalty_tokens"]), (1, 1, 8000))
        self.assertEqual(roi["flags"], ["NET_NEGATIVE"])

    def test_a_component_with_nothing_to_show_for_seven_days_is_dead_weight(self):
        old = time.time() - 9 * 86400
        conn = db.connect()
        try:
            conn.execute("INSERT INTO telemetry_events(created_at, component, action, injected_chars) VALUES (?,?,?,0)", (old, "session_start", "inject"))
            conn.execute("INSERT INTO telemetry_events(created_at, component, action, injected_chars) VALUES (?,?,?,0)", (time.time() - 3600, "session_start", "inject"))
        finally:
            conn.close()
        text = " | ".join(doctor.dead_weight())
        self.assertIn("DEAD_WEIGHT: PostToolUse fold saved nothing in the last 7 days", text)
        self.assertIn("DEAD_WEIGHT: SessionStart ran 1 times in 7 days and injected nothing", text)


class SymbolIndexTest(Env):
    def setUp(self):
        super().setUp()
        self.repo = make_repo(self.tmp, "shop")
        seed(self.repo)
        self.rid = project.resolve(self.repo).repo_id

    def test_python_and_js_symbols_are_extracted_without_running_code(self):
        py = {(k, n) for k, n, *_ in indexer.parse_python(PY_SOURCE)}
        self.assertEqual(py, {("class", "Invoice"), ("method", "total"), ("method", "send"), ("def", "compute_total"), ("async_def", "fetch_rate")})
        js = {(k, n) for k, n, *_ in indexer.parse_js(JS_SOURCE)}
        self.assertEqual(js, {("js_func", "addToCart"), ("js_class", "CartStore"), ("js_func", "priceOf")})
        sig = {n: s for _k, n, s, *_ in indexer.parse_python(PY_SOURCE)}
        self.assertEqual(sig["compute_total"], "compute_total(items, discount=0)")
        self.assertIn("Invoice.total(self, tax: float=0.2) -> float", sig["total"])
        doc = {n: d for _k, n, _s, _a, _b, d in indexer.parse_python(PY_SOURCE)}
        self.assertEqual(doc["compute_total"], "Add the items up.")

    def test_a_python_file_is_never_executed_while_indexing(self):
        marker = os.path.join(self.tmp, "ran.txt")
        with open(os.path.join(self.repo, "evil.py"), "w", encoding="utf-8") as fh:
            fh.write("open(%r, 'w').write('x')\ndef harmless():\n    pass\n" % marker)
        views.build_map(self.repo)
        self.assertFalse(os.path.exists(marker))
        self.assertIn("harmless", views.find_symbols("harmless", cwd=self.repo))

    def test_incremental_scan_rereads_only_changed_files(self):
        first = indexer.scan(self.rid, self.repo)
        self.assertEqual((first["scanned"], first["unchanged"]), (2, 0))
        second = indexer.scan(self.rid, self.repo)
        self.assertEqual((second["scanned"], second["unchanged"]), (0, 2))
        path = os.path.join(self.repo, "billing", "invoice.py")
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("\n\ndef added_later():\n    pass\n")
        third = indexer.scan(self.rid, self.repo)
        self.assertEqual((third["scanned"], third["unchanged"]), (1, 1))
        self.assertIn("added_later", views.find_symbols("added_later", cwd=self.repo))
        os.remove(path)
        self.assertEqual(indexer.scan(self.rid, self.repo)["removed"], 1)
        self.assertIn("no symbol matches", views.find_symbols("compute_total", cwd=self.repo))

    def test_files_over_256kb_are_recorded_but_never_parsed_and_excluded_dirs_are_never_walked(self):
        with open(os.path.join(self.repo, "big.py"), "w", encoding="utf-8") as fh:
            fh.write("def big_function():\n    pass\n" + "# pad\n" * 60000)
        for rel in ("node_modules/pkg/x.js", ".venv/lib/y.py", ".claude/worktrees/a/z.py", "dist/out.js"):
            os.makedirs(os.path.dirname(os.path.join(self.repo, rel)), exist_ok=True)
            with open(os.path.join(self.repo, rel), "w", encoding="utf-8") as fh:
                fh.write("function hidden_symbol() {}\ndef hidden_symbol(): pass\n")
        stats = indexer.scan(self.rid, self.repo)
        self.assertEqual(stats["skipped_large"], 1)
        self.assertIn("no symbol matches", views.find_symbols("big_function", cwd=self.repo))
        self.assertIn("no symbol matches", views.find_symbols("hidden_symbol", cwd=self.repo))
        self.assertGreater(os.path.getsize(os.path.join(self.repo, "big.py")), indexer.MAX_FILE_BYTES)

    def test_a_broken_file_does_not_stop_the_scan(self):
        with open(os.path.join(self.repo, "broken.py"), "w", encoding="utf-8") as fh:
            fh.write("def oops(:\n")
        stats = indexer.scan(self.rid, self.repo)
        self.assertEqual(stats["errors"], 1)
        self.assertIn("compute_total", views.find_symbols("compute_total", cwd=self.repo))

    def test_map_is_compact_capped_and_scoped(self):
        text = views.build_map(self.repo)
        self.assertLessEqual(len(text), 3500)
        for must in ("billing/invoice.py", "class Invoice(total,send)", "compute_total", "web/cart.js", "addToCart", "class CartStore"):
            self.assertIn(must, text)
        scoped = views.build_map(self.repo, scope="web")
        self.assertIn("addToCart", scoped)
        self.assertNotIn("compute_total", scoped)
        for i in range(80):                                                                   # a big repo must still fit: ranked files, the rest summarized
            with open(os.path.join(self.repo, "mod_%02d.py" % i), "w", encoding="utf-8") as fh:
                fh.write("\n".join("def function_number_%d_in_%d(a, b):\n    return a" % (j, i) for j in range(12)))
        big = views.build_map(self.repo, max_chars=1500)
        self.assertLessEqual(len(big), 1500)
        self.assertIn("more files", big)

    def test_sym_finds_the_definition_with_lines_signature_doc_and_call_sites(self):
        with open(os.path.join(self.repo, "checkout.py"), "w", encoding="utf-8") as fh:
            fh.write("from billing.invoice import compute_total\n\n\ndef pay(items):\n    return compute_total(items)\n")
        text = views.find_symbols("compute_total", cwd=self.repo)
        self.assertLessEqual(len(text), 3000)
        self.assertIn("billing/invoice.py:", text)
        self.assertIn("compute_total(items, discount=0)", text)
        self.assertIn("Add the items up.", text)
        self.assertIn("checkout.py:5", text)                                                  # a caller
        words = views.find_symbols("cart store", cwd=self.repo)
        self.assertIn("CartStore", words)

    def test_symbols_never_leak_into_another_repository(self):
        other = make_repo(self.tmp, "blog")
        with open(os.path.join(other, "post.py"), "w", encoding="utf-8") as fh:
            fh.write("def render_post():\n    pass\n")
        git(other, "add", "-A")
        git(other, "commit", "-q", "-m", "x")
        self.assertIn("render_post", views.find_symbols("render_post", cwd=other))
        self.assertIn("no symbol matches", views.find_symbols("render_post", cwd=self.repo))
        self.assertIn("no symbol matches", views.find_symbols("compute_total", cwd=other))

    def test_cli_map_and_sym_run_end_to_end(self):
        out = self.kerno("map", cwd=self.repo).stdout.decode("utf-8")
        self.assertIn("compute_total", out)
        out = self.kerno("sym", "compute_total", cwd=self.repo).stdout.decode("utf-8")
        self.assertIn("billing/invoice.py", out)


class QueryFileAndEventsTest(Env):
    def test_query_file_returns_matching_lines_with_context_redacted_and_capped(self):
        path = os.path.join(self.tmp, "big.log")
        with open(path, "w", encoding="utf-8") as fh:
            for i in range(1, 9001):
                fh.write("line %d filler text for a very large log file\n" % i)
                if i == 4321:
                    fh.write("ERROR the needle is here, key=%s\n" % FAKE_GH)
        out = views.query_file(path, "needle", cwd=self.tmp)
        self.assertIn("the needle is here", out)
        self.assertIn("line 4321 filler", out)                                                # context before
        self.assertIn("line 4322 filler", out)                                                # context after
        self.assertNotIn(FAKE_GH, out)
        self.assertLessEqual(len(out), 4000)
        self.assertIn("no line of", views.query_file(path, "absent_term_zzz", cwd=self.tmp))
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(("needle " * 40 + "\n") * 500)
        self.assertLessEqual(len(views.query_file(path, "needle", cwd=self.tmp)), 4000)

    def test_query_file_refuses_secret_files_and_missing_files(self):
        secret = os.path.join(self.tmp, ".env")
        with open(secret, "w", encoding="utf-8") as fh:
            fh.write("A=1\n")
        self.assertIn("will not read it", views.query_file(secret, "A", cwd=self.tmp))
        self.assertIn("is not a file", views.query_file("nope.txt", "A", cwd=self.tmp))

    def test_the_read_refusal_names_query_file_and_sym(self):
        big = os.path.join(self.tmp, "huge.py")
        with open(big, "w", encoding="utf-8") as fh:
            fh.write("x = 1\n" * 30000)
        result = self.hook("pre-tool", {"tool_name": "Read", "cwd": self.tmp, "tool_input": {"file_path": big}})
        self.assertEqual(result.returncode, 2)
        message = result.stderr.decode("utf-8")
        self.assertIn("query --file", message)
        self.assertIn(" sym ", message)
        self.assertIn("offset/limit", message)

    def test_events_are_indexed_by_pre_compact_and_session_end_and_isolated_per_repository(self):
        repo = make_repo(self.tmp, "alpha")
        other = make_repo(self.tmp, "beta")
        with open(os.path.join(repo, "decision_file.py"), "w", encoding="utf-8") as fh:
            fh.write("x = 1\n")
        self.hook("pre-compact", {"trigger": "auto", "cwd": repo, "session_id": "s1"})
        self.hook("session-end", {"reason": "other", "cwd": repo, "session_id": "s1"})
        rid, oid = project.resolve(repo).repo_id, project.resolve(other).repo_id
        found = events.search(rid, "Compaction")                                                # worded by Kerno itself: independent of how fast git answered
        self.assertIn("pre_compact", found)
        self.assertIn("session_end", events.search(rid, "Session ended"))
        self.assertIn("nothing recorded", events.search(oid, "Compaction"))                    # another repository: 0 leakage
        self.assertIn("nothing recorded", events.search(oid, "Session ended"))
        out = self.kerno("query", "--scope", "events", "Compaction", cwd=repo).stdout.decode("utf-8")
        self.assertIn("pre_compact", out)
        events.record(rid, "note", "token %s in a note" % FAKE_GH)
        self.assertNotIn(FAKE_GH, events.search(rid, "note"))


class InstinctMathTest(Env):
    def test_effective_confidence_decays_005_per_full_30_days_and_is_clamped(self):
        now = 1_000_000_000.0
        day = 86400.0
        self.assertEqual(engine.effective(0.85, now, now), 0.85)
        self.assertEqual(engine.effective(0.85, now - 29 * day, now), 0.85)
        self.assertEqual(engine.effective(0.85, now - 30 * day, now), 0.80)
        self.assertEqual(engine.effective(0.85, now - 95 * day, now), 0.70)
        self.assertEqual(engine.effective(0.45, now - 3000 * day, now), 0.0)
        self.assertEqual(engine.effective(2.0, now, now), 0.95)

    def test_candidate_approve_confirm_and_contradict_follow_the_spec(self):
        pid = project.resolve(make_repo(self.tmp, "alpha")).repo_id
        made = engine.add("Run the formatter before committing.", "it failed ci once", pid)
        self.assertEqual(engine.list_rules(pid, "all")[0]["confidence"], 0.45)
        engine.add("Run the formatter before committing.", "again", pid, source="manual")           # more evidence confirms: +0.15
        self.assertEqual(engine.list_rules(pid, "all")[0]["confidence"], 0.60)
        engine.set_status(made["id"], "approved", pid)
        self.assertEqual(engine.list_rules(pid, "all")[0]["confidence"], 0.85)                  # explicit approval
        self.assertEqual(engine.adjust(made["id"], pid, engine.CONF_CONFIRM)["confidence"], 0.95)   # cap
        after = engine.adjust(made["id"], pid, -engine.CONF_CONTRADICT, contradiction=True)
        self.assertEqual((after["confidence"], after["contradictions"]), (0.70, 1))
        self.assertEqual(engine.approved_rules(pid), ["Run the formatter before committing."])
        engine.adjust(made["id"], pid, -engine.CONF_CONTRADICT, contradiction=True)
        self.assertEqual(engine.approved_rules(pid), [])                                         # 0.45 < 0.60: stays out of the session
        self.assertEqual(engine.list_rules(pid, "approved")[0]["contradictions"], 2)

    def test_manual_add_with_approve_is_085_and_old_rules_fade_out_of_sessions(self):
        pid = project.resolve(make_repo(self.tmp, "alpha")).repo_id
        engine.add("Always check the lockfile.", "manual", pid, approve=True)
        self.assertEqual(engine.approved_rules(pid), ["Always check the lockfile."])
        conn = db.connect()
        try:
            conn.execute("UPDATE instincts SET last_active_at = ?", (time.time() - 200 * 86400,))     # 6 periods: 0.85 - 0.30 = 0.55
        finally:
            conn.close()
        self.assertEqual(engine.approved_rules(pid), [])
        self.assertEqual(engine.list_rules(pid, "approved")[0]["confidence"], 0.55)

    def test_global_promotion_needs_two_repositories_and_080(self):
        a, b = (project.resolve(make_repo(self.tmp, n)).repo_id for n in ("alpha", "beta"))
        made = engine.add("Keep migrations append-only.", "manual", a, approve=True)
        engine.add("Keep migrations append-only.", "second repo", b)
        self.assertEqual(engine.promote(made["id"], a)["projects"], 2)
        weak = engine.add("A weak rule.", "x", a)
        engine.add("A weak rule.", "y", b)
        with self.assertRaises(engine.InstinctError) as caught:
            engine.promote(weak["id"], a)
        self.assertIn("0.80", str(caught.exception))

    def test_guard_block_becomes_a_candidate_on_the_second_identical_block(self):
        pid = project.resolve(make_repo(self.tmp, "alpha")).repo_id
        reason = "Kerno shield: 120 KB file; a raw Read would flood the context."
        self.assertIsNone(engine.record_guard_block(pid, reason))
        made = engine.record_guard_block(pid, reason.replace("120", "300"))                        # the same block, a different number
        self.assertEqual(made["status"], "candidate")
        rule = engine.list_rules(pid, "candidate")[0]
        self.assertEqual(rule["confidence"], 0.45)
        self.assertIn("blocked this twice", rule["rule"])
        self.assertNotIn("approved", engine.approved_rules(pid))
        self.assertEqual(engine.approved_rules(pid), [])

    def test_two_real_denials_in_the_hook_create_the_candidate(self):
        repo = make_repo(self.tmp, "alpha")
        for _ in range(2):
            self.assertEqual(self.hook("pre-tool", {"tool_name": "Bash", "cwd": repo, "tool_input": {"command": "rm -rf /"}}).returncode, 2)
        rules = engine.list_rules(project.resolve(repo).repo_id, "candidate")
        self.assertEqual(len(rules), 1)

    def test_import_redacts_and_rejects_paths_and_code_and_never_approves(self):
        pid = project.resolve(make_repo(self.tmp, "alpha")).repo_id
        shared = os.path.join(self.tmp, "shared.json")
        with open(shared, "w", encoding="utf-8") as fh:
            json.dump({"rules": ["Prefer small commits.", {"rule": "Rotate %s after a leak." % FAKE_GH, "evidence": "incident"},
                                 "Edit D:\\work\\proj\\a.py by hand.", "Do ```rm -rf``` never.", "line one\nline two", 42]}, fh)
        result = engine.import_file(shared, pid)
        self.assertEqual(result["accepted"], 2)
        self.assertEqual(len(result["rejected"]), 4)
        rules = engine.list_rules(pid, "all")
        self.assertTrue(all(r["status"] == "candidate" for r in rules))
        self.assertNotIn(FAKE_GH, " ".join(r["rule"] for r in rules))
        self.assertEqual(engine.approved_rules(pid), [])
        self.assertEqual(self.kerno("instinct", "import", shared, cwd=make_repo(self.tmp, "gamma")).returncode, 0)

    def test_cli_confirm_and_contradict(self):
        repo = make_repo(self.tmp, "alpha")
        self.kerno("instinct", "add", "--rule", "Use the lockfile.", "--evidence", "manual", "--approve", cwd=repo)
        out = self.kerno("instinct", "contradict", "1", cwd=repo).stdout.decode("utf-8")
        self.assertIn("0.60", out)
        self.assertIn("conf=0.60", self.kerno("instinct", "list", "--status", "all", cwd=repo).stdout.decode("utf-8"))


class SessionNotesAndInstallerTest(Env):
    def test_session_save_load_list_delete_are_per_repo_redacted_and_capped(self):
        repo, other = make_repo(self.tmp, "alpha"), make_repo(self.tmp, "beta")
        out = self.kerno("session", "save", "api-work", "next step: wire the endpoint; key=%s" % FAKE_GH, cwd=repo)
        self.assertEqual(out.returncode, 0, out.stderr)
        loaded = self.kerno("session", "load", "api-work", cwd=repo).stdout.decode("utf-8")
        self.assertIn("wire the endpoint", loaded)
        self.assertNotIn(FAKE_GH, loaded)
        self.assertEqual(self.kerno("session", "load", "api-work", cwd=other).returncode, 1)       # another repository cannot read it
        self.assertIn("api-work", self.kerno("session", "list", cwd=repo).stdout.decode("utf-8"))
        rid = project.resolve(repo).repo_id
        notes.save(rid, "long", "x" * 5000)
        self.assertEqual(len(notes.load(rid, "long")), notes.MAX_CHARS)
        self.assertIn("deleted", self.kerno("session", "delete", "long", cwd=repo).stdout.decode("utf-8"))
        self.assertIn("api-work", events.search(rid, "wire endpoint"))                              # notes are searchable events too

    def test_migrate_removes_legacy_hooks_backs_up_and_keeps_everything_else(self):
        proj = os.path.join(self.tmp, "proj")
        os.makedirs(os.path.join(proj, ".claude"))
        keep = {"type": "command", "command": "python cloud_deps.py", "timeout": 180}
        original = {"permissions": {"allow": ["Bash(ls)"]}, "hooks": {
            "SessionStart": [{"hooks": [keep, {"type": "command", "command": 'python tools/harness/session_memory.py session-start'}]}],
            "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": 'python .claude/hooks/trim_output.py'}]}],
            "PreCompact": [{"hooks": [{"type": "command", "command": 'python tools/ctx_slim/dispatcher.py --event PreCompact'}]}]}}
        path = os.path.join(proj, ".claude", "settings.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(original, fh)
        dry = self.kerno("install", "--migrate", "--dry-run", "--target", proj)
        self.assertIn("MIGRATED", dry.stdout.decode("utf-8"))
        with open(path, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), original)                                             # dry-run: untouched
        done = self.kerno("install", "--migrate", "--target", proj)
        self.assertEqual(done.returncode, 0, done.stderr)
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        commands = [h["command"] for groups in data["hooks"].values() for g in groups for h in g["hooks"]]
        self.assertTrue(any("cloud_deps.py" in c for c in commands))                                # the user's own hook survives
        self.assertFalse(any(("session_memory" in c or "trim_output" in c or "ctx_slim" in c) for c in commands))
        self.assertEqual(len(installer_kerno(data)), 6)
        self.assertEqual(data["permissions"], original["permissions"])
        self.assertTrue(any(".kerno-backup-" in n for n in os.listdir(os.path.join(proj, ".claude"))))
        self.assertEqual(self.kerno("doctor", "--target", proj).returncode, 0)                      # no conflict left

    def test_install_without_migrate_only_reports_legacy_hooks(self):
        proj = os.path.join(self.tmp, "proj2")
        os.makedirs(os.path.join(proj, ".claude"))
        with open(os.path.join(proj, ".claude", "settings.json"), "w", encoding="utf-8") as fh:
            json.dump({"hooks": {"SessionEnd": [{"hooks": [{"type": "command", "command": "python tools/harness/session_memory.py session-end"}]}]}}, fh)
        out = self.kerno("install", "--target", proj).stdout.decode("utf-8")
        self.assertIn("CONFLICT", out)
        with open(os.path.join(proj, ".claude", "settings.json"), encoding="utf-8") as fh:
            self.assertIn("session_memory", fh.read())

    def test_every_slash_command_ships(self):
        self.assertEqual(len(installer.COMMAND_FILES), 20)
        self.assertEqual(set(installer._command_sources()), set(installer.COMMAND_FILES))


def installer_kerno(data):
    return [h for groups in data["hooks"].values() for g in groups for h in g["hooks"] if installer.is_kerno(h)]


class VerifyHygieneTest(Env):
    def test_ast_warns_about_subprocess_without_timeout_and_numeric_idor_routes(self):
        source = ("import subprocess\nsubprocess.run(['a'])\nsubprocess.check_output(['b'], timeout=3)\nsubprocess.call(['c'], **opts)\n"
                  "@app.route('/c/<int:card_id>')\ndef card(card_id):\n    pass\n")
        found = scanner.scan_python("a.py", source) + scanner.scan_text("a.py", source)
        rules = sorted((f.rule, f.line) for f in found)
        self.assertEqual(rules, [("idor-route", 5), ("subprocess-no-timeout", 2)])
        self.assertTrue(all(f.level == "WARN" for f in found))
        self.assertEqual(scanner.scan_text("a.py", "@app.route('/item/<int:n>')\n")[0].rule, "idor-route")
        self.assertEqual(scanner.scan_text("a.py", "@app.route('/c/<token>')\n"), [])

    def test_diff_phase_warns_on_patch_scripts_big_binaries_and_mixed_line_endings(self):
        repo = make_repo(self.tmp, "hyg", {"a.txt": "one\ntwo\nthree\n"})
        with open(os.path.join(repo, "patch_fix.py"), "w", encoding="utf-8") as fh:
            fh.write("print(1)\n")
        with open(os.path.join(repo, "blob.bin"), "wb") as fh:
            fh.write(bytes(3 * 1024 * 1024))
        with open(os.path.join(repo, "a.txt"), "wb") as fh:
            fh.write(b"one\r\ntwo\r\nthree\nfour\n")
        phase = pipeline.phase_diff(repo, ".")
        self.assertEqual(phase.status, "WARN")
        self.assertEqual(sorted(f["rule"] for f in phase.findings), ["big-binary", "line-ending-shift", "patch-script"])

    def test_a_clean_whole_file_crlf_checkout_is_not_a_shift(self):
        repo = make_repo(self.tmp, "crlf", {"a.txt": "one\ntwo\n"})
        with open(os.path.join(repo, "a.txt"), "wb") as fh:
            fh.write(b"one\r\ntwo\r\nthree\r\n")                                                  # uniform CRLF (what core.autocrlf does)
        self.assertEqual(pipeline.phase_diff(repo, ".").status, "PASS")


class RedactorFalsePositiveTest(unittest.TestCase):
    def test_code_that_merely_mentions_secret_words_is_not_masked_but_real_secrets_are(self):
        for code in ("BUDGET_TOKENS = 1500", "_SECRET_HINTS = (", "_SECRET_FILE = re.compile(", "_SECRET_RULES = None", '_TOKEN = re.compile(r"[a-z]+")'):
            self.assertEqual(redactor.redact(code), code, code)
        for secret in ("API_TOKEN=abcd1234efgh", "DB_PASSWORD=hunter2hunter2", "export SECRET_KEY='abc123xyz789'"):
            self.assertIn(redactor.MASK, redactor.redact(secret), secret)


if __name__ == "__main__":
    unittest.main()
