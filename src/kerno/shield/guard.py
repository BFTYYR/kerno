"""PreToolUse guard: pure functions, no I/O except one ``os.stat`` for the Read size check.

Two tiers, because a hard block on a legitimate command costs a turn and trains users to switch the guard off:
  * ``deny``  : catastrophic or irreversible and almost never intended (root/home wipe, force-push to a protected branch, volume destruction,
                reading secret files into the model context). Exit code 2, deterministic.
  * ``ask``   : risky but sometimes right (``git reset --hard``, ``DROP TABLE``, ``git clean -fdx``). The user is asked; in Auto Mode an ``ask`` goes to
                the permission prompt rather than to the classifier (Claude Code hooks reference).
Nothing here ever rewrites a tool call: no ``updatedInput`` (Auto Mode rejects hook-edited calls and burns an extra turn).

Start-up cost matters (this runs before every tool call): ``re`` and the rule tables load only when a cheap substring pre-filter says the
command or path could matter, so the common ``ls`` / ``pytest`` / normal-file case never compiles a regex.
"""

from __future__ import annotations

import os

READ_GUARD_BYTES = 120 * 1024         # raw Read of a bigger file without offset/limit is refused (KERNO_READ_GUARD_BYTES overrides)


def read_guard_bytes() -> int:
    try:
        value = int(os.environ.get("KERNO_READ_GUARD_BYTES", "0"))
    except ValueError:
        return READ_GUARD_BYTES
    return value if value > 0 else READ_GUARD_BYTES

_SECRET_HINTS = ("id_", "pem", "credential", "secret", "token", ".netrc", "p12", "pfx", "ppk", "p8", "jks", "keystore", ".key", ".env")
_BASH_VERBS = ("rm", "rmdir", "rd", "remove-item")
_GIT_SUBS = ("push", "reset", "clean")
_DOCKER_SUBS = ("volume", "compose", "system", "down", "prune")
_SQL_HINTS = ("drop table", "drop database", "drop schema")


def _needs_rules(command):
    """Cheap token pre-filter: ``re`` is imported only when a command can possibly match a rule (``git status`` and ``ls`` never do)."""
    low = command.lower()
    for sep in (";", "&", "|"):          # str.split() already breaks on newlines
        low = low.replace(sep, " ")
    tokens = [t.strip("\"'`()") for t in low.split()]
    if any(t in _BASH_VERBS or t.endswith(("/rm", "\\rm")) for t in tokens):
        return True
    if "git" in tokens and any(t in _GIT_SUBS for t in tokens):
        return True
    if "llm" in tokens and "allow" in tokens:
        return True
    if ("docker" in tokens or "docker-compose" in tokens) and any(t in _DOCKER_SUBS for t in tokens):
        return True
    return any(h in low for h in _SQL_HINTS) or any(h in low for h in _SECRET_HINTS)


_PATH_HINTS = _SECRET_HINTS
_NEVER_SIZE_GUARDED = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".pdf")     # the Read tool renders these natively


class Verdict(tuple):
    """``(kind, reason, avoided_bytes)``; kind is ``"deny"`` or ``"ask"``. ``avoided_bytes > 0`` marks a helpful REDIRECT (a blind Read of a huge file that
    is blocked so the model uses ``query --file`` instead): it blocks the same way but is not an unwanted refusal, so Net-ROI does not charge it."""
    __slots__ = ()

    def __new__(cls, kind, reason, avoided=0):
        return tuple.__new__(cls, (kind, reason, int(avoided)))

    kind = property(lambda self: self[0])
    reason = property(lambda self: self[1])
    avoided = property(lambda self: self[2])


_RULES = None
_PUSH = r"\bgit(?:\.exe)?\s+(?:(?:-[Cc]\s+\S+|--?[\w-]+(?:=\S+)?)\s+)*push\b"      # `push` as the subcommand, not a word in another command


