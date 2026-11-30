"""``kerno audit [--target DIR] [--json]``: read-only security scan of a project and its Claude Code configuration, with a 0-100 score.

It NEVER prints a secret value: a finding names the file, the line and the key or rule only. Nothing is executed and nothing is written.
Score = 100 - 25 per CRITICAL - 10 per HIGH - 3 per WARN, counting at most ``PER_RULE_CAP`` findings of one rule and severity, floor 0.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional

from kerno import installer, project
from kerno.shield import redactor

WEIGHTS = {"CRITICAL": 25, "HIGH": 10, "WARN": 3}
PER_RULE_CAP = 3
MAX_JSON_BYTES = 1024 * 1024
_ORDER = ("CRITICAL", "HIGH", "WARN")
_BROAD_ALLOW = ("*", "Bash", "Bash(*)", "Bash(*:*)", "Bash(:*)", "PowerShell", "PowerShell(*)", "Write", "Write(*)", "Edit(*)")
_SECRET_KEY = re.compile(r"api[_\-]?key|token|secret|passw(?:or)?d|passwd|authorization|credential|private[_\-]?key", re.IGNORECASE)
_REFERENCE = re.compile(r"^\s*(?:Bearer\s+|Basic\s+)?(?:\$\{?[A-Za-z_]\w*(?::-[^}]*)?\}?|\$\{input:[^}]+\})\s*$")
_PLACEHOLDER = re.compile(r"^(?:<.*>|\.\.\.|x{4,}|\*{3,}|your[_\- ].*|changeme.*|example.*)$", re.IGNORECASE)
_PATH_VALUE = re.compile(r"^(?:[A-Za-z]:[\\/]|/|~|\./)")
_HASH_VALUE = re.compile(r"^(?:\$2[abxy]?\$\d{2}\$[./A-Za-z0-9]{53}|\$argon2(?:id|i|d)\$.{20,}|(?:pbkdf2[_:]\w+|scrypt)[:$].{20,})")
_HASH_PAIR = re.compile(r""""[^"]*(?:(?:pass|pwd|pin)[^"]*(?:hash|digest|sha)|hash[^"]*(?:pass|pwd|pin))[^"]*"\s*:\s*"[0-9a-fA-F]{32,}\"""", re.IGNORECASE)
_SCRIPT_TOKEN = re.compile(r"""(?<![^\s"'=;&|(])([\w.\-]+(?:[/\\][\w.\-]+)*\.(?:sh|py|js|mjs|cjs|ps1|bat|cmd|ts))(?![\w])""")
_INJECTION = re.compile(r"\$\(|`|\beval\b|(?:curl|wget|irm|iwr)\b[^|]*\|\s*(?:ba|z|da)?sh\b|\biex\b|\$CLAUDE_(?:TOOL_INPUT|FILE_PATHS?|TOOL_OUTPUT|USER_PROMPT)", re.IGNORECASE)


class Finding:
    __slots__ = ("severity", "rule", "file", "line", "message")

    def __init__(self, severity: str, rule: str, file: str, line: int, message: str):
        self.severity, self.rule, self.file, self.line, self.message = severity, rule, file, line, message

    def as_dict(self) -> dict:
        return {"severity": self.severity, "rule": self.rule, "file": self.file, "line": self.line, "message": self.message}


def _read(path: Path, limit: int = MAX_JSON_BYTES) -> Optional[str]:
    try:
        if path.stat().st_size > limit:
            return None
        return path.read_bytes().decode("utf-8-sig", errors="replace")
    except OSError:
        return None


def _line_of(text: str, needle: str) -> int:
    index = text.find(needle)
    return text.count("\n", 0, index) + 1 if index >= 0 else 0


def _settings_files(target: Path, home: Path) -> List[Path]:
    found, seen = [], set()
    for base in (target, home):
        for name in ("settings.json", "settings.local.json"):
            path = base / ".claude" / name
            if path.is_file() and str(path.resolve()) not in seen:
                seen.add(str(path.resolve()))
                found.append(path)
    return found


