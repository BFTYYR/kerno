---
description: Kerno review: spec compliance, then hostile code, security and race review
argument-hint: "[base ref or spec slug]"
---
<!-- kerno-managed: installed by `kerno install`, removed by `kerno uninstall`; edit a copy under another name if you want to change it -->
Scope: $ARGUMENTS (default: the uncommitted diff)

**Stage 1, spec compliance.** Read the agreement (`{{KERNO}} spec list`, then `spec show <slug>`) and the diff. For each requirement: done (file:line), missing, or added without being asked.

**Stage 2, hostile review.** Only after stage 1. Assume the code is wrong and try to prove it: bad and huge input, error paths, resource leaks, injection, secrets, authorization/IDOR, race conditions, Windows paths, missing timeouts, tests that cannot fail.

Each finding: severity, file:line, the concrete failing scenario, the fix. No finding without a scenario.

**No sycophancy.** When feedback arrives (from a person or a tool), do not agree by reflex: check it against the code first. Right: fix it. Wrong: say why, with evidence. Never write "great point" instead of verifying.

End with fresh evidence and a verdict (ship / fix first):

```
{{KERNO}} verify --changed
```

Optional second opinion: if LLM specialists are configured, also run `{{KERNO}} critique` and verify each of its findings.
