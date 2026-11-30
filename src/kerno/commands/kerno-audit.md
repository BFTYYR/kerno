---
description: Security score of the agent configuration
argument-hint: "[--target DIR]"
---
<!-- kerno-managed: installed by `kerno install`, removed by `kerno uninstall`; edit a copy under another name if you want to change it -->
Run exactly this one command with the Bash tool. It is read-only and never prints secret values.

```
{{KERNO}} audit $ARGUMENTS
```

Then, in the user's language: the score, and the fixes in order CRITICAL, HIGH, WARN (one line each). Do not open the reported secret files and do not change anything unless asked.

Rule card: `{{KERNO}} rules show security`
