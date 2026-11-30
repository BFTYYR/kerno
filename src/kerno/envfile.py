"""A tiny ``.env`` reader for the optional LLM specialists. Precedence: process environment > ``KERNO_ENV_FILE`` > ``~/.kerno/.env``.

A project's own ``.env`` is never read. Values are returned in a mapping and NOT exported to ``os.environ``, so a key does not leak into child processes.
"""

from __future__ import annotations

import os

from kerno import config

MAX_BYTES = 64 * 1024


def parse(text: str) -> dict:
    """``KEY=VALUE`` lines; ``export `` prefix, single or double quotes and ``#`` comments are understood. No interpolation, nothing is executed."""
    out = {}
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("export "):
            line = line[7:].lstrip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if not key.replace("_", "a").isalnum():
            continue
        if value[:1] in ("'", '"'):
            end = value.find(value[0], 1)
            value = value[1:end] if end > 0 else value[1:]
        else:
            for marker in (" #", "\t#"):
                value = value.split(marker, 1)[0]
            value = "" if value.startswith("#") else value.rstrip()
        out[key] = value
    return out


def _read(path: str) -> dict:
    try:
        with open(path, "rb") as fh:
            return parse(fh.read(MAX_BYTES).decode("utf-8-sig", errors="replace"))
    except OSError:
        return {}


def load(environ=None) -> dict:
    environ = os.environ if environ is None else environ
    merged = _read(str(config.home() / ".env"))
    extra = (environ.get("KERNO_ENV_FILE") or "").strip()
    if extra:
        merged.update(_read(os.path.expanduser(extra)))
    merged.update(environ)
    return merged
