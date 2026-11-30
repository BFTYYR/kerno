# Changelog

## v1.5.0

- **Stop gate:** ending a turn with unproven code edits gets one reminder (`strict`: one block); never while `stop_hook_active`, never for documents
  or questions.
- **Commit gate sees staged content:** each passing run records git blob ids (raw and LF-normalised); staged code it never saw is flagged even when
  timestamps hide it. No process is started; `HEAD` is read from the object store.
- **Subagents** get the active spec (<= 600 characters) through `SubagentStart`. After a compaction `SessionStart` also returns the proof state.
  `PostCompact` is registered only to count: Claude Code lets it add nothing.
- One focus note per session just past 200,000 tokens on a 1M window.
- `kerno report --field`: local hook latency, gate catches and bypasses, folding savings, command use.
- Database migration 14 (additive). Hooks go from six events to nine: run `kerno install --scope user` again.
- Public tree: the Turkish internal notes were removed; the README has the clone command.

## v1.4.3

- Tests only: the big-file fixtures of the read-guard tests were below the 120 KB limit with LF line endings (Linux, macOS), so four tests
  failed there in 1.4.2. They now write 30,000 lines. No product code changed.

## v1.4.2

- **A deliberate read is never cut:** `cat`, `sed`, `head`, `tail`, `grep`, `rg`, `awk`, `nl`, `git show/diff/blame/grep` output below 30,000 characters
  reaches the model whole (secrets still masked; `KERNO_CODE_READ_FOLD_BYTES`). Before, anything over 2,500 characters was folded. Logs and test runs still fold.
- User-facing lines are English. Every rule card is linked from a command, and the wiring check enforces it.
- README: honest identity, install steps without a placeholder, plugin files marked experimental.
- `ab_harness.py --dump-trace`: turn-by-turn trace of one task.

## v1.4.1

- **Context meter:** the window now follows the model (`claude-*` ids Claude Code runs at 1M, `[1m]`, `CLAUDE_CODE_DISABLE_1M_CONTEXT`,
  `KERNO_CONTEXT_WINDOW`). Before, a 1M session fell back to "200K" after a compaction and was told it was 75% full. The line shows the real percentage and
  both numbers. Nudges at 70% (held for a phase boundary) and 75%.
- **Read guard:** a blind `Read` is redirected above 120 KB instead of 40 KB (`KERNO_READ_GUARD_BYTES`).
- **Live A/B** repeated (`--runs 3`, four tasks, guard firings counted). No net saving: +4% median cost, +37% time. The task formerly labelled "55 KB" is 41 KB.
- Test fix: the parallel-runner test assumed four CPUs and failed on macOS CI; the session-end maintenance test no longer depends on how fast the runner is.

## v1.4.0

- **Impact graph, three layers:** (A) string references to real repository files, including `os.path.join` and `/` assembled paths, link scripts, templates and configs to tests with no configuration; (B) `.kerno/impact.json` glob rules (broken file: warning, ignored); (C) **`UNMAPPED_CHANGE`**: a changed code or config file that no test reaches is not silently green until the whole suite passes (warn; block in `strict`). Migration 12.
- **Parallel affected tests** in `verify --changed --affected-tests`: up to 4 workers, each with its own `TMP` and `KERNO_HOME`; `KERNO_VERIFY_WORKERS=1` for one; the slowest files are reported.
- Prompt router stays silent on long or pasted prompts. Shorter fold header; passing lines of verbose test runs are counted; CLI writes LF on Windows. Migration 13.
- **Live A/B** (`ab_harness.py --live-haiku`): three tasks with and without Kerno; results in `docs/EVIDENCE.md`.

## v1.3.0

- After release: the packaging smoke test compares paths case-insensitively on Windows (CI, Python 3.10).
- **Wiring audit** (new `verify` phase): in a Kerno checkout no orphan module, unregistered or missing command/rule file, or CLI branch calling a missing function; `verify --wiring` requires changed modules of any Python repository to be imported somewhere.
- **Hollow-code hunter** (new `verify` phase): swallowed errors, tests that check nothing, `NotImplementedError` stubs, silenced tests without a reason. Outside a Kerno checkout older untouched files only warn.
- **`kerno install-git-hook`:** a git `pre-commit` running `verify --changed --affected-tests --wiring`, chaining an existing hook; it also covers commits made outside the agent.
- **One entry path:** source installs register `src/kerno/hooks/entry.py` too (`bin/kerno_hook.py` stays as a wrapper). Reinstall to update.
- **`install --migrate`** also cleans `settings.local.json`, names every line in `--dry-run`, and does not register Kerno in a project when the user settings already do.
- **Fix (data loss in folding):** a compound command containing `ruff`, `pytest`, `git log`... was summarized with that one tool's rules, dropping the other commands' output. Compound commands now use the generic fold.
- Shorter command descriptions (lower fixed cost per chat). Command contract tests. `docs/ARCHITECTURE.md`.

