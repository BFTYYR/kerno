"""SQLite store (WAL) with versioned migrations. Only what shipped phases need: tables arrive with the phase that uses them.

Concurrency: many hook processes open the same file at once. ``busy_timeout`` is set BEFORE the WAL switch, and migrations run inside
``BEGIN IMMEDIATE`` re-checking ``user_version``, so N simultaneous first runs apply each migration exactly once.
"""

from __future__ import annotations

import sqlite3
import time
from typing import Optional

from kerno import config

BUSY_TIMEOUT_MS = 5000

# (version, SQL). Never edit a shipped entry; append a new one.
MIGRATIONS = (
    (1, """
        CREATE TABLE IF NOT EXISTS telemetry_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL,
            component TEXT NOT NULL,
            action TEXT NOT NULL,
            bytes_in INTEGER NOT NULL DEFAULT 0,
            bytes_out INTEGER NOT NULL DEFAULT 0,
            injected_chars INTEGER NOT NULL DEFAULT 0,
            denial_penalty INTEGER NOT NULL DEFAULT 0,
            duration_ms REAL NOT NULL DEFAULT 0.0
        );
        CREATE INDEX IF NOT EXISTS idx_telemetry_created ON telemetry_events(created_at);
    """),
    (2, (
        # Phase 2: fold/unfold store. Raw output is kept (redacted) in line-numbered chunks and searched with FTS5 BM25.
        """CREATE TABLE IF NOT EXISTS command_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL,
            command_summary TEXT NOT NULL,
            exit_code INTEGER,
            raw_bytes INTEGER NOT NULL,
            summary_bytes INTEGER NOT NULL,
            duration_ms REAL NOT NULL DEFAULT 0,
            summarizer TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT 'run'
        )""",
        """CREATE TABLE IF NOT EXISTS output_chunks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id INTEGER NOT NULL REFERENCES command_runs(id) ON DELETE CASCADE,
            chunk_index INTEGER NOT NULL,
            line_start INTEGER NOT NULL,
            line_end INTEGER NOT NULL,
            content TEXT NOT NULL
        )""",
        "CREATE INDEX IF NOT EXISTS idx_chunks_run ON output_chunks(run_id, chunk_index)",
        """CREATE VIRTUAL TABLE IF NOT EXISTS output_chunks_fts USING fts5(
            content, content='output_chunks', content_rowid='id', tokenize="unicode61 remove_diacritics 0 tokenchars '_'")""",
        """CREATE TRIGGER IF NOT EXISTS output_chunks_ai AFTER INSERT ON output_chunks BEGIN
            INSERT INTO output_chunks_fts(rowid, content) VALUES (new.id, new.content);
        END""",
        """CREATE TRIGGER IF NOT EXISTS output_chunks_ad AFTER DELETE ON output_chunks BEGIN
            INSERT INTO output_chunks_fts(output_chunks_fts, rowid, content) VALUES ('delete', old.id, old.content);
        END""",
    )),
    (3, (
        # Phase 3: canonical project identity. Rows written before this migration carry the old 12-hex cwd hash in project_id and an empty label:
        # they match no canonical id, so they stay invisible to the default (isolated) query and only show with --all-projects.
        "ALTER TABLE command_runs ADD COLUMN project_label TEXT NOT NULL DEFAULT ''",
        "CREATE INDEX IF NOT EXISTS idx_runs_project ON command_runs(project_id, id)",
    )),
    (4, (
        # Phase 4: evidence-based instincts. scope is a project id or 'global'; rule_text is unique so the same rule seen in another project attaches
        # EVIDENCE (a row per fail->pass pair, per project) instead of duplicating; confidence_count = number of evidence rows.
        "ALTER TABLE command_runs ADD COLUMN command_norm TEXT NOT NULL DEFAULT ''",
        "CREATE INDEX IF NOT EXISTS idx_runs_norm ON command_runs(project_id, command_norm, id)",
        """CREATE TABLE IF NOT EXISTS instincts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            scope TEXT NOT NULL,
            rule_text TEXT NOT NULL UNIQUE CHECK (length(rule_text) <= 160),
            status TEXT NOT NULL DEFAULT 'candidate' CHECK (status IN ('candidate','approved','rejected','archived')),
            confidence_count INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        )""",
        """CREATE TABLE IF NOT EXISTS instinct_evidence (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            instinct_id INTEGER NOT NULL REFERENCES instincts(id) ON DELETE CASCADE,
            project_id TEXT NOT NULL,
            source TEXT NOT NULL CHECK (source IN ('kerno_run','manual')),
            fail_run_id INTEGER,
            pass_run_id INTEGER,
            summary TEXT NOT NULL,
            created_at REAL NOT NULL,
            UNIQUE (instinct_id, project_id, source, fail_run_id, pass_run_id, summary)
        )""",
        "CREATE INDEX IF NOT EXISTS idx_evidence_instinct ON instinct_evidence(instinct_id, project_id)",
    )),
    (5, (
        # v0.2.0: repository symbol index (AST for Python, regex for JS/TS; never executes code) and searchable session events. repo_id isolates both.
        """CREATE TABLE IF NOT EXISTS repo_files (
            repo_id TEXT NOT NULL, rel_path TEXT NOT NULL, mtime_ns INTEGER NOT NULL, file_size INTEGER NOT NULL, lang TEXT NOT NULL, skipped TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (repo_id, rel_path)
        )""",
        """CREATE TABLE IF NOT EXISTS repo_symbols (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            repo_id TEXT NOT NULL, rel_path TEXT NOT NULL, mtime_ns INTEGER NOT NULL, file_size INTEGER NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('class','def','async_def','method','js_func','js_class')),
            name TEXT NOT NULL, signature TEXT NOT NULL, line_start INTEGER NOT NULL, line_end INTEGER NOT NULL, doc_first_line TEXT NOT NULL DEFAULT ''
        )""",
        "CREATE INDEX IF NOT EXISTS idx_symbols_repo_path ON repo_symbols(repo_id, rel_path)",
        """CREATE VIRTUAL TABLE IF NOT EXISTS repo_symbols_fts USING fts5(
            name, signature, doc_first_line, rel_path, content='repo_symbols', content_rowid='id', tokenize="unicode61 remove_diacritics 0 tokenchars '_'")""",
        """CREATE TRIGGER IF NOT EXISTS repo_symbols_ai AFTER INSERT ON repo_symbols BEGIN
            INSERT INTO repo_symbols_fts(rowid, name, signature, doc_first_line, rel_path) VALUES (new.id, new.name, new.signature, new.doc_first_line, new.rel_path);
        END""",
        """CREATE TRIGGER IF NOT EXISTS repo_symbols_ad AFTER DELETE ON repo_symbols BEGIN
            INSERT INTO repo_symbols_fts(repo_symbols_fts, rowid, name, signature, doc_first_line, rel_path) VALUES ('delete', old.id, old.name, old.signature, old.doc_first_line, old.rel_path);
        END""",
        """CREATE TABLE IF NOT EXISTS session_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, repo_id TEXT NOT NULL, created_at REAL NOT NULL,
            kind TEXT NOT NULL, session_id TEXT NOT NULL DEFAULT '', summary TEXT NOT NULL, files TEXT NOT NULL DEFAULT ''
        )""",
        "CREATE INDEX IF NOT EXISTS idx_events_repo ON session_events(repo_id, id)",
        """CREATE VIRTUAL TABLE IF NOT EXISTS session_events_fts USING fts5(
            summary, files, content='session_events', content_rowid='id', tokenize="unicode61 remove_diacritics 0 tokenchars '_'")""",
        """CREATE TRIGGER IF NOT EXISTS session_events_ai AFTER INSERT ON session_events BEGIN
            INSERT INTO session_events_fts(rowid, summary, files) VALUES (new.id, new.summary, new.files);
        END""",
        """CREATE TRIGGER IF NOT EXISTS session_events_ad AFTER DELETE ON session_events BEGIN
            INSERT INTO session_events_fts(session_events_fts, rowid, summary, files) VALUES ('delete', old.id, old.summary, old.files);
        END""",
    )),
    (6, (
        # v0.2.0: instinct confidence maths (0.0..0.95, 30-day decay computed at read time), guard_block evidence, session aliases.
        # telemetry_events already carries injected_chars and denial_penalty since migration 1, so Net-ROI needs no new columns.
        "ALTER TABLE instincts ADD COLUMN confidence REAL NOT NULL DEFAULT 0.45",
        "ALTER TABLE instincts ADD COLUMN contradiction_count INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE instincts ADD COLUMN last_active_at REAL NOT NULL DEFAULT 0",
        "UPDATE instincts SET confidence = CASE status WHEN 'approved' THEN 0.85 ELSE 0.45 END, last_active_at = updated_at",
        """CREATE TABLE instinct_evidence_v2 (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            instinct_id INTEGER NOT NULL REFERENCES instincts(id) ON DELETE CASCADE,
            project_id TEXT NOT NULL,
            source TEXT NOT NULL CHECK (source IN ('kerno_run','manual','guard_block','import')),
            fail_run_id INTEGER, pass_run_id INTEGER, summary TEXT NOT NULL, created_at REAL NOT NULL,
            UNIQUE (instinct_id, project_id, source, fail_run_id, pass_run_id, summary)
        )""",
        "INSERT INTO instinct_evidence_v2(id, instinct_id, project_id, source, fail_run_id, pass_run_id, summary, created_at) "
        "SELECT id, instinct_id, project_id, source, fail_run_id, pass_run_id, summary, created_at FROM instinct_evidence",
        "DROP TABLE instinct_evidence",
        "ALTER TABLE instinct_evidence_v2 RENAME TO instinct_evidence",
        "CREATE INDEX IF NOT EXISTS idx_evidence_instinct ON instinct_evidence(instinct_id, project_id)",
        """CREATE TABLE IF NOT EXISTS guard_blocks (
            repo_id TEXT NOT NULL, block_key TEXT NOT NULL, count INTEGER NOT NULL DEFAULT 0, last_at REAL NOT NULL, reason TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (repo_id, block_key)
        )""",
        """CREATE TABLE IF NOT EXISTS session_notes (
            repo_id TEXT NOT NULL, alias TEXT NOT NULL, text TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL,
            PRIMARY KEY (repo_id, alias)
        )""",
    )),
    (7, (
        # v0.3.0: one short "what we are building" capsule per repository and slug; the active one survives compaction and new chats.
        """CREATE TABLE IF NOT EXISTS spec_capsules (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            repo_id TEXT NOT NULL, slug TEXT NOT NULL,
            gear TEXT NOT NULL CHECK (gear IN ('surgical','standard','deep')),
            status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','closed')),
            summary_md TEXT NOT NULL, files_json TEXT NOT NULL DEFAULT '[]',
            created_at REAL NOT NULL, updated_at REAL NOT NULL,
            UNIQUE (repo_id, slug)
        )""",
        "CREATE INDEX IF NOT EXISTS idx_specs_active ON spec_capsules(repo_id, status, updated_at)",
    )),
    (8, (
        # v0.4.0: cost fuse for the optional LLM specialists. Numbers only: no prompt, reply or key is ever stored.
        """CREATE TABLE IF NOT EXISTS llm_usage (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            repo_id TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, utc_day TEXT NOT NULL, utc_month TEXT NOT NULL,
            provider TEXT NOT NULL, model TEXT NOT NULL, specialist TEXT NOT NULL,
            prompt_cache_hit_tokens INTEGER NOT NULL DEFAULT 0, prompt_cache_miss_tokens INTEGER NOT NULL DEFAULT 0,
            completion_tokens INTEGER NOT NULL DEFAULT 0, estimated_usd REAL NOT NULL DEFAULT 0, duration_ms REAL NOT NULL DEFAULT 0,
            status TEXT NOT NULL
        )""",
        "CREATE INDEX IF NOT EXISTS idx_llm_day ON llm_usage(utc_day)",
        "CREATE INDEX IF NOT EXISTS idx_llm_month ON llm_usage(utc_month)",
    )),
    (9, (
        # v1.0.1: a spec belongs to a branch, so parallel work trees cannot see each other's. UNIQUE must include the branch, hence the rebuild.
        # Rows written before this carry branch '' ("no branch recorded").
        """CREATE TABLE spec_capsules_v2 (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            repo_id TEXT NOT NULL, branch TEXT NOT NULL DEFAULT '', slug TEXT NOT NULL,
            gear TEXT NOT NULL CHECK (gear IN ('surgical','standard','deep')),
            status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','closed')),
            summary_md TEXT NOT NULL, files_json TEXT NOT NULL DEFAULT '[]',
            created_at REAL NOT NULL, updated_at REAL NOT NULL,
            UNIQUE (repo_id, branch, slug)
        )""",
        "INSERT INTO spec_capsules_v2(id, repo_id, slug, gear, status, summary_md, files_json, created_at, updated_at) "
        "SELECT id, repo_id, slug, gear, status, summary_md, files_json, created_at, updated_at FROM spec_capsules",
        "DROP TABLE spec_capsules",
        "ALTER TABLE spec_capsules_v2 RENAME TO spec_capsules",
        "CREATE INDEX IF NOT EXISTS idx_specs_active ON spec_capsules(repo_id, branch, status, updated_at)",
    )),
    (10, (
        # v1.1.0: evidence freshness, cached imports, closed-loop instincts, last known state of each gate.
        """CREATE TABLE IF NOT EXISTS verification_state (
            repo_id TEXT NOT NULL, branch TEXT NOT NULL DEFAULT '', last_code_edit_at REAL, last_edited_files_json TEXT NOT NULL DEFAULT '[]',
            last_green_verify_at REAL, last_green_command TEXT NOT NULL DEFAULT '', PRIMARY KEY (repo_id, branch)
        )""",
        """CREATE TABLE IF NOT EXISTS file_imports (
            repo_id TEXT NOT NULL, rel_path TEXT NOT NULL, mtime_ns INTEGER NOT NULL, file_size INTEGER NOT NULL, imports_json TEXT NOT NULL,
            PRIMARY KEY (repo_id, rel_path)
        )""",
        """CREATE TABLE IF NOT EXISTS gate_state (
            repo_id TEXT NOT NULL, gate_key TEXT NOT NULL, failing INTEGER NOT NULL, detail TEXT NOT NULL DEFAULT '', updated_at REAL NOT NULL,
            PRIMARY KEY (repo_id, gate_key)
        )""",
        "ALTER TABLE instincts ADD COLUMN pattern_key TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE instincts ADD COLUMN inject_count INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE instincts ADD COLUMN recurrence_count INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE instincts ADD COLUMN last_recurrence_at REAL NOT NULL DEFAULT 0",
    )),
    (11, (
        # v1.2.0: external-model permission (default deny), persisted import edges with a reverse index, impact-linked evidence.
        "CREATE TABLE IF NOT EXISTS repo_llm_policy (repo_id TEXT PRIMARY KEY, allowed INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL, note TEXT NOT NULL DEFAULT '')",
        "CREATE TABLE IF NOT EXISTS import_edges (repo_id TEXT NOT NULL, source TEXT NOT NULL, target TEXT NOT NULL)",
        "CREATE INDEX IF NOT EXISTS idx_file_imports_target ON import_edges(repo_id, target)",
        "CREATE INDEX IF NOT EXISTS idx_import_edges_source ON import_edges(repo_id, source)",
        "ALTER TABLE verification_state ADD COLUMN required_tests_json TEXT NOT NULL DEFAULT '[]'",
        "ALTER TABLE verification_state ADD COLUMN passed_tests_json TEXT NOT NULL DEFAULT '[]'",
        "ALTER TABLE verification_state ADD COLUMN edited_files_json TEXT NOT NULL DEFAULT '[]'",
    )),
    (12, (
        # v1.4.0: when the WHOLE suite last passed (the only proof for a file no test is mapped to).
        "ALTER TABLE verification_state ADD COLUMN last_full_green_at REAL",
    )),
    (13, (
        # a string reference is weaker than an import: it counts for one hop only, so the kind must be known
        "ALTER TABLE import_edges ADD COLUMN kind TEXT NOT NULL DEFAULT 'import'",
    )),
    (14, (
        # v1.5.0: blob ids of the code the last passing run saw; which code each agent session edited and what the Stop gate already said.
        "ALTER TABLE verification_state ADD COLUMN verified_blobs_json TEXT",
        """CREATE TABLE IF NOT EXISTS session_edits (
            session_id TEXT NOT NULL, repo_id TEXT NOT NULL, branch TEXT NOT NULL DEFAULT '', root TEXT NOT NULL, rel_path TEXT NOT NULL,
            edited_at REAL NOT NULL, PRIMARY KEY (session_id, repo_id, branch, rel_path)
        )""",
        "CREATE TABLE IF NOT EXISTS stop_seen (session_id TEXT NOT NULL, digest TEXT NOT NULL, created_at REAL NOT NULL, PRIMARY KEY (session_id, digest))",
    )),
)
LATEST = MIGRATIONS[-1][0]


