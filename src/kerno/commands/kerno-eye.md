---
description: Kerno eye: a vision model looks for layout defects in up to 4 screenshots
argument-hint: "<png or folder> [--context \"<note>\"]"
---
<!-- kerno-managed: installed by `kerno install`, removed by `kerno uninstall`; edit a copy under another name if you want to change it -->
Optional, paid (cents). **Images cannot be redacted**: do not send screenshots that show secrets or other people's personal data; ask first if unsure. Run with the Bash tool:

```
{{KERNO}} eye $ARGUMENTS
```

If it says external LLM use is DENIED, show that line and stop: **never run `llm allow` yourself**; only the user decides.

If it says LLM specialists are off, capped or a key is missing, show that line and stop. Otherwise check each finding against the screenshot yourself and report only the ones you can see, in the user's language. Change nothing until asked.