def check_settings(target: Path, home: Path) -> List[Finding]:
    out: List[Finding] = []
    for path in _settings_files(target, home):
        name, text = str(path), _read(path, 5 * MAX_JSON_BYTES) or ""
        try:
            data = json.loads(text or "{}")
            if not isinstance(data, dict):
                raise ValueError("root is not an object")
        except ValueError:
            out.append(Finding("HIGH", "settings-unreadable", name, 0, "settings file is not valid JSON: its protections may not be loaded"))
            continue
        permissions = data.get("permissions") if isinstance(data.get("permissions"), dict) else {}
        if permissions.get("defaultMode") == "bypassPermissions":
            out.append(Finding("CRITICAL", "bypass-permissions", name, _line_of(text, "bypassPermissions"), "permissions.defaultMode = bypassPermissions is stored permanently"))
        if data.get("skipDangerousModePermissionPrompt") is True:
            out.append(Finding("WARN", "skip-danger-prompt", name, _line_of(text, "skipDangerousModePermissionPrompt"), "the warning before bypass mode is switched off"))
        for rule in permissions.get("allow") or []:
            if isinstance(rule, str) and rule.strip() in _BROAD_ALLOW:
                out.append(Finding("HIGH", "broad-allow", name, _line_of(text, json.dumps(rule)), "permissions.allow contains the unrestricted rule %s" % rule.strip()))
        hooks = data.get("hooks") if isinstance(data.get("hooks"), dict) else {}
        for event, groups in hooks.items():
            for group in groups if isinstance(groups, list) else []:
                for handler in (group.get("hooks") or []) if isinstance(group, dict) else []:
                    if isinstance(handler, dict) and not installer.is_kerno(handler):
                        out.extend(_check_hook(name, text, event, str(handler.get("command", ""))))
        for conflict in installer.detect_conflicts(data):
            out.append(Finding("WARN", "legacy-hook", name, 0, "%s hook also runs %s: double work next to Kerno" % (conflict["event"], conflict["token"])))
    return out


def _check_hook(name: str, text: str, event: str, command: str) -> List[Finding]:
    out: List[Finding] = []
    if not command:
        return out
    line = _line_of(text, json.dumps(command)[:40])
    for token in _SCRIPT_TOKEN.findall(command):
        has_dir = "/" in token or "\\" in token
        if has_dir and not re.match(r"[A-Za-z]:", token):
            out.append(Finding("HIGH", "hook-relative-path", name, line, "%s hook runs a relative script path (%s): it changes with the working directory" % (event, token[:60])))
            break
        if token.endswith(".sh") and not has_dir:
            out.append(Finding("HIGH", "hook-bare-sh", name, line, "%s hook runs a bare .sh script resolved from the working directory or PATH" % event))
            break
    if _INJECTION.search(command):
        out.append(Finding("HIGH", "hook-injection", name, line, "%s hook command expands or pipes dynamic input into a shell" % event))
    if redactor.contains_secret(command):
        out.append(Finding("CRITICAL", "hook-inline-secret", name, line, "%s hook command carries a secret on its command line" % event))
    return out


def _tracked(root: Path) -> Optional[List[str]]:
    if not project._find_git(str(root)):
        return None
    out = project.git(["--no-optional-locks", "ls-files", "-z"], str(root), timeout=30.0)
    return None if out is None else [n for n in out.split("\0") if n]


