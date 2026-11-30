---
description: Kerno brainstorm: pick a gear, explore with the map, ask at most 3 questions, save a spec
argument-hint: "<what you want to build>"
---
<!-- kerno-managed: installed by `kerno install`, removed by `kerno uninstall`; edit a copy under another name if you want to change it -->
Request: $ARGUMENTS

Design before code. Do not edit any file in this command. Answer in the user's language.

1. Pick the gear and say why in one line: **surgical** (one place, obvious: skip to step 5), **standard** (a feature or a few files), **deep** (architecture, data, security, money).
2. Explore once, never twice. Run this first, then open only what it points to:

```
{{KERNO}} map
```

   Never ask what the repository already shows (language, framework, layout).
3. Ask at most **3 sharp questions** whose answers change the design. Wait.
4. Offer **2-3 approaches** with their trade-offs and your recommendation. YAGNI: cut what was not asked.
5. When the user approves, save the agreement (<= 2,500 characters; goal, decisions, out of scope, done-when):

```
{{KERNO}} spec save <slug> --gear <surgical|standard|deep> --summary "<text>" --files <a.py,b.py>
```

Then suggest `/kerno-plan`. No code until the user approves.
