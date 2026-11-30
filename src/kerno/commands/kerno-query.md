---
description: Bring back exact lines from a compressed command output stored by Kerno
argument-hint: "'<term>' [--id N] | --id N --lines A-B"
---
<!-- kerno-managed: installed by `kerno install`, removed by `kerno uninstall`; edit a copy under another name if you want to change it -->
Kerno folded a long command output. This retrieves the hidden lines from the local store. Use the run id printed in the `[kerno ...]` header or footer.

Run exactly this one command with the Bash tool and show its output to the user unchanged (do not summarize it, do not run anything else):

```
{{KERNO}} query $ARGUMENTS
```