def connect(path=None) -> sqlite3.Connection:
    target = path if path is not None else config.db_path()
    if path is None:
        config.home().mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + BUSY_TIMEOUT_MS / 1000
    pause = 0.01
    while True:
        conn = sqlite3.connect(str(target), timeout=BUSY_TIMEOUT_MS / 1000, isolation_level=None)
        try:
            conn.execute("PRAGMA busy_timeout=%d" % BUSY_TIMEOUT_MS)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=ON")
            migrate(conn)
            return conn
        except sqlite3.OperationalError as exc:
            # the busy handler is not consulted for every lock (switching a fresh database to WAL while others open it): retry here
            conn.close()
            if not ("locked" in str(exc) or "busy" in str(exc)) or time.monotonic() >= deadline:
                raise
            time.sleep(pause)
            pause = min(pause * 2, 0.25)


def migrate(conn: sqlite3.Connection) -> int:
    if conn.execute("PRAGMA user_version").fetchone()[0] >= LATEST:
        return LATEST
    conn.execute("BEGIN IMMEDIATE")
    try:
        current = conn.execute("PRAGMA user_version").fetchone()[0]
        for version, sql in MIGRATIONS:
            if version > current:
                # a str is split on ';' (plain DDL); a tuple holds whole statements (needed for triggers, which contain ';')
                statements = (s.strip() for s in sql.split(";")) if isinstance(sql, str) else sql
                for statement in statements:
                    if statement:
                        conn.execute(statement)
                conn.execute("PRAGMA user_version=%d" % version)
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return LATEST