def _rules():
    global _RULES
    if _RULES is None:
        import re
        flags = r"(?:\s+-{1,2}[A-Za-z][\w-]*)*"
        root = r"(?:/|~|~/|/\*|~/\*|\$HOME|\$\{HOME\}|[A-Za-z]:\\?|[A-Za-z]:/|%USERPROFILE%)"
        end = r"""(?=\s|$|[;&|"'])"""
        deny = (
            (re.compile(r"\brm" + flags + r"\s+(?:--\s+)?" + root + end), "recursive delete of a root/home path"),
            (re.compile(r"\brm\b[^\n;&|]*--no-preserve-root"), "rm --no-preserve-root"),
            (re.compile(r"\b(?:rd|rmdir)\s+/s\b[^\n;&|]*\s[A-Za-z]:\\?" + end, re.IGNORECASE), "recursive delete of a drive root"),
            (re.compile(r"Remove-Item\b[^\n;&|]*-Recurse[^\n;&|]*\s(?:[A-Za-z]:\\?|~|\$HOME|\$env:USERPROFILE)" + end, re.IGNORECASE),
             "recursive delete of a drive/home path"),
            (re.compile(r"\bgit\s+push\b[^\n;&|]*(?:--force(?![-\w])|\s-f\b)[^\n;&|]*\b(?:main|master)\b"), "force-push to main/master"),
            (re.compile(r"\bgit\s+push\b[^\n;&|]*\b(?:main|master)\b[^\n;&|]*(?:--force(?![-\w])|\s-f\b)"), "force-push to main/master"),
            (re.compile(r"\bdocker\s+volume\s+(?:rm|prune)\b"), "docker volume removal (data loss)"),
            (re.compile(r"\bdocker[\s-]+compose\b[^\n;&|]*\bdown\b[^\n;&|]*(?:\s-v\b|--volumes)"), "docker compose down -v (data loss)"),
            (re.compile(r"\bdocker\s+system\s+prune\b[^\n;&|]*--volumes"), "docker system prune --volumes (data loss)"),
        )
        ask = (
            (re.compile(r"\bgit\s+reset\s+--hard\b"), "git reset --hard discards uncommitted work"),
            (re.compile(_PUSH + r"[^\n;&|]*\s--(?:tags|all|mirror|follow-tags)(?![-\w])"),
             "git push --tags/--all/--mirror publishes every local tag or branch, including old history"),
            (re.compile(_PUSH + r"[^\n;&|]*(?:\s\+?v\d+(?:\.\d+)+(?=\s|:|$|[;&|])|refs/tags/|\stag\s+[^-\s])"),
             "pushing a tag publishes the whole history behind it"),
            (re.compile(r"(?:\bkerno\b|kerno_cli\.py|-m\s+kerno\b|\"\")\s+llm\s+allow\b"),
             "this lets repository content be sent to an external model; only the user may decide"),
            (re.compile(r"\bgit\s+clean\b[^\n;&|]*\s-[a-z]*f[a-z]*d|\bgit\s+clean\b[^\n;&|]*\s-[a-z]*d[a-z]*f"), "git clean -fd removes untracked files"),
        )
        _RULES = {
            "deny": deny, "ask": ask,
            "sql_drop": re.compile(r"\bDROP\s+(?:TABLE|DATABASE|SCHEMA)\b", re.IGNORECASE),
            "sql_client": re.compile(r"\b(?:sqlite3|psql|mysql|mariadb|sqlcmd|duckdb|clickhouse-client|mongosh)\b", re.IGNORECASE),
            "shell_payload": re.compile(r"\b(?:bash|sh|zsh|dash|pwsh|powershell|cmd)(?:\.exe)?\b[^\n]*?\s(?:-c|-Command|/c)\b|\beval\b", re.IGNORECASE),
            "quoted": re.compile(r"""(?s)"(?:\\.|[^"\\])*"|'[^']*'"""),
            "reader": re.compile(
                r"\b(?:cat|type|more|less|head|tail|bat|nl|tac|strings|xxd|od|base64|grep|egrep|rg|ag|sed|awk|cp|mv|scp|rsync|source|Get-Content|gc|"
                r"Select-String|sls|Copy-Item)\b|(?:^|[;&|]\s*)\.\s", re.IGNORECASE),
            "split": re.compile(r"[;&|\n]+"),
        }
    return _RULES


def _scan(patterns, text):
    for pattern, reason in patterns:
        if pattern.search(text):
            return reason
    return None


def _mentions_secret_file(text):
    from kerno.shield import redactor
    return redactor.mentions_secret_file(text)


def check_bash(command, profile="standard", off=()):
    if not _needs_rules(command):
        return None
    rules = _rules()
    destructive = "destructive_guard" not in off
    secrets = "secret_guard" not in off
    visible = rules["quoted"].sub('""', command)       # `git commit -m "never run rm -rf /"` must not look like rm -rf /
    texts = [visible] + ([command] if rules["shell_payload"].search(command) else [])      # `bash -c "rm -rf /"` hides inside quotes
    for text in texts if destructive else ():
        reason = _scan(rules["deny"], text)
        if reason:
            return Verdict("deny", "Kerno shield: %s. Pick a narrower target or run it yourself outside the agent." % reason)
    if profile != "minimal" and destructive:
        for text in texts:
            reason = _scan(rules["ask"], text)
            if reason:
                return Verdict("ask", "Kerno shield: %s. Confirm to continue." % reason)
        if rules["sql_client"].search(visible) and rules["sql_drop"].search(command):      # SQL is normally quoted: scan the full text
            return Verdict("ask", "Kerno shield: SQL DROP. Confirm to continue.")
    for segment in rules["split"].split(command) if secrets else ():
        if rules["reader"].search(segment) and _mentions_secret_file(segment):
            return Verdict("deny", "Kerno shield: this command reads a secret file (.env, key, credentials). Ask the user for the specific value instead.")
    return None


