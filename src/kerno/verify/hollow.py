"""Hollow code and fake tests, found with ``ast`` only (nothing is executed). Four tricks, each a FAIL:

1. a broad ``except`` whose body only passes;
2. a test that checks nothing: no assertion at all (directly or through a helper of the same file), or only constant assertions like ``assert True``;
3. a live function whose body is only ``raise NotImplementedError`` (abstract and protocol methods excepted), or that still carries the all-capitals stub marker;
4. a test silenced by ``skip`` / ``xfail`` without a reason.

A line containing ``kerno: ignore`` is left alone (say why in the same comment).
"""

from __future__ import annotations

import ast
import os
from typing import Dict, List

from kerno.verify import scanner

_ASSERT_CALLS = ("raises", "warns", "fail", "deprecated_call", "approx")
_HELPER_PREFIXES = ("assert", "check", "expect", "verify", "_assert", "_check")


def is_test_file(rel: str) -> bool:
    low = "/" + rel.lower()
    base = low.rsplit("/", 1)[-1]
    return base.startswith("test_") or base.endswith("_test.py") or "/tests/" in low or "/test/" in low


def _name(node) -> str:
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else ""


def _constant_only(node) -> bool:
    """``assert True``, ``assert 1``, ``self.assertTrue(True)``, ``self.assertEqual(1, 1)``."""
    if isinstance(node, ast.Assert):
        return isinstance(node.test, ast.Constant)
    return bool(node.args) and all(isinstance(a, ast.Constant) for a in node.args)


def _own_assertions(function) -> int:
    found = 0
    for node in ast.walk(function):
        if isinstance(node, ast.Assert):
            found += 0 if _constant_only(node) else 1
        elif isinstance(node, ast.Raise):
            found += 1
        elif isinstance(node, ast.Call):
            name = _name(node.func)
            if (name.startswith("assert") and not _constant_only(node)) or name in _ASSERT_CALLS or (name.startswith(_HELPER_PREFIXES) and not name.startswith("assert")):
                found += 1
    return found


def _checking_functions(tree) -> set:
    """Names of functions in this file that assert, directly or through each other: a test may delegate its checks to them."""
    functions = {n.name: n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    good = {name for name, fn in functions.items() if not name.startswith("test") and _own_assertions(fn)}
    while True:
        more = {name for name, fn in functions.items() if name not in good and not name.startswith("test")
                and any(isinstance(c, ast.Call) and _name(c.func) in good for c in ast.walk(fn))}
        if not more:
            return good
        good |= more


def _decorator_names(node) -> List[tuple]:
    out = []
    for decorator in node.decorator_list:
        call = decorator if isinstance(decorator, ast.Call) else None
        target = call.func if call else decorator
        out.append((_name(target), call))
    return out


def _silenced_without_reason(node) -> str:
    for name, call in _decorator_names(node):
        if name in ("skip", "xfail", "expectedFailure"):
            reason = call and (any(isinstance(a, ast.Constant) and str(a.value).strip() for a in call.args) or any(k.arg == "reason" for k in call.keywords))
            if not reason:
                return name
    return ""


def scan_source(rel: str, text: str) -> List[scanner.Finding]:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return []                                      # the security phase already reports files that do not parse
    lines = text.splitlines()
    found: List[scanner.Finding] = []

    def report(node, rule: str, message: str) -> None:
        line = getattr(node, "lineno", 1)
        if not scanner._ignored(lines, line):
            found.append(scanner.Finding("FAIL", rel, line, rule, message))

    testing = is_test_file(rel)
    helpers = _checking_functions(tree) if testing else set()
    protocol = {id(f) for c in ast.walk(tree) if isinstance(c, ast.ClassDef) and any(_name(b) in ("Protocol", "ABC") for b in c.bases) for f in c.body}
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler) and scanner._broad(node) and scanner._is_pass_only(node):
            report(node, "swallowed-error", "broad except with only 'pass'")
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and testing:
            silenced = _silenced_without_reason(node)
            if silenced:
                report(node, "silenced-test", "%s without a reason" % silenced)
        if isinstance(node, ast.Call) and testing and _name(node.func) in ("skip", "skipTest", "xfail") and not node.args and not node.keywords:
            report(node, "silenced-test", "%s() without a reason" % _name(node.func))
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if testing and node.name.startswith("test"):
            delegated = any(isinstance(c, ast.Call) and _name(c.func) in helpers for c in ast.walk(node))
            skips = any(isinstance(c, ast.Call) and _name(c.func) in ("skipTest", "skip") for c in ast.walk(node))
            if not _own_assertions(node) and not delegated and not skips:
                report(node, "fake-test", "%s checks nothing (no meaningful assertion)" % node.name)
        elif not testing:
            body = [s for s in node.body if not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant) and isinstance(s.value.value, str))]
            abstract = id(node) in protocol or any(n.startswith("abstract") for n, _c in _decorator_names(node))
            if len(body) == 1 and isinstance(body[0], ast.Raise) and body[0].exc is not None and not abstract:
                raised = body[0].exc.func if isinstance(body[0].exc, ast.Call) else body[0].exc
                if _name(raised) == "NotImplementedError":
                    report(node, "stub-body", "%s() only raises NotImplementedError" % node.name)
    for number, line in enumerate(lines, 1):
        marker = "TODO_" + "STUB"
        if not testing and marker in line and "kerno: ignore" not in line:
            found.append(scanner.Finding("FAIL", rel, number, "stub-body", marker + " left in live code"))
    return found


def scan_files(root: str, files: List[str]) -> List[scanner.Finding]:
    found: List[scanner.Finding] = []
    for rel in files:
        if not rel.endswith(".py"):
            continue
        text = scanner._read_text(os.path.join(root, rel), scanner.AST_MAX_BYTES)
        if text is not None:
            found += scan_source(rel.replace("\\", "/"), text)
    return found


def all_python(root: str, scope: str = ".") -> List[str]:
    return [os.path.relpath(p, root).replace("\\", "/") for p in scanner.iter_files(root, scope) if p.endswith(".py")]


def summarize(findings: List[scanner.Finding]) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for item in findings:
        counts[item.rule] = counts.get(item.rule, 0) + 1
    return counts
