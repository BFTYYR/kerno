---
description: Kerno impact: who depends on a file or symbol, and which tests to run
argument-hint: "<file or symbol> [--depth 2]"
---
<!-- kerno-managed: installed by `kerno install`, removed by `kerno uninstall`; edit a copy under another name if you want to change it -->
Run exactly this one command with the Bash tool. It is static and read-only.

```
{{KERNO}} impact $ARGUMENTS
```

Then, in the user's language: what could break and which test files to run first. It reads imports only, so treat the list as a lower bound.
