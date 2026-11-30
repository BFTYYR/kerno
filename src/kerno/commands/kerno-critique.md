---
description: Kerno critique: a second model reviews the diff in two stages (spec, then bugs and races)
argument-hint: "[--base REF] [--spec SLUG]"
---
<!-- kerno-managed: installed by `kerno install`, removed by `kerno uninstall`; edit a copy under another name if you want to change it -->
Optional, paid (cents): it sends the redacted diff to the configured LLM provider. Run exactly this one command with the Bash tool:

```
{{KERNO}} critique $ARGUMENTS
```

If it says external LLM use is DENIED, show that line and stop: **never run `llm allow` yourself**; only the user decides.

If it says LLM specialists are off, capped or a key is missing, show that line and stop. Otherwise **verify every finding against the code** before agreeing with it: say confirmed (with file:line) or rejected (with the reason). Change nothing until the user asks. Answer in the user's language.