def check_path(tool, path):
    if not path or not any(hint in path.lower() for hint in _PATH_HINTS) or not _mentions_secret_file(" " + path):
        return None
    name = os.path.basename(path)
    if tool == "Read":
        return Verdict("deny", "Kerno shield: %s looks like a secret file; its content would enter the model context. Ask the user for the needed value." % name)
    return Verdict("ask", "Kerno shield: %s looks like a secret file. Confirm the %s." % (name, tool.lower()))


def check_read_size(path, tool_input):
    if tool_input.get("offset") is not None or tool_input.get("limit") is not None:
        return None
    if path.lower().endswith(_NEVER_SIZE_GUARDED):
        return None
    try:
        size = os.stat(path).st_size
    except OSError:
        return None
    if size <= read_guard_bytes():
        return None
    from kerno import hookconfig                  # deny path only: the extra import costs nothing on the hot path
    cli = hookconfig.absolute_cli()
    return Verdict("deny", "Kerno shield: %d KB file; a raw Read would flood the context. Find the part you need instead: %s query --file \"%s\" \"<term>\" (matching lines with context), "
                   "%s sym <name> (where a function or class lives), or re-issue Read with offset/limit." % (size // 1024, cli, path.replace("\\", "/"), cli), avoided=size)


_CONFIG_NAMES = ("ruff.toml", ".ruff.toml", "tsconfig.json", ".pre-commit-config.yaml", ".flake8", "mypy.ini", "pyproject.toml")
_CONFIG_PREFIXES = (".eslintrc", "eslint.config.")
_PYPROJECT_TABLES = ("[tool.ruff", "[tool.mypy", "[tool.pytest")
CONFIG_REASON = "Linter/kapı ayarı değişikliği algılandı; kuralı gevşetmek yerine kaynak kodu düzeltmeyi tercih et (devam etmek için onay ver)."


def _pyproject_has_gates(path, tool_input):
    """``pyproject.toml`` only counts when it carries (or is about to carry) ruff/mypy/pytest settings; a version bump in a project without them passes."""
    chunks = [str(tool_input.get("new_string") or ""), str(tool_input.get("old_string") or ""), str(tool_input.get("content") or "")]
    try:
        if os.stat(path).st_size <= 1024 * 1024:
            with open(path, encoding="utf-8", errors="replace") as handle:
                chunks.append(handle.read())
    except OSError:
        pass
    return any(table in chunk for chunk in chunks for table in _PYPROJECT_TABLES)


def check_config(tool, path, tool_input, profile):
    """Edit/Write on a linter or quality-gate config: ``ask`` (never a charged denial). Off in ``minimal``; ``strict`` also asks for any ``pyproject.toml``."""
    if tool not in ("Edit", "Write") or profile == "minimal":
        return None
    name = os.path.basename(path.replace("\\", "/")).lower()
    if not (name in _CONFIG_NAMES or name.startswith(_CONFIG_PREFIXES)):
        return None
    if name == "pyproject.toml" and profile != "strict" and not _pyproject_has_gates(path, tool_input):
        return None
    return Verdict("ask", CONFIG_REASON)


def evaluate(tool, tool_input, profile="standard", off=()):
    """``off``: component names switched off with ``KERNO_DISABLED`` (see ``kerno.config.COMPONENTS``)."""
    if not isinstance(tool_input, dict):
        return None
    if tool in ("Bash", "PowerShell"):
        return check_bash(str(tool_input.get("command") or ""), profile, off)
    if tool in ("Read", "Edit", "Write", "NotebookEdit"):
        path = str(tool_input.get("file_path") or tool_input.get("notebook_path") or "")
        verdict = None if "secret_guard" in off else check_path(tool, path)
        if verdict:
            return verdict
        if tool == "Read" and profile != "minimal" and "read_guard" not in off:
            return check_read_size(path, tool_input)
        if "config_guard" not in off:
            return check_config(tool, path, tool_input, profile)
    return None
