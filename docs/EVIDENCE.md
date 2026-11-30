# Evidence

What was measured, how, and what it does not show. Measurements: Windows 10, Python 3.12.7, one machine, 2026-11-30.

## A/B: what the model has to read

`python benchmarks/ab_harness.py` (offline, 0 USD, synthetic fixtures, tokens = bytes/4 on both sides). Version 1.3.0 (shorter command descriptions):

| Scenario | Without Kerno (naive) | Without Kerno (careful) | With Kerno | refusals | answer found |
|---|---:|---:|---:|---:|:---:|
| debug a noisy ~80 KB failing test log | 18809 | 613 | 1006 | 0 | yes |
| find a symbol and what a change would break | 3183 | 146 | 138 | 0 | yes |
| find one value in a ~50 KB file | 13208 | 19 | 133 | 1 | yes |
| **total** | **35200** | **778** | **1277** | | |

Kerno's fixed cost per new chat: about 263 tokens (command descriptions).
Net saving over the three tasks after that cost: **+33660 tokens against the naive way, -762 against the careful way** (estimates, bytes/4).

Careful baselines: debug a noisy ~80 KB failing test log: harness preview, then one search of the saved file; find a symbol and what a change would break: grep, then read only the matching functions; find one value in a ~50 KB file: plain grep for the name (a careful model needs no tool for this).

**Read this honestly.** Against dumping raw output and whole files, Kerno saves most of the tokens. Against a model that already works carefully
(targeted grep, and Claude Code's own truncation of very large outputs), these three small tasks do **not** pay back Kerno's fixed cost. The case for Kerno
therefore rests on (a) the times the careful path is not taken, (b) its guards, memory and evidence gate, and (c) long sessions where the fixed cost is
amortised. None of (a)-(c) is quantified by this harness. A comparison with a live model (`--live-haiku`) exists but has **not** been run.

## Provider prefix cache (`d28`, live, synthetic)

Two `critique` calls with the same static system prompt in an isolated database: 256 and 128 prompt tokens reported as cached (58% and 29%), 0.00090 and
0.00102 USD, 5.3 s and 5.8 s. The first call was already partly cached from earlier runs the same day, and the second reported *less*: the provider's cache
is best effort and these prompts (about 440 tokens) are small. No claim of a steady saving is made.

## Latency on a repository with 1,921 source files

| Measurement | 1.1.0 | 1.2.0 | target | met |
|---|---:|---:|---:|:---:|
| `impact`, warm | 544 ms | 138 ms (min 132, max 160) | < 100 ms | no |
| `impact`, first call (cold) | 16,058 ms | 16,413 ms | none | - |
| time the commit gate adds to `git commit` | ~300 ms | ~145 ms | < 50 ms | no |

Where the rest goes: listing the directory tree alone takes ~85 ms (impact) and checking the tracked code files for changes ~48 ms (gate). A 4-thread
directory walk saved only ~20 ms in a trial and was not kept. `kerno map --warm` pays the cold cost once.

## Behaviour verified with a live agent

`claude -p`, Claude Haiku, Auto Mode, throw-away repositories (details in `KANITLAR.md`, Turkish):

- Shield blocks and output folding work without an extra turn.
- Evidence gate: `standard` - the commit happened and the model quoted Kerno's `STALE_EVIDENCE` line verbatim; `strict` - the commit was blocked.
- `/kerno-plan` produced a plan without editing any file.
- **Not** verified live: the `UserPromptSubmit` router, the `PowerShell` matcher and the `UNVERIFIED_IMPACT` variant (hermetic tests only).

## Optional specialists (DeepSeek `deepseek-flash`, tiny synthetic inputs)

| Specialist | Result | estimated USD per call |
|---|---|---:|
| scout | located the missing ownership check (file and line) | 0.0004 |
| critique | found both planted bugs | 0.0011 - 0.0015 |
| eye | found the planted layout defects; its coordinates are unreliable | 0.0006 - 0.0007 |
| distill | three rules from three made-up records, all kept as candidates | 0.0003 |

## Limitations

- One machine, one author, synthetic fixtures; no independent replication.
- Token figures are estimates. `kerno doctor`'s Net-ROI is the same kind of estimate and mostly reflects the sessions that built Kerno.
- Shield, redactor, audit, router and the evidence gate are heuristics. They prevent accidents, not a determined adversary.
- The import graph reads static imports only: its result is a lower bound.
- The gate sees only what the agent runs through its tools; commands typed by a person are not gated.
- The gate does not see brand-new files that were neither added to git nor written with the agent's edit tools.
- The workflow commands are instructions to a model, not enforcement, and their effect on outcomes has not been measured.
