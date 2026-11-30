# Kerno

**A deterministic evidence, safety and Windows-first reliability layer for Claude Code.** Hooks that ask for proof before a commit, stop dangerous
commands, keep session memory and fold noisy logs. Python standard library only: no Node, no packages, no symlinks.

It is **not** a proven token saver: in repeated live runs it cost 4% more and took 37% longer (see below).

**Version 1.5.0.** MIT. Read [Limitations](#limitations) before you rely on it.

## 30-second install

Needs Python 3.10+ and git. No pip packages, no Node.

```
git clone https://github.com/BFTYYR/kerno.git
cd kerno
python bin/kerno_cli.py install --scope user --dry-run     # shows what would change, writes nothing
python bin/kerno_cli.py install --scope user               # backs up ~/.claude/settings.json, adds hooks and 20 slash commands
python bin/kerno_cli.py doctor
```

- **Windows 10/11, terminal or Claude Desktop (Code tab):** the same commands in PowerShell. The desktop app does not inherit your shell `PATH`, so Kerno writes
  the full interpreter path into the hooks and commands. Open a new chat afterwards and type `/kerno-doctor`.
- **macOS / Linux:** use `python3` if `python` is not Python 3.10+.
- **One project only:** `install --scope project --target <dir>`. **Remove:** `uninstall --scope user` (only Kerno's own entries).
- Keep the cloned folder: the hooks run from it.

**Or install it as a package** (the hooks then run from the installed copy): `pip install .` (or `pipx install .`), then `kerno install --scope user`.

**See it work first:** `kerno demo` (or `python bin/kerno_cli.py demo`) needs no key and no network, uses a temporary project and deletes it. One run on Windows 10:

```
1 output fold          60567 B -> 147 B (99.8% smaller); hidden line found again: yes
2 map / sym / impact   42 / 12 / 15 ms; changing price.py reaches 3 file(s), test: tests/test_cart.py
3 evidence gate        STALE_EVIDENCE (...); after a green run: fresh
4 budget / doctor      passive boot ~162 tokens; doctor: GREEN
```

The log in step 1 is synthetic and extremely repetitive; expect far smaller ratios on real output (see the benchmarks below).

## Steel dome (1.3)

- `kerno verify` also fails on **orphan code** (wiring) and on **hollow code**: swallowed errors, tests that check nothing, `NotImplementedError` stubs, silenced tests.
- `kerno install-git-hook` makes a git `pre-commit` run lint, scan, wiring, hollow and the tests that reach the change, also for commits made outside the agent.
- Architecture: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

## Safety and proof (1.2)

- **External models are denied per repository until you allow them:** `kerno llm allow`. A local Ollama needs no permission. An agent that tries to run `llm allow` is stopped to ask you.
- **Impact-linked evidence:** after an edit Kerno records which test files reach it; a commit warns (`standard`) or is blocked (`strict`) until those tests pass. A filtered run (`-k`, `::`, `-x`) does not count.
- **Quiet router:** nothing for small requests; at most one short hint for a clearly heavy one (`KERNO_ROUTER=off`).
- **Unmapped changes are not silently green:** a changed code or config file that no test reaches warns (blocks in `strict`) until the whole suite passes.
- **`kerno doctor --selftest`** exercises five mechanisms on temporary data.

### What it saves, honestly

| Scenario | Without Kerno (naive) | Without Kerno (careful) | With Kerno | refusals | answer found |
|---|---:|---:|---:|---:|:---:|
| debug a noisy ~80 KB failing test log | 18809 | 613 | 1006 | 0 | yes |
| find a symbol and what a change would break | 3183 | 146 | 138 | 0 | yes |
| find one value in a ~50 KB file | 13208 | 19 | 133 | 1 | yes |
| **total** | **35200** | **778** | **1277** | | |

Kerno's fixed cost per new chat: about 263 tokens (command descriptions).
Net saving over the three tasks after that cost: **+33660 tokens against the naive way, -762 against the careful way** (estimates, bytes/4).

In repeated live runs on four small tasks (Claude Haiku) Kerno saved money on one (noisy log) and cost more on one (multi-file edit); in total it was
+4% cost and +37% time. Use it for the guards and the evidence gate, not on a promise of savings.

Details and latency: [`docs/EVIDENCE.md`](docs/EVIDENCE.md).

## Impact and the evidence gate

- `kerno impact src/billing.py` lists the files that import it (two levels), the lines that mention it and the tests that reach it. It follows imports, counts a file named in a string for one hop, and reads optional rules from `.kerno/impact.json`: still a lower bound.
- **Evidence gate:** if code changed after the last passing run, `git commit` / `gh pr create` from the agent gets a warning; with `--profile strict` it is blocked until `kerno verify --changed` passes. It checks that something passed after the change, not that the right thing was tested.

`pip install .` also provides a `kerno` command. Profiles: `--profile minimal` (shield only), `standard` (default), `strict`.

## What it does

| Piece | What you get |
|---|---|
| **Shield** (`PreToolUse`) | Blocks root/home wipes, force-push to main, volume destruction and reading secret files; asks before `git reset --hard` / `DROP TABLE`, before `git push --tags/--all/--mirror` or pushing a tag, and before editing linter or gate configs; refuses a blind `Read` of files over 120 KB (`KERNO_READ_GUARD_BYTES`). Never rewrites a command. |
| **Fold / unfold** (`PostToolUse`, `kerno query`) | Long `Bash` output is replaced after it ran: secrets masked, exit code and critical lines kept; the header names the command that brings hidden lines back (SQLite FTS5). |
| **`kerno run -- <cmd>`** | Folds inside the command and keeps the real exit code, including for failing commands. |
| **Memory** | Short per-worktree capsules, a snapshot restored after compaction, searchable session events, `kerno session save/load` snapshots, a context nudge at 70% / 75% of the model's real window (200K or 1M), one focus note just past 200K on a 1M window. `/clear` gets nothing. |
| **Symbols** (`kerno map`, `kerno sym`) | A repository map (<= 3,500 characters) and "where is this defined" for Python, JS/TS, Go and Rust. Skips junctions, build folders and minified bundles. Never executes code. |
| **Instincts** | A rule becomes a candidate only on evidence (fail, then pass). Nothing reaches the model until you approve it. |
| **Spec capsules** (`kerno spec`) | The agreed goal of THIS branch survives compaction and new chats as one block (<= 450 characters); parallel worktrees do not see each other's. |
| **`kerno worktree-info`** | Which work tree, which branch, how dirty, and whether it is safe to remove. |
| **`kerno impact`** | Static blast radius and affected tests for a file or symbol (Python, JS/TS, Go, Rust). |
| **Evidence gate** | No silent commit of code that changed after the last passing run (warn; block in `strict`), including staged content the run never saw (git blob ids, no process started). |
| **Stop gate** (`Stop`) | When the agent ends a turn after editing code that has no fresh proof: one reminder per state (`strict`: one block). Documents and questions never trigger it. |
| **Subagents** (`SubagentStart`) | With an active spec, a subagent starts with its summary, the proof rule and the last edited files (<= 600 characters). |
| **`kerno report --field`** | Real use on this machine, from local files: hook latency, what the gates caught and how often they were bypassed, what folding saved, commands never used. |
| **Gates** (`kerno verify`, `--changed`) | Lint, types, tests, source scan, diff, wiring, hollow code. A missing tool is an explicit SKIP, never a silent PASS. |
| **`kerno audit` / `kerno budget`** | Read-only security score of the agent configuration (never prints secret values); what every new chat costs before the first message. |
| **`kerno doctor [--fix]`** | Hook errors, estimated Net-ROI, dead weight, conflicting hooks, LLM spend; `--fix` does four narrow repairs. |
| **20 slash commands** | `/kerno-brainstorm`, `-plan`, `-tdd`, `-debug`, `-review`, `-ui-audit`, `-finish`, `-audit`, `-budget`, `-doctor`, `-verify`, `-instincts`, `-query`, `-map`, `-sym`, `-impact`, and optional `-scout`, `-critique`, `-eye`, `-distill`. Each is at most 55 lines and 2,200 bytes. |

## How it compares

From each project's own README, read on 2026-11-30. Nothing here was benchmarked head to head, and these projects change quickly: check them.

| | Kerno | [Superpowers](https://github.com/obra/superpowers) | [ECC](https://github.com/affaan-m/ECC) | [Context Mode](https://github.com/mksglu/context-mode) |
|---|---|---|---|---|
| Focus | Small local hook engine plus a short workflow | Development methodology as composable skills | Large harness toolkit | Keeping tool output out of context |
| Runtime | Python 3.10+ standard library | none stated in the README | Node.js 18+ (some features need Bash or Python) | Node 24.15+ (Git Bash on Windows) |
| Agents supported | Claude Code (others untested) | 16 listed | several, support level varies | 11 listed |
| Workflow breadth | 20 commands | more mature skill set, subagent workflows | far larger (the README lists 328 skills, 72 agents) | not its focus |
| Output handling | folds after the command ran; SQLite FTS5 | none stated | context budget tools | sandboxed execution + FTS5 index, MCP tools |
| Security scan | `kerno audit` (pattern based) | none stated | AgentShield | not stated as a feature |
| Learned rules | evidence only, human approval | not stated | instincts and skills | not stated |
| License | MIT | MIT | MIT | Elastic License 2.0 |

If you want the richest workflow library, use Superpowers or ECC. If you want the most aggressive context sandboxing across many agents, look at Context Mode.
Kerno is for people who want something small enough to read in an evening, with no Node and no packages.

## Measured results

`python benchmarks/run_bench.py`, 10 runs per row, one fresh process per call, on Windows 10, Python 3.12.7, 8 CPUs (2026-11-30). Full file:
[`docs/BENCHMARKS.md`](docs/BENCHMARKS.md). Timings vary with machine load; an earlier run on the same machine was 20-40% faster for the heavier hooks.

| Hook | median ms | p95 ms |
|---|---:|---:|
| bare `python -I -S -c pass` (the floor) | 44.1 | 51.0 |
| PreToolUse, allowed command | 65.0 | 95.1 |
| PreToolUse, blocked command | 233.3 | 304.7 |
| PostToolUse, small output (no-op) | 62.2 | 76.2 |
| PostToolUse, fold of ~13 KB | 312.9 | 337.4 |
| SessionStart | 308.6 | 458.4 |
| SessionEnd | 462.0 | 890.8 |

| Output (synthetic, seeded) | raw bytes | model sees | saved | secrets leaked |
|---|---:|---:|---:|---:|
| pytest dump (4 failures) | 13435 | 4780 | 64.4% | 0 |
| git log --stat (260 commits) | 117629 | 2342 | 98.0% | 0 |
| build log (900 modules, 1 error) | 56177 | 4543 | 91.9% | 0 |
| deploy log with 4 secrets | 20834 | 3580 | 82.8% | 0 |

Behaviour with a live agent (blocking, folding, memory, symbols) was checked with `claude -p` and is recorded in [`docs/EVIDENCE.md`](docs/EVIDENCE.md)
(written in Turkish).

## Optional LLM specialists

The core is offline and free. To enable these, copy `.env.example` to `~/.kerno/.env`, set `KERNO_LLM_PROVIDER=deepseek` and `DEEPSEEK_API_KEY`
(`openai`, `openrouter` and `ollama` are accepted but have only been tested against a mock server; `thinking` is sent to DeepSeek only, and a local Ollama needs no key and costs nothing).

```
kerno scout "where is ownership of an order checked?"      # file:line dossier, <= 3,000 characters
kerno critique --base HEAD                                  # two-stage review against the saved spec
kerno eye screenshots/                                      # layout defects in up to 4 screenshots
kerno distill --apply-candidates                            # rule drafts from your own evidence, candidates only
```

Live runs with `deepseek-flash` on tiny synthetic inputs (your inputs will be larger and cost more):

| Specialist | What happened | time | estimated USD |
|---|---|---:|---:|
| `scout` | found the missing ownership check, correct file and line (10-file toy repo) | 2.7 s | 0.0004 |
| `critique` | found both planted bugs in both stages | 4.9-8.3 s | 0.0011-0.0015 |
| `eye` | found the black logo box, misaligned buttons, clipped bar; flagged a faint strip | 3.5 s | 0.0007 |
| `distill` | three rules from three made-up fail/pass records, all kept as candidates | 1.5 s | 0.0003 |

- One request and one JSON answer; only `scout` may retry once when the answer is unusable. No loops, no file edits.
- Daily and monthly caps (`KERNO_LLM_DAILY_CAP_USD=0.08`, `KERNO_LLM_MONTHLY_CAP_USD=2.50`) are checked before every request. Costs are estimates; your provider's bill is authoritative.
- Privacy: see [`SECURITY.md`](SECURITY.md). **Screenshots cannot be redacted.**

## Architecture

```
 Claude Code (terminal or desktop app) --hook event, JSON on stdin-->  python -I -S bin/kerno_hook.py <event>   (fail-open + hook_errors.log)
     pre-tool   -> shield: allow | ask | deny          post-tool -> summarizers -> folded output (+ raw, redacted, in SQLite FTS5)
     session-*  -> capsules per work tree, approved rules and the active spec per repository
 <KERNO_HOME>/kerno.sqlite (WAL, versioned migrations)          kerno <command> = the same code from a terminal or a slash command
```

Approved rules, specs and stored runs are keyed by repository, so a new desktop chat in a fresh `.claude/worktrees/<random>` folder still has them. Session
capsules are keyed by worktree and branch.

## Limitations

- Live behaviour was verified on Claude Code 2.1.318, headless, Windows 10, mostly with Haiku. Hook contracts can change between versions.
- Linux and macOS are exercised only by CI (see the Actions tab); no live agent session has been run there. The v1.4.0 run failed on macOS because
  of a test that assumed four CPUs.
- The 1.5.0 `Stop`, `SubagentStart` and `PostCompact` hooks follow the published schemas and hermetic tests; they have not been watched with a live agent.
- `PostCompact` cannot add context in Claude Code, so Kerno hands the spec and proof state back through `SessionStart` after a compaction.
- The Stop gate counts edits made with the agent's edit tools; code changed only by shell commands does not start it (the commit gate still sees it).
- The blob check trusts git's default content conversion (CRLF); other clean filters (for example LFS) on code files would read as unverified.
- A command that exits non-zero fires `PostToolUseFailure`, which cannot replace output: use `kerno run` for failing test runs.
- Every hook starts a Python process (about 40 ms on the test machine before Kerno does anything).
- Shield, redactor and audit are pattern based: they catch accidents, not adversaries. A clean audit score is not a security guarantee.
- Token figures are bytes divided by 4, an estimate. `doctor` only knows what Kerno recorded on this machine.
- The slash commands are instructions to the model, not enforcement: `/kerno-plan` asks it not to edit, nothing locks the files.
- `verify --changed` runs no types and no tests.
- The shield sees only the agent's `Bash` and `PowerShell` tool calls: commands you type yourself (or other shell tools) are not gated.
- Go and Rust symbols come from line-based patterns, not a parser: unusual formatting is missed.
- `kerno impact` takes ~40 ms on a small repository and ~180 ms warm (20 s the first time) on a 1,900-file one; `kerno map --warm` pays the first time once.
- On careful, targeted work the fixed cost can exceed the saving (see the table above).
- The evidence gate adds ~0.15 s to `git commit` commands on a 1,900-file repository.
- The `.dockerignore` check infers the build context from `COPY` lines; it cannot see `docker build` flags or compose files.
- LLM answers are claims to verify. `scout` once returned invalid JSON in live testing (hence the retry). `eye` does not measure contrast or pixels; use DOM tools.
- The plugin files (`hooks/hooks.json`, `.claude-plugin/`) are **experimental and unverified**: they need `python` (3.10+) on `PATH`, which stock macOS and
  many Linux systems do not have, and they do not expose the slash commands. Use the installer.

Tests: `python -m unittest discover -s tests` (a few minutes). See [`CONTRIBUTING.md`](CONTRIBUTING.md), [`SECURITY.md`](SECURITY.md), [`CHANGELOG.md`](CHANGELOG.md).
