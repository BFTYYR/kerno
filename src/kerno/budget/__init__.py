"""``kerno budget [--target DIR] [--window 200000|1000000] [--json]``: what a new chat pays before the first message. Read-only.

``bytes`` is the size on disk; ``boot`` is the part loaded at session start. Memory files and rules load whole; slash commands and skills put only
their name and description in context, as do agents. Tokens are bytes/4, an ESTIMATE. MCP tool schemas cannot be measured from configuration: servers are
only named and counted, from ``.mcp.json``, ``~/.claude.json`` and settings files; every string VALUE is discarded while parsing (no env, token or key is kept).
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional

from kerno import audit, project

WINDOWS = (200_000, 1_000_000)
WARN_SHARE = 0.10
_FRONT = re.compile(r"\A---\r?\n(.*?)\r?\n---", re.DOTALL)


def tokens(size: int) -> int:
    return (size + 3) // 4


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _description_bytes(path: Path) -> int:
    """Name + front-matter description: what a command or skill costs before it is used."""
    try:
        text = path.read_bytes()[:8000].decode("utf-8-sig", errors="replace")
    except OSError:
        return 0
    match = _FRONT.match(text)
    described = " ".join(ln for ln in match.group(1).splitlines() if ln.startswith(("description:", "name:"))) if match else ""
    if "description:" not in described:
        described += next((ln for ln in text.splitlines() if ln.strip() and not ln.startswith(("---", "<!--"))), "")[:100]
    return len(path.stem.encode("utf-8")) + len(described.encode("utf-8"))


def _group(label: str, paths: List[Path], lazy: bool = False) -> Dict:
    size = sum(_size(p) for p in paths)
    boot = sum(_description_bytes(p) for p in paths) if lazy else size
    return {"item": label, "files": len(paths), "bytes": size, "boot_bytes": boot, "boot_tokens": tokens(boot),
            "largest": [str(p) for p in sorted(paths, key=_size, reverse=True)[:3]]}


def _md(folder: Path, pattern: str = "**/*.md") -> List[Path]:
    return sorted(p for p in folder.glob(pattern) if p.is_file()) if folder.is_dir() else []


def _files(*paths: Path) -> List[Path]:
    return [p for p in paths if p.is_file()]


def _names_only(pairs):
    """``json`` object hook: keep keys and structure, drop every value that is not a container."""
    return {key: value if isinstance(value, dict) else None for key, value in pairs}


def _mcp_servers(root: Path, home: Path) -> List[str]:
    names = set()
    real = os.path.normcase(os.path.realpath(root))
    for path in audit.mcp_files(root, home):
        try:
            data = json.loads(path.read_bytes().decode("utf-8-sig", errors="replace") or "{}", object_pairs_hook=_names_only)
        except (ValueError, OSError):
            continue
        if not isinstance(data, dict):
            continue
        projects = data.get("projects") or {}
        scopes = [data] + [v for k, v in projects.items() if isinstance(v, dict) and os.path.normcase(os.path.realpath(k)) == real]
        for scope in scopes:
            if isinstance(scope.get("mcpServers"), dict):
                names.update(str(name)[:60] for name in scope["mcpServers"])
    return sorted(names)


def _is_kerno_command(path: Path) -> bool:
    try:
        return path.name.startswith("kerno-") and b"kerno-managed" in path.read_bytes()[:600]
    except OSError:
        return False


def _commands(folder: Path):
    """(Kerno's own, everyone else's) command files."""
    files = _md(folder)
    mine = [p for p in files if _is_kerno_command(p)]
    return mine, [p for p in files if p not in mine]


def _capsule_text(root: Path) -> str:
    from kerno import hookconfig
    from kerno.hooks import lifecycle
    return lifecycle.build_start_text(project.resolve(str(root)), "startup", hookconfig.cli_prefix())


def run(target: Optional[str] = None, window: int = 200_000, home: Optional[str] = None) -> Dict:
    root = Path(target).expanduser() if target else Path.cwd()
    if not root.is_dir():
        raise ValueError("%s is not a directory" % root)
    home_dir = Path(home) if home else Path.home()
    claude, user = root / ".claude", home_dir / ".claude"
    same = os.path.normcase(os.path.realpath(root)) == os.path.normcase(os.path.realpath(home_dir))
    slug = re.sub(r"[^A-Za-z0-9]", "-", os.path.abspath(root))
    project_kerno, project_other = ([], []) if same else _commands(claude / "commands")
    user_kerno, user_other = _commands(user / "commands")
    rows = [
        _group("project CLAUDE.md", _files(root / "CLAUDE.md", root / "CLAUDE.local.md", claude / "CLAUDE.md")),
        _group("user CLAUDE.md", [] if same else _files(user / "CLAUDE.md")),
        _group("auto memory index", _files(user / "projects" / slug / "memory" / "MEMORY.md")),
        _group("project .claude/rules", [] if same else _md(claude / "rules")),
        _group("user ~/.claude/rules", _md(user / "rules")),
        _group("project commands", project_other, lazy=True),
        _group("project commands (Kerno)", project_kerno, lazy=True),
        _group("user commands", user_other, lazy=True),
        _group("user commands (Kerno)", user_kerno, lazy=True),
        _group("project .claude/agents", [] if same else _md(claude / "agents"), lazy=True),
        _group("user ~/.claude/agents", _md(user / "agents"), lazy=True),
        _group("project skills", [] if same else _md(claude / "skills", "*/SKILL.md"), lazy=True),
        _group("user skills", _md(user / "skills", "*/SKILL.md"), lazy=True),
    ]
    capsule = len(_capsule_text(root).encode("utf-8"))
    rows.append({"item": "Kerno SessionStart", "files": 0, "bytes": capsule, "boot_bytes": capsule, "boot_tokens": tokens(capsule), "largest": []})
    total = sum(r["boot_bytes"] for r in rows)
    share = tokens(total) / window
    advice = []
    if share > WARN_SHARE:
        for row in sorted(rows, key=lambda r: -r["boot_bytes"])[:3]:
            if row["boot_bytes"]:
                advice.append("shrink %s (~%d tokens): move detail into on-demand files%s" % (
                    row["item"], row["boot_tokens"], " (largest: %s)" % row["largest"][0] if row["largest"] else ""))
    return {"target": str(root), "window": window, "rows": rows, "boot_bytes": total, "boot_tokens": tokens(total), "share_pct": round(100 * share, 1),
            "over_budget": share > WARN_SHARE, "mcp_servers": _mcp_servers(root, home_dir), "advice": advice}


def render(report: Dict) -> str:
    lines = ["kerno budget | %s | window %d tokens (tokens = bytes/4, an estimate)" % (report["target"], report["window"]), "",
             "  %-24s %5s %10s %10s %9s" % ("item", "files", "bytes", "boot B", "boot tok")]
    for r in report["rows"]:
        lines.append("  %-24s %5d %10d %10d %9d" % (r["item"], r["files"], r["bytes"], r["boot_bytes"], r["boot_tokens"]))
    lines.append("  %-24s %5s %10s %10d %9d" % ("TOTAL passive boot", "", "", report["boot_bytes"], report["boot_tokens"]))
    lines.append("")
    lines.append("MCP servers configured: %d%s; their tool schemas are not included above" % (
        len(report["mcp_servers"]), " (%s)" % ", ".join(report["mcp_servers"][:8]) if report["mcp_servers"] else ""))
    lines.append("BOOT TAX: %.1f%% of the window%s" % (report["share_pct"], " - OVER the 10% budget" if report["over_budget"] else " - within the 10% budget"))
    lines += ["  - " + a for a in report["advice"]]
    return "\n".join(lines)


def main(argv) -> int:
    import argparse
    from kerno import platform_io
    platform_io.setup_utf8()
    parser = argparse.ArgumentParser(prog="kerno budget", description="passive context cost of a project (read-only)")
    parser.add_argument("--target", default=None)
    parser.add_argument("--window", type=int, choices=WINDOWS, default=200_000)
    parser.add_argument("--json", action="store_true")
    ns = parser.parse_args(argv)
    try:
        report = run(ns.target, ns.window)
    except (ValueError, OSError) as exc:
        print("kerno budget: %s" % exc, file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2, ensure_ascii=False) if ns.json else render(report))
    return 0