def check_tracked(root: Path, tracked: List[str]) -> List[Finding]:
    out: List[Finding] = []
    for name in tracked:
        base = os.path.basename(name).lower()
        sample = bool(re.search(r"(?:\.(?:example|sample|template)$)|(?:^|/)(?:tests?|fixtures?|examples?)/", name.lower()))
        env_like = base == ".env" or (base.startswith(".env.") and not base.endswith((".example", ".sample", ".template")))
        key_like = base.endswith((".pem", ".p12", ".pfx", ".key")) or (base.startswith(("id_rsa", "id_ed25519")) and not base.endswith(".pub"))
        if env_like or key_like or base.startswith("bootstrap_admin_password"):
            out.append(Finding("HIGH" if sample else "CRITICAL", "tracked-secret-file", name, 0, "secret-looking file is tracked by git"))
            continue
        if base.endswith(".json"):
            for number, row in enumerate((_read(root / name) or "").splitlines(), 1):
                if _HASH_PAIR.search(row) or any(_HASH_VALUE.match(v) for v in re.findall(r'"([^"\\]{20,300})"', row)):
                    out.append(Finding("WARN" if sample else "HIGH", "tracked-password-hash", name, number, "a password/PIN hash is tracked in a JSON file"))
                    break
    return out


def _pattern_regex(pattern: str):
    """One .dockerignore pattern as a regex: ``*`` and ``?`` stay inside a path segment, ``**/`` spans any depth (also zero)."""
    out, index = [], 0
    while index < len(pattern):
        if pattern.startswith("**/", index):
            out.append("(?:.*/)?")
            index += 3
        elif pattern.startswith("**", index):
            out.append(".*")
            index += 2
        else:
            ch = pattern[index]
            out.append("[^/]*" if ch == "*" else "[^/]" if ch == "?" else re.escape(ch))
            index += 1
    try:
        return re.compile("".join(out) + r"\Z")
    except re.error:
        return None


def _ignored_by(patterns: List[str], rel: str) -> bool:
    """Later lines win, ``!`` re-includes, a pattern that matches a directory covers its content."""
    verdict = False
    parts = rel.split("/")
    prefixes = ["/".join(parts[:i]) for i in range(1, len(parts) + 1)]
    for raw in patterns:
        negate = raw.startswith("!")
        compiled = _pattern_regex(raw.lstrip("!").strip().rstrip("/").lstrip("/"))
        if compiled is not None and compiled.pattern != r"\Z" and any(compiled.match(prefix) for prefix in prefixes):
            verdict = not negate
    return verdict


def _folders(root: Path, depth: int = 2) -> List[Path]:
    found = level = [root]
    for _ in range(depth):
        following = []
        for folder in level:
            try:
                following += [p for p in sorted(folder.iterdir()) if p.is_dir() and not p.name.startswith(".") and p.name not in ("node_modules", "venv", "__pycache__")]
            except OSError:
                continue
        level, found = following, found + following
    return found


def _copy_sources(text: str) -> List[str]:
    """Sources of ``COPY`` / ``ADD`` that come from the build context (not from another stage, not a URL)."""
    out = []
    for line in text.replace("\\\n", " ").splitlines():
        words = line.split()
        if len(words) < 3 or words[0].upper() not in ("COPY", "ADD") or any(w.startswith("--from") for w in words):
            continue
        args = [w.strip('[]",') for w in words[1:] if not w.startswith("--")]
        out += [a for a in args[:-1] if a and "://" not in a and "$" not in a]
    return out


def _build_layouts(root: Path, folder: Path, sources: List[str]):
    """Possible (context directory, directories whose content reaches the image) pairs. The context is read off the COPY sources; if they fit
    both the Dockerfile's folder and the repository root (or neither), both are returned."""
    def clean(source):
        return source.replace("\\", "/").lstrip("/").split("*", 1)[0].rstrip("/") or "."

    names = [clean(s) for s in sources]
    in_folder = sum(1 for n in names if (folder / n).exists())
    in_root = sum(1 for n in names if (root / n).exists())
    contexts = [folder] if folder == root or in_folder > in_root else [root] if in_root > in_folder else [folder, root]
    layouts = []
    for context in contexts:
        home = os.path.relpath(folder, context).replace("\\", "/")
        copied = {"" if home == "." else home + "/"}
        copied |= {n + "/" for n in names if n != "." and (context / n).is_dir()}
        if "." in names:
            copied.add("")
        layouts.append((context, sorted(copied)))
    return layouts


