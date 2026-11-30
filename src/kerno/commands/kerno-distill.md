---
description: Kerno distill: draft short project rules from this repository's own evidence
argument-hint: "[--apply-candidates]"
---
<!-- kerno-managed: installed by `kerno install`, removed by `kerno uninstall`; edit a copy under another name if you want to change it -->
Optional, paid (cents): it sends redacted evidence summaries to the configured LLM provider. Run exactly this one command with the Bash tool:

```
{{KERNO}} distill $ARGUMENTS
```

If it says external LLM use is DENIED, show that line and stop: **never run `llm allow` yourself**; only the user decides.

Show the drafts in the user's language. Pass `--apply-candidates` only if the user asked to store them. Never approve a rule yourself: candidates become active only when the user's own message says so (`/kerno-instincts approve <id>`).
