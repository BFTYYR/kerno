---
description: Kerno finish: fresh evidence gate, then merge, PR, keep or discard
argument-hint: ""
---
<!-- kerno-managed: installed by `kerno install`, removed by `kerno uninstall`; edit a copy under another name if you want to change it -->
**Gate: verification before completion.** Run it now, in this turn; older results do not count. If anything fails, stop and fix: do not offer the options below.

```
{{KERNO}} verify
```

**Where am I?** Run `{{KERNO}} worktree-info`. If `is_pc_app_worktree` is true, the desktop app made this worktree for this chat: **never remove it (not even on Discard) and never create another one inside it**. Remove any other worktree only when `safe_to_remove` is true.

Close the spec if its work is done (`{{KERNO}} spec close <slug>`), then offer exactly these four and wait:

1. **Merge** into the main branch (then re-run the gate on the merged result).
2. **Pull request** (push and open it).
3. **Keep** the branch as it is (say its name and where it is).
4. **Discard** (list the commits and files that will be lost; require the user to type `discard`).

Push, merge and delete only after the user picks. Report what was actually done.
