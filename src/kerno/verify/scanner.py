"""Phase 4: zero-RCE security and hygiene scanner. Pure stdlib; it NEVER imports, executes or evaluates the code it reads (``ast.parse`` only).

FAIL rules (Python, via the AST): bare ``except:`` / ``except Exception:`` / ``except BaseException:`` whose body is only ``pass``; calls to ``eval``/``exec``;
``pickle.load(s)``; ``subprocess.*(..., shell=True)``; files that do not even parse. FAIL for text files: raw secret shapes (``sk-``, ``ghp_``, ``AKIA``,
private-key headers, assigned ``BOOTSTRAP_ADMIN_PASSWORD`` values) and tracked/staged secret-looking files (``.env``, ``*.pem``, ``*.key``, ``*.sqlite``).
WARN: ``innerHTML =`` in HTML/JS (visible, never breaking).
A line containing ``kerno: ignore`` is skipped (use it with a reason, e.g. an explicit ``--shell`` flag).
"""

from __future__ import annotations

import ast
import os
from typing import Iterator, List, Optional

from kerno import project

SKIP_DIRS = frozenset({".git", "node_modules", "__pycache__", ".venv", "venv", ".tox", ".mypy_cache", ".ruff_cache", ".pytest_cache", "dist", "build",
                       ".kerno", ".idea", ".vscode", "target", ".eggs"})
AST_MAX_BYTES = 256 * 1024
TEXT_MAX_BYTES = 1024 * 1024
WEB_EXT = (".html", ".htm", ".js", ".jsx", ".ts", ".tsx", ".vue", ".mjs")
SECRET_FILE_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".sqlite", ".sqlite3", ".db")
SUBPROCESS_FUNCS = frozenset({"run", "Popen", "call", "check_call", "check_output", "getoutput", "getstatusoutput"})
IGNORE_MARK = "kerno: ignore"


class Finding:
    __slots__ = ("level", "file", "line", "rule", "message")

    def __init__(self, level: str, file: str, line: int, rule: str, message: str):
        self.level, self.file, self.line, self.rule, self.message = level, file, line, rule, message

    def as_dict(self) -> dict:
        return {"level": self.level, "file": self.file, "line": self.line, "rule": self.rule, "message": self.message}

    def __str__(self) -> str:
        return "%s %s:%d %s: %s" % (self.level, self.file, self.line, self.rule, self.message)


def iter_files(root: str, scope: str) -> Iterator[str]:
    base = scope if os.path.isabs(scope) else os.path.join(root, scope)
    if os.path.isfile(base):
        yield base
        return
    for current, dirs, files in os.walk(base):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not (d == "worktrees" and os.path.basename(current) == ".claude"))     # Claude Code's own worktrees are other checkouts
        for name in sorted(files):
            yield os.path.join(current, name)


def _read_text(path: str, limit: int) -> Optional[str]:
    try:
        if os.path.getsize(path) > limit:
            return None
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        return None
    if b"\x00" in data[:2048]:
        return None                       # binary
    return data.decode("utf-8", errors="replace")


def _ignored(lines: List[str], number: int) -> bool:
    return 0 < number <= len(lines) and IGNORE_MARK in lines[number - 1]


def _is_pass_only(handler: ast.ExceptHandler) -> bool:
    return all(isinstance(stmt, ast.Pass) for stmt in handler.body)


def _broad(handler: ast.ExceptHandler) -> bool:
    node = handler.type
    return node is None or (isinstance(node, ast.Name) and node.id in ("Exception", "BaseException"))


def scan_python(rel: str, text: str) -> List[Finding]:
    found: List[Finding] = []
    lines = text.splitlines()
    try:
        tree = ast.parse(text)
    except SyntaxError as exc:
        return [Finding("FAIL", rel, exc.lineno or 1, "syntax-error", "file does not parse: %s" % exc.msg)]
    except (ValueError, RecursionError, MemoryError) as exc:
        return [Finding("WARN", rel, 1, "unparseable", "could not analyze (%s)" % type(exc).__name__)]
    for node in ast.walk(tree):
        line = getattr(node, "lineno", 1)
        if _ignored(lines, line):
            continue
        if isinstance(node, ast.ExceptHandler) and _broad(node) and _is_pass_only(node):
            found.append(Finding("FAIL", rel, line, "except-pass", "swallowed error: broad except with only 'pass'"))
        elif isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id in ("eval", "exec"):
                found.append(Finding("FAIL", rel, line, "eval-exec", "%s() runs arbitrary code" % func.id))
            elif isinstance(func, ast.Attribute) and func.attr in ("load", "loads") and isinstance(func.value, ast.Name) and func.value.id in ("pickle", "cPickle", "_pickle"):
                found.append(Finding("FAIL", rel, line, "pickle-load", "pickle.%s() can execute code from untrusted data" % func.attr))
            name = func.attr if isinstance(func, ast.Attribute) else (func.id if isinstance(func, ast.Name) else "")
            owner = func.value.id if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) else ""
            if name in SUBPROCESS_FUNCS and (owner == "subprocess" or isinstance(func, ast.Name)):
                for keyword in node.keywords:
                    if keyword.arg == "shell" and isinstance(keyword.value, ast.Constant) and keyword.value.value is True:
                        found.append(Finding("FAIL", rel, line, "shell-true", "subprocess with shell=True invites command injection"))
                if (owner == "subprocess" and name in ("run", "call", "check_call", "check_output")
                        and not any(k.arg in ("timeout", None) for k in node.keywords)):          # **kwargs (arg None) may carry a timeout: do not guess
                    found.append(Finding("WARN", rel, line, "subprocess-no-timeout", "subprocess.%s() without timeout= can hang forever" % name))
    return found


