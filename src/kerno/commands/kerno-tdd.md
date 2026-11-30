---
description: Kerno TDD: strict RED, GREEN, REFACTOR with fail-then-pass evidence
argument-hint: "<behaviour to build>"
---
<!-- kerno-managed: installed by `kerno install`, removed by `kerno uninstall`; edit a copy under another name if you want to change it -->
Behaviour: $ARGUMENTS

Strict test-first, one behaviour at a time. Run **every** test through Kerno so the exit code is real and the fail -> pass pair is recorded:

```
{{KERNO}} run -- <test command>
```

1. **RED**: write the smallest test for the behaviour. Run it. It must fail, and for the right reason (not an import or syntax error). Quote the failing line. A test that passes at once proves nothing: fix the test.
2. **GREEN**: the least code that passes. Run the same command again. Show the exit code 0.
3. **REFACTOR**: only while green; run again after each change.
4. Next behaviour: back to RED. Include one edge case (empty, huge, bad input, concurrent).

Never write production code without a failing test first. Never weaken an assertion to pass. If the same test fails twice after a fix, stop and run `/kerno-debug`.

Finish with fresh evidence:

```
{{KERNO}} verify --changed
```
