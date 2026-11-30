---
description: List Kerno's candidate and approved rules for this repository, or approve/reject one
argument-hint: "[approve|reject|archive|promote ID]"
---
<!-- kerno-managed: installed by `kerno install`, removed by `kerno uninstall`; edit a copy under another name if you want to change it -->
Rules are only approved or rejected when the user's own message says so, for example `/kerno-instincts approve 3`.

If the user gave NO arguments, run this command:

```
{{KERNO}} instinct list --status all
```

If the user gave arguments, run this one instead and show its output unchanged (do not summarize it, do not run anything else):

```
{{KERNO}} instinct $ARGUMENTS
```
