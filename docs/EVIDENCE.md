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

## Live A/B, repeated (1.4.1, Claude Haiku, 2026-11-30)

`python benchmarks/ab_harness.py --live-haiku --runs 3`: synthetic repositories, A = hooks disabled, B = Kerno `standard`. Three runs per cell,
24 of 24 passed, 0.1190 USD (cap 0.25).

| Task | A median USD (min-max) | B median USD (min-max) | A seconds | B seconds | turns A / B |
|---|---:|---:|---:|---:|---:|
| 1 bug in a noisy 55 KB log | 0.00501 (0.00450-0.00509) | **0.00427** (0.00419-0.00487) | 13.6 | 15.5 | 6 / 5 |
| 2 signature change, 12 callers | **0.00465** (0.00443-0.00469) | 0.00613 (0.00558-0.00641) | **14.8** | 27.6 | 4 / 6 |
| 3 one-line fix, 41 KB file | 0.00465 (0.00459-0.00513) | 0.00471 (0.00464-0.00560) | 13.3 | 15.7 | 5 / 5 |
| 4 one rule, 158 KB file | 0.00479 (0.00403-0.00600) | 0.00475 (0.00446-0.00586) | 13.4 | 16.5 | 4 / 5 |
| sum of medians | **0.01910** | 0.01986 (+4%) | **55.1** | 75.3 (+37%) | |

**Net result: on these tasks Kerno did not save money or time.** All twelve B runs cost 0.0615 USD against 0.0576 for A (+7%). The one clear gain is
the noisy log (-15% cost, not faster); the signature change is clearly worse (+32% cost, nearly twice the time) and the reason has not been
established. Tasks 3 and 4 are within each other's spread.

**The read guard never fired**, in any of these runs: the model searched before reading. A control arm ran task 3 three times with the old 40 KB limit:
median 0.00521 USD, guard fired 0 times, all passed (0.0153 USD). A free probe confirmed that a blind `Read` of that file is refused and counted. So the
1.4.0 single-run loss on that task cannot be attributed to the guard, and these data neither support nor refute the new 120 KB limit.

Raw runs (arm, turns, seconds, USD, input, cache read, cache write, output):

| run | task | arm | turns | s | USD | in | cache read | cache write | out | check |
|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---|
| 1 | 1 | A | 6 | 15.4 | 0.00501 | 10 | 166428 | 14238 | 1001 | PASS |
| 1 | 1 | B | 5 | 15.5 | 0.00419 | 8 | 125169 | 12826 | 746 | PASS |
| 1 | 2 | A | 4 | 14.8 | 0.00469 | 6 | 90916 | 15366 | 1415 | PASS |
| 1 | 2 | B | 6 | 27.6 | 0.00613 | 12 | 203058 | 15565 | 1961 | PASS |
| 1 | 3 | A | 5 | 12.8 | 0.00465 | 10 | 164171 | 13207 | 734 | PASS |
| 1 | 3 | B | 5 | 15.1 | 0.00471 | 10 | 163076 | 13539 | 732 | PASS |
| 1 | 4 | A | 7 | 18.4 | 0.00600 | 12 | 208514 | 15944 | 1458 | PASS |
| 1 | 4 | B | 5 | 16.5 | 0.00475 | 10 | 161966 | 13399 | 909 | PASS |
| 2 | 1 | A | 6 | 13.6 | 0.00509 | 10 | 167726 | 14737 | 922 | PASS |
| 2 | 1 | B | 5 | 14.1 | 0.00427 | 8 | 125232 | 12912 | 872 | PASS |
| 2 | 2 | A | 5 | 15.3 | 0.00443 | 6 | 90961 | 14113 | 1398 | PASS |
| 2 | 2 | B | 5 | 21.0 | 0.00558 | 10 | 164245 | 15475 | 1678 | PASS |
| 2 | 3 | A | 5 | 13.3 | 0.00459 | 8 | 128549 | 14034 | 989 | PASS |
| 2 | 3 | B | 4 | 15.7 | 0.00464 | 8 | 127657 | 14234 | 1028 | PASS |
| 2 | 4 | A | 4 | 13.4 | 0.00479 | 8 | 130967 | 14894 | 996 | PASS |
| 2 | 4 | B | 5 | 15.1 | 0.00446 | 8 | 126907 | 13728 | 884 | PASS |
| 3 | 1 | A | 5 | 12.9 | 0.00450 | 8 | 128939 | 13996 | 824 | PASS |
| 3 | 1 | B | 6 | 16.0 | 0.00487 | 10 | 162411 | 13882 | 935 | PASS |
| 3 | 2 | A | 3 | 13.8 | 0.00465 | 6 | 90793 | 15622 | 1235 | PASS |
| 3 | 2 | B | 6 | 29.2 | 0.00641 | 12 | 201618 | 16274 | 2272 | PASS |
| 3 | 3 | A | 6 | 16.0 | 0.00513 | 10 | 166001 | 14226 | 1257 | PASS |
| 3 | 3 | B | 7 | 21.7 | 0.00560 | 12 | 198746 | 14162 | 1566 | PASS |
| 3 | 4 | A | 4 | 10.6 | 0.00403 | 8 | 126270 | 12434 | 564 | PASS |
| 3 | 4 | B | 7 | 24.2 | 0.00586 | 12 | 201133 | 14979 | 1711 | PASS |