def _present(folder: Path, test) -> bool:
    for count, (current, dirs, files) in enumerate(os.walk(folder)):
        dirs[:] = [d for d in dirs if d not in (".git", "node_modules", "venv", ".venv", "__pycache__")]
        if any(test(os.path.relpath(os.path.join(current, name), folder).replace("\\", "/")) for name in files):
            return True
        if count > 400:
            return False
    return False


def _required_probes(folder: Path) -> List[tuple]:
    """(label, sample path relative to a copied directory) that the ignore file has to exclude."""
    probes = [(".env", ".env")]
    if _present(folder, lambda rel: rel.endswith((".sqlite", ".sqlite3", ".db")) or ".sqlite" in rel):
        probes.append(("*.sqlite*", "x.sqlite"))
    data = folder / "data"
    if data.is_dir() and any(f.suffix == ".json" for f in data.iterdir()):
        probes.append(("data/*.json", "data/example.json"))
    return probes


def _gaps(ignore: Path, directories: List[str], probes: List[tuple]) -> List[str]:
    patterns = [ln.strip() for ln in (_read(ignore) or "").splitlines() if ln.strip() and not ln.strip().startswith("#")]
    return [label for label, sample in probes if any(not _ignored_by(patterns, directory + sample) for directory in directories)]


def check_docker(root: Path) -> List[Finding]:
    """BuildKit rules: ``<Dockerfile>.dockerignore`` next to the Dockerfile wins and is judged alone; otherwise the ``.dockerignore`` at the root of the
    build context (the Dockerfile's folder or the repository root) applies. A file that does not exclude the secrets that would be copied is a gap."""
    out: List[Finding] = []
    for folder in _folders(root):
        dockerfile = folder / "Dockerfile"
        if not dockerfile.is_file():
            continue
        rel = os.path.relpath(dockerfile, root).replace("\\", "/")
        layouts = _build_layouts(root, folder, _copy_sources(_read(dockerfile) or ""))
        probes = _required_probes(folder)
        specific = folder / "Dockerfile.dockerignore"
        candidates = [(specific, dirs) for _context, dirs in layouts] if specific.is_file() else [
            (context / ".dockerignore", dirs) for context, dirs in layouts if (context / ".dockerignore").is_file()]
        if not candidates:
            out.append(Finding("HIGH", "no-dockerignore", rel, 0, "no Dockerfile.dockerignore or .dockerignore applies: .env and data files can be copied into the image"))
            continue
        judged = [(_gaps(path, dirs, probes), path) for path, dirs in candidates]
        missing, path = min(judged, key=lambda item: len(item[0]))
        if missing:
            out.append(Finding("HIGH", "dockerignore-gap", os.path.relpath(path, root).replace("\\", "/"), 0,
                               "does not exclude %s from everything %s copies" % (" and ".join(missing), rel)))
    return out