_SECRET_RULES = None


def _secret_rules():
    global _SECRET_RULES
    if _SECRET_RULES is None:
        import re
        _SECRET_RULES = (
            ("secret-sk", re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}")),
            ("secret-github", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}")),
            ("secret-aws", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
            ("secret-private-key", re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----")),
            ("secret-bootstrap-password", re.compile(r"BOOTSTRAP_ADMIN_PASSWORD\s*[=:]\s*\S+")),
            ("innerhtml", re.compile(r"\.innerHTML\s*\+?=")),
            ("idor-route", re.compile(r"""['"]/(?:c|item)/<int:\w+>""")),
        )
    return _SECRET_RULES


def scan_text(rel: str, text: str) -> List[Finding]:
    found: List[Finding] = []
    lines = text.splitlines()
    web = rel.lower().endswith(WEB_EXT)
    for number, line in enumerate(lines, 1):
        if IGNORE_MARK in line or len(line) > 4000:
            continue
        for rule, pattern in _secret_rules():
            if rule == "innerhtml":
                if web and pattern.search(line):
                    found.append(Finding("WARN", rel, number, rule, "innerHTML assignment: sanitize or use textContent"))
            elif rule == "idor-route":
                if rel.lower().endswith(".py") and pattern.search(line):
                    found.append(Finding("WARN", rel, number, rule, "numeric id in a public route is guessable (IDOR): use an unguessable token and check ownership"))
            elif pattern.search(line):
                found.append(Finding("FAIL", rel, number, rule, "looks like a raw secret; remove it and rotate it"))
    return found


def _secret_file_names(root: str, scope_rel: str) -> List[Finding]:
    """Tracked or staged files that look like secrets (``git ls-files`` lists the index: tracked + staged)."""
    out = project.git(["ls-files"], root, timeout=5.0)
    found: List[Finding] = []
    for name in (out or "").splitlines():
        base = os.path.basename(name).lower()
        if scope_rel not in ("", ".") and not name.replace("\\", "/").startswith(scope_rel.rstrip("/") + "/") and name != scope_rel:
            continue
        env_like = base == ".env" or (base.startswith(".env.") and not base.endswith((".example", ".sample", ".template")))
        if env_like or base.endswith(SECRET_FILE_SUFFIXES) or base.startswith(("id_rsa", "id_ed25519", "bootstrap_admin_password")):
            found.append(Finding("FAIL", name, 1, "tracked-secret-file", "a secret-looking file is tracked or staged in git"))
    return found


def scan_file(root: str, path: str) -> List[Finding]:
    rel = os.path.relpath(path, root).replace("\\", "/")
    if path.endswith(".py"):
        text = _read_text(path, AST_MAX_BYTES)
        if text is None:
            if os.path.exists(path) and os.path.getsize(path) > AST_MAX_BYTES:
                return [Finding("WARN", rel, 1, "too-large", "python file over 256 KB was not analyzed")]
            return []
        return scan_python(rel, text) + [f for f in scan_text(rel, text) if f.rule.startswith("secret")]
    text = _read_text(path, TEXT_MAX_BYTES)
    return scan_text(rel, text) if text is not None else []


def scan_changed(root: str, files: List[str]) -> List[Finding]:
    """Same rules as ``scan`` but only for the repository-relative ``files``."""
    findings: List[Finding] = []
    for name in files:
        findings.extend(scan_file(root, os.path.join(root, name)))
    wanted = set(files)
    findings.extend(f for f in _secret_file_names(root, ".") if f.file in wanted)
    return findings


def scan(root: str, scope: str = ".") -> List[Finding]:
    findings: List[Finding] = []
    for path in iter_files(root, scope):
        findings.extend(scan_file(root, path))
    scope_rel = "." if scope in (".", "") else os.path.relpath(scope if os.path.isabs(scope) else os.path.join(root, scope), root).replace("\\", "/")
    findings.extend(_secret_file_names(root, scope_rel))
    return findings
