---
description: Kerno plan: atomic 2-5 minute steps verified against the code, plus a 3-point Red-Team
argument-hint: "[spec slug or task]"
---
<!-- kerno-managed: installed by `kerno install`, removed by `kerno uninstall`; edit a copy under another name if you want to change it -->
Task: $ARGUMENTS

**Edit NO file in this command** (no Edit, Write, or shell redirection). Answer in the user's language.

1. Read the agreement, then the code map (use `spec show <slug>` for the listed slug):

```
{{KERNO}} spec list
```

```
{{KERNO}} map
```

2. Verify every function, class and file you will name with `sym <name>`, and run `impact <file>` for each file you will change (same program as above): list its tests in the steps.
3. Write the plan as numbered **atomic steps of 2-5 minutes**: file:line, the change, the exact command that proves it, expected result. Test steps come before code steps.
4. **Red-Team, 3 points.** Attack your own plan to make it stronger, not smaller: (a) the input or state that breaks it, (b) the hidden coupling or race it touches, (c) the claim you have not verified. Give the concrete fix for each and fold it into the steps.
5. End with: `Approve this plan?` and stop. No file is touched before an explicit yes.
