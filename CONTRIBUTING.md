# Contributing

Kerno is pure Python standard library on purpose: a hook runs after every tool call, so start-up time and a small attack surface matter more than convenience.

## Rules

1. No runtime dependencies. `pyproject.toml` keeps `dependencies = []`. No Pillow, no requests: image headers are read with `struct`, HTTP is `urllib`.
2. No `except: pass`. A hook may fail open (exit 0) but must leave a line in `<KERNO_HOME>/hook_errors.log`. `kerno verify` enforces this.
3. Redact before you write. Anything stored goes through `kerno.shield.redactor.redact`.
4. Numbers in the README come from `python benchmarks/run_bench.py` on a real machine. No guessed percentages.
5. Never edit a shipped migration in `src/kerno/db.py`; append a new one.

6. Auto Mode safe: hooks never return `updatedInput`, fail open, and never loop the model.
7. LLM code is opt-in and lives in `src/kerno/llm/`; the core must not import it (a test checks this). Tests use a local mock server, never a real key.
8. Never commit personal paths, private project names or secrets; `test_oss_privacy_clean` enforces it.

## Three operating systems

CI runs Linux, Windows and macOS on Python 3.10-3.13. Use `os.path`/`pathlib`, UTF-8 explicitly, `os.replace` through `platform_io`, and no symlinks or shell-only commands.

## Checks before a pull request

```
python -m pip install -e . ruff
ruff check .
python -m unittest discover -s tests        # about 2 minutes
python -m kerno verify
```

While developing, run only the test file of the module you touch: `python -m unittest tests.test_runner`.

## Layout

`src/kerno/hooks/` hook handlers, `shield/` guard and redactor, `runner/` fold/unfold store, `instincts/`, `verify/`, `memory/`, `audit/`, `budget/`, `rules/`, `llm/`, `doctor.py`, `installer.py`, `commands/` the slash commands that `kerno install` copies.
