# Hygiene: the smallest sufficient change
- Find before reading: `kerno map`, `kerno sym <name>`, then open only the needed lines.
- Change only what the task needs; no drive-by refactors or reformatting.
- Delete temporary scripts, debug prints and `patch_*.py` before finishing.
- Never edit linter, test or permission config just to turn a check green.
- Gate: `kerno verify --changed`.
