---
description: Kerno debug: 4-phase root-cause protocol, one fix, one regression test
argument-hint: "<symptom or failing command>"
---
<!-- kerno-managed: installed by `kerno install`, removed by `kerno uninstall`; edit a copy under another name if you want to change it -->
Symptom: $ARGUMENTS

No fix before the root cause is known. Run commands through `{{KERNO}} run -- <command>`.

**Phase 1, trace the root cause.** Read the whole error. Reproduce it. Check what changed (git diff, log). Follow the bad value backwards from where it fails to where it is born. In multi-component paths, log at each boundary before guessing.

Before changing anything, `{{KERNO}} impact <file>` shows who depends on it and which tests to run.

**Phase 2, compare patterns.** Find a working example of the same thing in this repository. List every difference, however small.

**Phase 3, minimal hypothesis.** State one: "X happens because Y". Test it with the smallest possible change or probe, one variable at a time. Wrong: form a new hypothesis, do not stack fixes.

**Phase 4, one fix.** First a regression test that fails now. Then a single change at the root cause (not at the symptom, no extra cleanup). The test passes, then:

```
{{KERNO}} verify --changed
```

After **3 failed fixes**, stop: the design is the suspect. Say so and discuss before a fourth.

Report: root cause (file:line), the fix, the evidence.
