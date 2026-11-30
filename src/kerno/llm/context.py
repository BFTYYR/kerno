"""Which files may ever leave the machine, and how they are read. The blacklist is applied to the name AND to the resolved target of a link."""

from __future__ import annotations

import os
from typing import List, Optional

from kerno import project
from kerno.shield import redactor
from kerno.symbols import indexer

TEXT_EXT = (".py", ".pyi", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".vue", ".svelte", ".html", ".htm", ".css", ".scss", ".md", ".txt", ".sql", ".go",
            ".rs", ".java", ".kt", ".cs", ".rb", ".php", ".swift", ".c", ".h", ".cpp", ".hpp", ".sh", ".ps1", ".toml", ".yaml", ".yml", ".ini", ".cfg")
FILE_BYTES = 256 * 1024


def blocked(name: str) -> bool:
    """True for anything that holds, or conventionally holds, secrets."""
    base = os.path.basename(name.replace("\\", "/")).lower()
    return (base.startswith((".env", "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa", "bootstrap_admin_password"))
            or base in ("settings.json", "settings.local.json", ".netrc", ".npmrc", ".pypirc", ".claude.json", ".mcp.json", "mcp.json", ".htpasswd")
            or base.endswith((".pem", ".key", ".p12", ".pfx", ".ppk", ".p8", ".keystore", ".jks", ".env"))
            or redactor.mentions_secret_file(" " + base))


def allowed(root: str, rel: str) -> bool:
    absolute = os.path.join(root, rel)
    if blocked(rel) or not os.path.isfile(absolute):
        return False
    real = os.path.realpath(absolute)
    inside = os.path.normcase(real).startswith(os.path.normcase(os.path.realpath(root)) + os.sep)
    return inside and not blocked(real)


def list_files(root: str, scope: str = "") -> List[str]:
    """Tracked and untracked-but-not-ignored text files (``.gitignore`` is respected); outside git, the symbol indexer's source files."""
    out = project.git(["--no-optional-locks", "ls-files", "-z", "-co", "--exclude-standard"], root, timeout=30.0)
    names = [n for n in out.split("\0") if n] if out is not None else [rel for rel, _abs in indexer.iter_source_files(root)]
    prefix = scope.strip("/\\").replace("\\", "/")
    if prefix in (".",):
        prefix = ""
    keep = []
    for name in sorted(set(names)):
        rel = name.replace("\\", "/")
        if prefix and not (rel == prefix or rel.startswith(prefix + "/")):
            continue
        if rel.startswith(".claude/") or not rel.lower().endswith(TEXT_EXT) or not allowed(root, rel):
            continue
        keep.append(rel)
    return keep


def read(root: str, rel: str) -> Optional[str]:
    """Redacted text of an allowed file, or None."""
    if not allowed(root, rel):
        return None
    path = os.path.join(root, rel)
    try:
        if os.path.getsize(path) > FILE_BYTES:
            return None
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        return None
    if b"\x00" in data[:2048]:
        return None
    return redactor.redact(data.decode("utf-8", errors="replace"))


def numbered(text: str, limit: int) -> str:
    out, used = [], 0
    for number, line in enumerate(text.splitlines(), 1):
        row = "%d| %s" % (number, line[:300])
        if used + len(row) > limit:
            out.append("[... cut at line %d ...]" % (number - 1))
            break
        out.append(row)
        used += len(row) + 1
    return "\n".join(out)


def repo_root() -> str:
    owner = project.resolve()
    return owner.root if owner.in_git else os.path.realpath(os.getcwd())