## Turn-by-turn trace of task 2 (1.4.2)

`ab_harness.py --dump-trace`, one run per arm, 0.0185 USD. This pair came out the **opposite** way: without Kerno 17 turns, 17.3 s, 0.0102 USD (the model
edited the files one `Edit` at a time); with Kerno 3 turns, 10.6 s, 0.0083 USD (one shell command). Kerno ran six hooks and added **0 bytes** to the
context in every one. So no injected text explains the earlier +32%; the editing strategy the model happens to pick moves cost and time more than Kerno
does. One run per arm cannot say whether Kerno influences that choice.

## Live A/B, first single run (1.4.0)

`python benchmarks/ab_harness.py --live-haiku`: synthetic throw-away repositories, **one run per cell**, A = hooks disabled, B = Kerno `standard`.
Total spent: 0.0423 USD (cap 0.20). All six runs passed their check. Run before the 1.4.0 output slimming.

| Task | | input | cache read | cache write | output | turns | seconds | USD |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| bug in a noisy 60 KB log | A | 18 | 291230 | 38673 | 1765 | 10 | 24.5 | 0.01153 |
| | B | 10 | 161412 | 13292 | 1029 | 6 | 16.8 | 0.00479 |
| signature change, 12 callers | A | 12 | 203404 | 15738 | 2631 | 7 | 22.9 | 0.00650 |
| | B | 14 | 240658 | 16951 | 3011 | 7 | 30.3 | 0.00730 |
| one-line fix in a 41 KB file (first labelled 55 KB) | A | 8 | 130608 | 14721 | 976 | 4 | 12.9 | 0.00474 |
| | B | 16 | 279280 | 16459 | 2662 | 9 | 28.9 | 0.00742 |

Sum: A 0.0228 USD, B 0.0195 USD (-14%). **The whole gain is the first task.** Tasks 2 and 3 cost more and took longer with Kerno; in task 3 the large-file
read guard probably forced extra turns. With n=1 this shows direction at most: no threshold was retuned on it.

## Provider prefix cache (`d28`, live, synthetic)

Two `critique` calls with the same static system prompt in an isolated database: 256 and 128 prompt tokens reported as cached (58% and 29%), 0.00090 and
0.00102 USD, 5.3 s and 5.8 s. The first call was already partly cached from earlier runs the same day, and the second reported *less*: the provider's cache
is best effort and these prompts (about 440 tokens) are small. No claim of a steady saving is made.

1.4.1 re-measurement on the same machine: warm `impact` 200 ms (min 186, max 241), the gate adds 161 ms.

The earlier < 50 ms targets were dropped: starting `git.exe` alone takes longer on the test machine and Kerno runs no background process. Linux and macOS
(target <= 100 ms) have **not** been measured.

## Latency on a repository with ~1,900 source files

| Measurement (median) | 1.2.0 | 1.4.0 | target | met |
|---|---:|---:|---:|:---:|
| `impact`, warm | 138 ms | 183 ms (min 182, max 188) | <= 250 ms | yes, but **slower** |
| `impact`, first call (cold) | 16.4 s | 19.6 s | none | - |
| time the commit gate adds to `git commit` | ~145 ms | ~146 ms | <= 250 ms | yes |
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
