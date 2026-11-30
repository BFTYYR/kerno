# Kerno architecture

The single source of truth for how Kerno 1.x is built. Measurements and their limits are in [`EVIDENCE.md`](EVIDENCE.md).

## Goal and constraints

A local hook engine for coding agents (Claude Code first) that unites a disciplined workflow with deterministic enforcement, without the weight of loading
two large plugin ecosystems at once. Python 3.10+ standard library only; no runtime dependencies, no Node, no symlinks. The core makes no network request.

Invariants (tested): hooks never return `updatedInput`; every hook fails open and leaves a line in `hook_errors.log`; no `except: pass`;
`SessionStart` output is at most 3,500 characters and `/clear` gets nothing; stored text passes the redactor.

## Layers

```
agent ──hook event──> python -I -S src/kerno/hooks/entry.py <event>        one entry path for source, pip and pipx installs
  session-start  capsules, approved rules, the branch's active spec        user-prompt  quiet router (at most one hint)
  pre-tool       shield, config protection, evidence gate (kerno/gate.py)  post-tool    output folding, edit recording, context nudge
  pre-compact / session-end  snapshot, event index, database maintenance
                                    │
                    ~/.kerno/kerno.sqlite  (WAL, versioned migrations 1-14)
                                    │
CLI and slash commands: run, query, map, sym, impact, spec, session, instinct, verify, audit, budget, doctor, report, worktree-info, demo, llm
git pre-commit (optional): kerno verify --changed --affected-tests --wiring
optional specialists (kerno/llm): scout, critique, eye, distill            the only network code
```

Identity: `repo_id` (shared by all linked worktrees) keys rules, runs, the import graph and the LLM policy; repository + branch keys specs and
verification state; worktree + branch keys short-lived capsules.

## Enforcement: three independent gates

1. **Agent hooks.** The shield denies or asks (destructive commands, secret reads, tag and bulk pushes, `llm allow`). The evidence gate warns
   (`standard`) or blocks (`strict`) a commit or pull request.
2. **Git pre-commit** (`kerno install-git-hook`). Covers what the agent hooks cannot see. Runs lint, the security scan, the wiring and hollow-code phases
   and the test files that reach the change. `git commit --no-verify` skips it, like any git hook.
3. **`kerno verify`.** The same checks on demand and in CI.

### Stop gate (1.5)

`Stop` speaks only when this session edited code (`session_edits`) and the commit gate finds no fresh proof, once per repository, branch and file set
(`stop_seen`). It exits at once while `stop_hook_active` is true. `standard` returns `additionalContext`, `strict` returns `decision: block` that one time.

### Blob ids (1.5)

A passing run stores, per code file, the git blob ids of what it saw: the index id for files whose stat matches the index, otherwise the raw and the
LF-normalised id of the file. The commit gate flags a code file whose index id is not among them and differs from `HEAD`. `HEAD` trees are read
directly from loose objects and packs (`gitobj.py`); anything unreadable means "cannot tell" and stays quiet.

### Continuity (1.5)

`SubagentStart` hands a subagent the active spec (<= 600 characters). After a compaction `SessionStart(compact)` returns the spec and the proof state
(<= 1,200). `PostCompact` has no way to add context and only counts.

### Impact-linked evidence

Editing a code file records which test files reach it in the persisted import graph. Those files must pass after the edit; a filtered run (`-k`, `::`, `-x`,
`-m`) covers nothing; a full suite covers all. Independently, code newer than the last passing run is stale; the commit hook finds that from the git index,
without starting a process. Static-hygiene phases alone never count as proof.

### Steel dome: wiring and hollow code (`ast` only, nothing executed)

- **Wiring:** in a Kerno checkout no module without an importer, no unregistered or missing command or rule file, no CLI branch calling a missing
  function. For any Python repository, `--wiring` requires each changed module to be imported by something.
- **Hollow:** swallowed errors; tests with no meaningful assertion (delegation to a helper in the same file counts); `NotImplementedError` or stub
  markers in live code; `skip` / `xfail` without a reason. Outside a Kerno checkout this is a ratchet: changed and new files fail, older ones warn, so a
  repository with history can adopt it.

## Import graph

