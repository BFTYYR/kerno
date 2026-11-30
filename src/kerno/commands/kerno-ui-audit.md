---
description: Kerno UI audit: 3 viewports x 2 themes x empty and full, plus geometry and console gates
argument-hint: "<url or screen>"
---
<!-- kerno-managed: installed by `kerno install`, removed by `kerno uninstall`; edit a copy under another name if you want to change it -->
Screen: $ARGUMENTS

Use the browser tool you have. If you have none, say so; never judge a screen from the source alone.

**Matrix (12 views):** widths **1440 / 768 / 390** x themes **day / night** x density **empty** and **100% full**. Fill the full state through the UI itself (long names, maximum rows, big numbers) and **save** it, then reload and check what really renders.

**Gates for every view:**
- Geometry from the DOM: no overlap, clipping, text spilling its box, horizontal page scroll, uneven or collapsed gaps; touch targets >= 44 px.
- ARIA and keyboard: labels on controls, visible focus, sensible tab order, dialogs close with Escape.
- Fonts and images loaded (no fallback flash, no black or broken logo box).
- Scrollbars: only where content scrolls; no double or orphan bars.
- Console: zero errors and zero failed requests.

Report a table (view x gate), then each defect with a screenshot, the measured numbers and the fix. "Looks fine" without a measurement is not a pass.

Rule card: `{{KERNO}} rules show ui-density`

Optional: if LLM specialists are configured and no screenshot holds secrets or personal data, run `{{KERNO}} eye <folder>` and confirm each finding.