## v1.2.0

- **External models: default deny per repository** (`kerno llm allow|deny|status`, migration 11). Refused before anything is built or sent (exit 4, `repo_denied`); local Ollama exempt; `eye` also checks the screenshot's repository; an agent running `llm allow` is stopped to ask the user.
- **Persisted import graph:** unchanged files are never reopened; warm `impact` on 1,921 files 544 -> 138 ms; `kerno map --warm`.
- **Thin commit gate** (`kerno/gate.py`): one SQLite query plus the git index, no subprocess; on that repository it adds ~145 ms instead of ~300.
- **Impact-linked evidence:** `UNVERIFIED_IMPACT` until the test files that reach the edits have passed; filtered runs do not count.
- **PowerShell** is matched by the shield and the gate. **`UserPromptSubmit` router** (quiet). Reinstall (`kerno install`) to update the registered hooks.
- **`doctor --selftest`**, **`benchmarks/ab_harness.py`**, **`docs/EVIDENCE.md`**.
- CI fixes from the 1.1.0 run: long temporary paths on Windows; the packaging test skips where no wheel can be built offline.

## v1.1.0

- **Installable package:** the hook entry point ships inside the package (`kerno/hooks/entry.py`); a source checkout keeps `bin/kerno_hook.py`. `benchmarks/packaging_smoke.py` installs into a venv and checks from outside the tree (also in CI). `install --dry-run` spells out the plan; `uninstall --clean` removes every Kerno hook and command.
- **Evidence gate** (migration 10): code changed (agent edits, or modification times of changed files) after the last passing run -> `git commit` / `gh pr create` gets a `STALE_EVIDENCE` line (`standard`) or is blocked (`strict`). `KERNO_ALLOW_UNVERIFIED=1` or `KERNO_DISABLED=evidence_gate` turn it off. A red run withdraws the proof; a run that checked nothing proves nothing.
- **`kerno impact`:** dependents (Python, JS/TS, Go, Rust), referencing lines and affected tests; `verify --changed` names the tests to run first; `/kerno-impact` (20 commands).
- **`critique`** receives the callers and tests of the changed files; every specialist has `--dry-run` (nothing sent, size and cost estimate).
- **Closed loop:** `verify` gates that go FAIL -> PASS become candidates; injections and recurrences are counted; a recurrence costs 0.20 at most once a day.
- **`kerno demo`:** four measurements on a temporary project.

## v1.0.1

- Fixes found by the first CI run (Linux, macOS, Windows): opening a fresh database retries on a lock; a Windows interpreter path is written with forward slashes on every system; a test no longer depends on the bytecode timestamp resolution.
- **Specs are per branch** (migration 9): a session only sees its own branch's specs (plus rows with no recorded branch); `spec list --all-branches`.
- **Compaction nudge** state is per session (fallback: work tree + branch); the `kerno run` fail -> pass boundary no longer reaches other repositories.
- **`session save <alias> [--note]`** now snapshots branch, `git status`, the active spec and the note (<= 2,500 characters, redacted).
- **`kerno worktree-info`**; `/kerno-finish` never removes the desktop app's worktree.
- **Provider capability matrix:** `thinking` is sent only where defined; Ollama needs no key, costs 0 and is not stopped by the paid-spend caps.
- **Search** never raises on FTS5 syntax characters. **Symbols:** Go and Rust; junctions/symlinks, `target/` and minified bundles skipped.
- **Maintenance:** old telemetry and session events are trimmed and the WAL truncated at SessionEnd and by `doctor --fix`.
- **`budget`** covers commands (Kerno and others), agents and MCP server names. **`doctor`** reports duplicate, dead or drifted Kerno hooks (verdict `HOOK_DRIFT`) and `last_hook_seen_at`.