KEEP_ROWS = 20_000
KEEP_DAYS = 90


def checkpoint_and_prune(conn: sqlite3.Connection, now: Optional[float] = None) -> dict:
    """Trim the two growing logs (telemetry, session events) to the newest ``KEEP_ROWS`` rows of the last ``KEEP_DAYS`` days, then truncate the WAL.
    Specs, instincts, session notes and the cost ledger are never touched."""
    cutoff = (time.time() if now is None else now) - KEEP_DAYS * 86400
    removed = {}
    for table, column in (("session_edits", "edited_at"), ("stop_seen", "created_at")):
        conn.execute("DELETE FROM %s WHERE %s < ?" % (table, column), (cutoff,))
    for table in ("telemetry_events", "session_events"):        # fixed names, not user input
        removed[table] = conn.execute("DELETE FROM %s WHERE created_at < ? OR id <= COALESCE((SELECT id FROM %s ORDER BY id DESC LIMIT 1 OFFSET ?), 0)" % (table, table),
                                      (cutoff, KEEP_ROWS)).rowcount
    removed["wal_busy"] = bool(conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0])
    return removed


def record_telemetry(component: str, action: str, *, project_id: str = "", bytes_in: int = 0, bytes_out: int = 0,
                     injected_chars: int = 0, denial_penalty: int = 0, duration_ms: float = 0.0,
                     path: Optional[str] = None) -> bool:
    """Best effort: telemetry must never break a hook. Numbers only: no commands, paths or content are stored."""
    try:
        conn = connect(path)
        try:
            conn.execute(
                "INSERT INTO telemetry_events(project_id, created_at, component, action, bytes_in, bytes_out, injected_chars, denial_penalty, duration_ms)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (project_id, time.time(), component, action, int(bytes_in), int(bytes_out), int(injected_chars), int(denial_penalty), float(duration_ms)))
        finally:
            conn.close()
        return True
    except Exception:
        return False