`file_imports` caches what each file imports keyed by mtime and size; `import_edges` persists resolved edges with a reverse index. A call with nothing
changed opens no source file. Python via `ast`; JavaScript/TypeScript, Go and Rust via line patterns. The result is a lower bound: dynamic imports are
invisible.

## Memory and learning

Spec capsules per branch; session snapshots; searchable events; instincts that exist only on evidence (a gate failing then passing, a repeated shield
block), are approved by a person, are counted when injected and lose confidence when the same failure recurs (at most once a day).

## External models

Denied per repository by default (`kerno llm allow`); a loopback Ollama is exempt. Before a request: policy, redaction, input ceiling, daily and monthly
cost caps. One request and one JSON answer (`scout` may retry once). Secret-looking files are never read. Screenshots cannot be redacted; `eye` also checks
the repository the image comes from. A capability table decides what each provider may be sent.

## Impact layers (1.4)

1. **Static imports** (Python, JS/TS, Go, Rust), followed transitively.
2. **References**: a string literal (or an `os.path.join` / `/` chain) naming exactly one real file of the repository. Counted for **one hop** and never
   chained, because chains reached most of a large test suite.
3. **Declared rules** in `.kerno/impact.json`: `{"rules": [{"watch": "templates/**/*.html", "tests": ["tests/test_pages*.py"]}]}`. A broken file warns.

A changed code or config file that none of them links to a test is `UNMAPPED_CHANGE` until the whole suite passes (warn; block in `strict`;
`KERNO_ALLOW_UNVERIFIED=1` overrides). Documents never trigger it.

Affected test files run one process each, up to four at once, each with its own `TMP` and `KERNO_HOME` (`KERNO_VERIFY_WORKERS=1` for one).

## Output folding (1.4.2)

Folding is for noise: test, build, install and long log output over 2,500 characters. A command that only reads text (`cat`, `sed`, `grep`, `git diff`, ...,
without running anything else, not on a `.log` file) is passed through whole below 30,000 characters, because the model asked for exactly that text.

## Context meter and read guard (1.4.1)

The nudge reads the last `usage` from the tail of the transcript. Window, first match wins: `KERNO_CONTEXT_WINDOW`; `CLAUDE_CODE_DISABLE_1M_CONTEXT`
(200K); usage above 200K or `[1m]` (1M); a model id Claude Code runs at 1M without a suffix (1M); else 200K. Hooks are given no window size, so a new model
family or a gateway alias needs this list or the variable updated.

A blind `Read` is redirected above 120 KB (about 30K tokens). The reasoning is that an extra turn resends the whole prefix and can cost more than a
mid-size file; the live runs did **not** test it, because the model never read blindly (see `EVIDENCE.md`).

Latency targets without a background process: warm `impact` and the commit gate at most 250 ms on Windows, 100 ms on Linux and macOS (not measured there).

## Measured position

See [`EVIDENCE.md`](EVIDENCE.md). In short: large savings against dumping raw output and whole files; on careful, targeted work the fixed cost can exceed
the saving. Repeated live runs (four small synthetic tasks, three runs each) showed no net saving: +4% cost and +37% time at the median.

## Known limitations

- Heuristics catch accidents, not adversaries. A person can always bypass a local gate.
- The commit gate does not see new files that were neither added to git nor written with the agent's edit tools. Staged content is compared with the last
  passing run only after a run recorded it (1.5 or later).
- The hollow-code rules can be satisfied by a weak assertion; they find absence, not quality.
- The git pre-commit runs the working tree, not a staged snapshot; with a wide change it runs many tests and takes as long as they do.
- On a 1,900-file repository warm `impact` and the commit gate remain above their targets (see `EVIDENCE.md`).
- Verified live mostly with one Claude Code version on Windows; Linux and macOS rely on CI.

## History

1.0 core and open-source packaging · 1.0.1 branch-isolated specs, safe search, Go/Rust symbols, hook repair · 1.1 installable entry point, evidence gate,
`impact`, dry runs, demo · 1.2 default-deny external models, persisted graph, impact-linked evidence, router, self-test, A/B harness · 1.3 wiring and
hollow-code phases, git pre-commit, one entry path, safer migration · 1.4
three-layer impact, `UNMAPPED_CHANGE`, parallel affected tests, live A/B · 1.5 Stop gate, blob-id commit gate, subagent and compaction
continuity, field report.