- **`scout` hardening:** layered JSON extraction (leading `<think>` blocks, code fences, surrounding prose; broken JSON is never repaired), schema check, and at most ONE retry, with the cost fuse checked again. Bad replies, HTTP status and `finish_reason` are kept (redacted) in `~/.kerno/last_bad_reply.txt`.
- **`eye` hardening:** real image sizes read with `struct` (PNG IHDR, JPEG SOF0-SOF3); the model is asked for a region and an optional percent box, never pixels; boxes are validated and clipped and pixel positions are removed from free text; explicit `low_contrast_text` check; WCAG ratios are stated to be out of scope.
- **`distill`** verified live on synthetic evidence: drafts stay candidates.
- `kerno --help` exits 0; installed (wheel) copies name `python -m kerno` instead of a missing script path.
- **`audit` follows BuildKit ignore rules:** `<Dockerfile>.dockerignore` wins; otherwise the context-root `.dockerignore`. The build context is read off the `COPY` lines, and a re-included folder that does not exclude `.env` (or SQLite files that exist) is a gap. `.dockerignore` patterns are matched segment-wise.
- **Shield:** `git push --tags | --all | --mirror | --follow-tags` and explicit tag pushes now ask first (`standard`, `strict`).
- End-to-end workflow test through the real CLI and hooks.
- Open-source packaging: `SECURITY.md`, updated `CONTRIBUTING.md`, rewritten `README.md`, benchmarks re-measured. Internal notes about private projects removed from the documents.

## v0.4.0

