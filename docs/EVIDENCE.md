# Evidence

What was measured, how, and what it does not show. Measurements: Windows 10, Python 3.12.7, one machine, 2026-11-30.

## A/B: what the model has to read

`python benchmarks/ab_harness.py` (offline, 0 USD, synthetic fixtures, tokens = bytes/4 on both sides). Version 1.4.0:

| Scenario | Without Kerno (naive) | Without Kerno (careful) | With Kerno | refusals | answer found |
|---|---:|---:|---:|---:|:---:|
| debug a noisy ~80 KB failing test log | 18809 | 613 | 128 | 0 | yes |
| find a symbol and what a change would break | 3183 | 146 | 135 | 0 | yes |
| find one value in a ~50 KB file | 13208 | 19 | 131 | 1 | yes |
| **total** | **35200** | **778** | **394** | | |

Kerno's fixed cost per new chat: about 263 tokens (command descriptions).
Net saving over the three tasks after that cost: **+34543 tokens against the naive way, +121 against the careful way** (estimates, bytes/4).

Careful baselines: debug a noisy ~80 KB failing test log: harness preview, then one search of the saved file; find a symbol and what a change would break: grep, then read only the matching functions; find one value in a ~50 KB file: plain grep for the name (a careful model needs no tool for this).

**Read this honestly.** The change from -762 (1.3.0) to +121 comes almost entirely from one rule: passing lines of a verbose test run are now counted
instead of previewed. The first fixture is made of exactly such lines, so a log full of other noise will not shrink as much. +121 tokens over three small
tasks is break-even, not a saving. The live runs below are the better evidence.

## Live A/B (Claude Haiku, 2026-11-30)

`python benchmarks/ab_harness.py --live-haiku`: synthetic throw-away repositories, **one run per cell**, A = hooks disabled, B = Kerno `standard`.
Total spent: 0.0423 USD (cap 0.20). All six runs passed their check. Run before the 1.4.0 output slimming.

| Task | | input | cache read | cache write | output | turns | seconds | USD |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| bug in a noisy 60 KB log | A | 18 | 291230 | 38673 | 1765 | 10 | 24.5 | 0.01153 |
| | B | 10 | 161412 | 13292 | 1029 | 6 | 16.8 | 0.00479 |
| signature change, 12 callers | A | 12 | 203404 | 15738 | 2631 | 7 | 22.9 | 0.00650 |
| | B | 14 | 240658 | 16951 | 3011 | 7 | 30.3 | 0.00730 |
| one-line fix in a 55 KB file | A | 8 | 130608 | 14721 | 976 | 4 | 12.9 | 0.00474 |
| | B | 16 | 279280 | 16459 | 2662 | 9 | 28.9 | 0.00742 |

Sum: A 0.0228 USD, B 0.0195 USD (-14%). **The whole gain is the first task.** Tasks 2 and 3 cost more and took longer with Kerno; in task 3 the large-file
read guard probably forced extra turns. With n=1 this shows direction at most: no threshold was retuned on it.

## Provider prefix cache (`d28`, live, synthetic)

Two `critique` calls with the same static system prompt in an isolated database: 256 and 128 prompt tokens reported as cached (58% and 29%), 0.00090 and
0.00102 USD, 5.3 s and 5.8 s. The first call was already partly cached from earlier runs the same day, and the second reported *less*: the provider's cache
is best effort and these prompts (about 440 tokens) are small. No claim of a steady saving is made.

## Latency on a repository with ~1,900 source files

| Measurement (median) | 1.2.0 | 1.4.0 | target | met |
|---|---:|---:|---:|:---:|
| `impact`, warm | 138 ms | 183 ms (min 182, max 188) | < 50 ms | no, **slower** |
| `impact`, first call (cold) | 16.4 s | 19.6 s | none | - |
| time the commit gate adds to `git commit` | ~145 ms | ~146 ms | < 50 ms | no |
| `gate.verdict` alone | - | 50 ms | | |

`impact` is slower because it now also walks data, template and config files and loads reference edges; the directory walk alone is ~93 ms. Asking git
instead does not help on this machine: `git --version` takes ~82 ms, `git diff --cached` ~134 ms, `git status` ~147 ms. The gate therefore still reads the
git index itself and starts no process.

Reference edges first chained transitively there and reported 314 affected tests; counting a reference for one hop only gives 28 (27 with imports alone).

## Pre-commit: affected tests in parallel

Same repository (Kerno), 24 affected test files: 4 workers 115 s, 1 worker 335 s. The 1.3.0 hook took 237 s for 23 files. The slowest file bounds the rest.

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
- The impact graph reads static imports and unambiguous file names in string literals: its result is a lower bound, and a named file may be a false link.
- The gate sees only what the agent runs through its tools; commands typed by a person are not gated.
- The gate does not see brand-new files that were neither added to git nor written with the agent's edit tools.
- The workflow commands are instructions to a model, not enforcement, and their effect on outcomes has not been measured.