def _walk_mcp(node, found: list) -> None:
    """Every ``mcpServers`` object anywhere in a document (``~/.claude.json`` keeps them per project too)."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "mcpServers" and isinstance(value, dict):
                found.extend(value.items())
            else:
                _walk_mcp(value, found)
    elif isinstance(node, list):
        for item in node:
            _walk_mcp(item, found)


def mcp_files(target: Path, home: Path) -> List[Path]:
    candidates = [target / ".mcp.json", target / ".cursor" / "mcp.json", target / ".vscode" / "mcp.json", home / ".claude.json", home / ".claude" / ".mcp.json"]
    candidates += _settings_files(target, home)
    return [p for p in candidates if p.is_file()]


def _plaintext_secret(key: str, value) -> bool:
    if not isinstance(value, str) or _REFERENCE.match(value):
        return False
    stripped = value.strip()
    if len(stripped) >= 8 and _SECRET_KEY.search(key) and not _PLACEHOLDER.match(stripped) and not _PATH_VALUE.match(stripped):
        return True
    return redactor.contains_secret(value) and "$" not in value


def check_mcp(target: Path, home: Path) -> List[Finding]:
    out: List[Finding] = []
    for path in mcp_files(target, home):
        text = _read(path, 20 * MAX_JSON_BYTES) or ""
        try:
            data = json.loads(text or "{}")
        except ValueError:
            continue
        servers: list = []
        _walk_mcp(data, servers)
        reported = set()
        for server, spec in servers:
            if not isinstance(spec, dict):
                continue
            label = str(server)[:40]
            for section in ("env", "headers"):
                for key, value in (spec.get(section) or {}).items() if isinstance(spec.get(section), dict) else []:
                    if key not in reported and _plaintext_secret(str(key), value):
                        reported.add(key)
                        out.append(Finding("CRITICAL", "mcp-plaintext-key", str(path), _line_of(text, json.dumps(key)),
                                           "MCP server %r stores a plaintext value for key %s (value not shown)" % (label, str(key)[:60])))
            inline = " ".join(str(a) for a in spec.get("args") or []) + " " + str(spec.get("url") or "")
            if redactor.contains_secret(inline) and "$" not in inline:
                out.append(Finding("CRITICAL", "mcp-inline-secret", str(path), _line_of(text, json.dumps(str(server))), "MCP server %r passes a secret in args/url (value not shown)" % label))
    return out


def score(findings: List[Finding]) -> int:
    counts: Dict[tuple, int] = {}
    total = 100
    for item in findings:
        key = (item.severity, item.rule)
        counts[key] = counts.get(key, 0) + 1
        if counts[key] <= PER_RULE_CAP:
            total -= WEIGHTS[item.severity]
    return max(0, total)


def run(target: Optional[str] = None, home: Optional[str] = None) -> Dict:
    root = Path(target).expanduser() if target else Path.cwd()
    if not root.is_dir():
        raise ValueError("%s is not a directory" % root)
    home_dir = Path(home) if home else Path.home()
    findings = check_settings(root, home_dir) + check_mcp(root, home_dir) + check_docker(root)
    notes = []
    tracked = _tracked(root)
    if tracked is None:
        notes.append("not a git repository (or git failed): tracked-file checks were skipped")
    else:
        findings += check_tracked(root, tracked)
    findings.sort(key=lambda f: (_ORDER.index(f.severity), f.rule, f.file, f.line))
    try:
        from kerno.llm import policy
        notes.append("external LLM for this repository: " + policy.label(str(root)))
    except Exception as exc:
        notes.append("external LLM policy unknown (%s)" % type(exc).__name__)
    return {"target": str(root), "score": score(findings), "counts": {s: sum(1 for f in findings if f.severity == s) for s in _ORDER},
            "findings": [f.as_dict() for f in findings], "notes": notes}


def render(report: Dict, limit: int = 30) -> str:
    c = report["counts"]
    lines = ["kerno audit | %s" % report["target"], "SECURITY SCORE: %d/100   (CRITICAL %d, HIGH %d, WARN %d)" % (report["score"], c["CRITICAL"], c["HIGH"], c["WARN"])]
    for item in report["findings"][:limit]:
        where = item["file"] + (":%d" % item["line"] if item["line"] else "")
        lines.append("  %-8s %-22s %s  %s" % (item["severity"], item["rule"], where, item["message"]))
    if len(report["findings"]) > limit:
        lines.append("  (+%d more; use --json for the full list)" % (len(report["findings"]) - limit))
    if not report["findings"]:
        lines.append("  no findings")
    lines += ["note: " + n for n in report["notes"]]
    return "\n".join(lines)


def main(argv) -> int:
    import argparse
    from kerno import platform_io
    platform_io.setup_utf8()
    parser = argparse.ArgumentParser(prog="kerno audit", description="read-only security audit (never prints secret values)")
    parser.add_argument("--target", default=None)
    parser.add_argument("--json", action="store_true")
    ns = parser.parse_args(argv)
    try:
        report = run(ns.target)
    except (ValueError, OSError) as exc:
        print("kerno audit: %s" % exc, file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2, ensure_ascii=False) if ns.json else render(report))
    return 1 if report["counts"]["CRITICAL"] else 0