- **Optional LLM specialists**, stdlib `urllib` only, off without a key: `kerno scout` (small `file:line` dossier, invented locations marked), `kerno critique` (two stages: spec compliance, then code/security/races), `kerno eye` (up to 4 screenshots), `kerno distill` (rule drafts, candidates only). One POST, one JSON answer, no retry, no file edits.
- **What may leave the machine:** secret-looking files are never read; every text part passes the redactor; input is capped. Images cannot be redacted.
- **Cost fuse** (migration 8, `llm_usage`): daily and monthly USD caps checked before the request; over the cap nothing is sent. `kerno doctor` has an LLM BUDGET section.
- **`.env` reader** (process env > `KERNO_ENV_FILE` > `~/.kerno/.env`; a project's `.env` is never read) and `.env.example`.
- Four slash commands (19 in total). Providers: deepseek, openai, openrouter, ollama.
- Live DeepSeek smoke test: `critique` and `eye` passed; `scout` got a reply that was not valid JSON. The parser now tolerates wrapping text and raw newlines, and an unusable reply is kept (redacted) in `~/.kerno/last_bad_reply.txt`; A second live run passed all three.

## v0.3.0

- **Spec capsules** (migration 7): `kerno spec save|list|show|close`. The newest active spec reaches `startup`, `fork` and `compact` sessions as one block of at most 450 characters inside the 3,500 ceiling; `clear` still injects nothing.
- **`kerno verify --changed [--base REF]`**: lint, security and diff on changed and untracked files only (with `--base`, also those committed since REF). Types and tests are an explicit SKIP in this mode. A bad ref or a non-repository exits 2, never PASS.
- **`kerno audit`**: read-only 0-100 security score (broad permissions, hook paths and injection, legacy hooks, tracked secrets and password hashes, `.dockerignore` gaps, plaintext MCP keys). Values are never printed.
- **`kerno budget`**: bytes and estimated tokens every new chat pays; advice above 10% of the window.
- **`kerno doctor --fix [--dry-run]`**: repairs broken Kerno hook paths, archives never-confirmed candidates idle for 90+ days, prunes runs beyond 50, checkpoints the database. Plain `doctor` stays read-only.
- **Workflow commands:** nine new slash commands (`/kerno-brainstorm`, `-plan`, `-tdd`, `-debug`, `-review`, `-ui-audit`, `-finish`, `-audit`, `-budget`; 15 in total, each at most 55 lines and 2,200 bytes) and four on-demand rule cards (`kerno rules list|show`), never injected at start.
- **Strict profile:** after a second broad `Grep` for a name, one hint to use `kerno sym` (`KERNO_DISABLED=grep_nudge`).
- Private paths and names removed from tracked documents; a test keeps it that way.

## v0.2.2

- **Config-protection guard.** `Edit`/`Write` on a linter or quality-gate config (`ruff.toml`, `.ruff.toml`, `.pre-commit-config.yaml`, `.eslintrc*`, `eslint.config.*`, `tsconfig.json`, `.flake8`, `mypy.ini`, and `pyproject.toml` when it carries ruff/mypy/pytest settings) now returns an `ask` with a one-line reason, so an agent does not quietly loosen the gate instead of fixing the code. It is an `ask`, never a charged denial. Off in the `minimal` profile; `strict` asks for every `pyproject.toml`.
- **`KERNO_DISABLED`.** Comma-separated component switches: `read_guard`, `config_guard`, `secret_guard`, `destructive_guard`, `post_fold`, `compact_nudge`, `instinct_observer`. Unknown names never crash anything; `kerno doctor` shows them as `WARN` and lists what is switched off.
- **Version consistency test.** `pyproject.toml`, `__init__.py`, `.claude-plugin/plugin.json` (was stuck at 0.0.1), the newest `CHANGELOG.md` heading and the README must name the same version.

## v0.2.1

- **Net-ROI calibration.** A raw `Read` of a file over 40 KB is blocked so the model uses `query --file` instead: that is helpful guidance, not an unwanted refusal. It is now recorded as a `redirect` (no 8,000-token penalty) and `kerno doctor` shows `redirects: N` and the size kept out of the context (`avoided_bytes`, informational, not added to the net). Hard shield denials (destructive commands, secret files) are still charged and still produce `NET_NEGATIVE`. A redirect no longer becomes a `guard_block` candidate rule either.
## v0.2.0

- **Symbol engine, no dependencies, no code execution.** `kerno map` (compact file and symbol map, at most 3,500 characters) and `kerno sym <name or words>` (path, line range, signature, one-line docstring, call sites; BM25 over SQLite FTS5). Python through `ast.parse`, JS/TS through light regexes, files over 256 KB never parsed, incremental by `mtime_ns`, keyed by `repo_id`.
- **`kerno query --file <path> "<term>"`** streams one big file and prints matching lines with context (redacted, at most 4,000 characters). The refusal of a raw `Read` over 40 KB now names this command and `kerno sym`.
- **`kerno query --scope events "<term>"`** recalls what PreCompact, SessionEnd and `kerno session save` recorded, per repository.
- **`kerno session save|load|list|delete <alias>`**: short redacted notes per repository (at most 1,500 characters).
- **Real Net-ROI:** `net = saved tokens - refusal penalty (8,000 per shield deny, `KERNO_DENIAL_PENALTY`) - injected tokens`; `NET_NEGATIVE` and `DEAD_WEIGHT` flags (a component with nothing to show for 7 days).
- **Phase-aware compaction nudge:** 200K window suggests at 55% and is critical at 75%; 1M window suggests at 35% and is critical at 55%. The suggestion waits for a phase boundary (first edit after a read streak, or a `kerno run` that went fail -> pass); the critical one never waits; once per threshold per session.
- **Instinct maths:** confidence 0.45 (automatic) / 0.85 (explicit approval), +0.15 confirm, -0.25 contradict, cap 0.95, -0.05 per full 30 idle days; only approved rules at 0.60 or more reach a session; global promotion needs 0.80 and two repositories. New `guard_block` candidates (the same shield block twice), `kerno instinct import`, `confirm`, `contradict`.
- **`kerno install --migrate`** removes legacy hooks (ctx-slim, trim_output, rtk, session_memory.py) from the target file, with backup and `--dry-run`. Six slash commands (`/kerno-map`, `/kerno-sym` added).
- **`kerno verify`:** WARN for `subprocess` calls without `timeout=`, for guessable numeric routes (`/c/<int:...>`, `/item/<int:...>`), for `patch_*.py` scripts, new binaries over 2 MB and files whose line endings became mixed; `--skip <phase>` to inspect a repository without running its tests.
- Fixes found by using Kerno on itself: the redactor no longer masks code that only mentions secret words (`BUDGET_TOKENS = 1500`, `re.compile(`, `= None`), and the fold never makes an output longer unless it hides a secret.
- Migrations 5 and 6 (symbols, events, confidence, guard blocks, notes).

## v0.1.0

First public version. Pure Python standard library, no runtime dependencies.

- **Shield** (PreToolUse): blocks destructive shell commands and secret-file reads, asks before risky ones, refuses blind reads of huge files.
- **Fold** (PostToolUse) and **`kerno run`**: compress long command output after it ran (no extra turn), keep the exit code and the critical lines, mask secrets; the hidden lines stay searchable with `kerno query` (SQLite FTS5, BM25).
- **Memory** (SessionStart / PreCompact / SessionEnd): short capsules per work tree, a snapshot restored after compaction, a calm context-pressure nudge at 65% and 80%.
- **Instincts**: rules that must earn their place (a command that failed and then passed under `kerno run`), human approval, promotion to global needs two repositories. Approved rules are shared by every worktree of one repository (`repo_id`).
- **`kerno verify`**: 5 deterministic phases (lint, types, tests, security scan, diff) with an explicit SKIP when a tool is missing.
- **`kerno doctor`**: hook errors in the last 24 h, measured Net-ROI, dead weight, conflicting legacy hooks (ctx-slim, trim_output, rtk).
- **`kerno install | repair | uninstall`**: timestamped backup, atomic writes, idempotent, never touches hooks that are not Kerno's, full interpreter path (works when the desktop app has no PATH), four `/kerno-*` slash commands.
- `benchmarks/run_bench.py` writes `docs/BENCHMARKS.md` from real measurements.
