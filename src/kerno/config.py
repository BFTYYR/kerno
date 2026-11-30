"""Configuration: profile, data directory, limits. Environment variables only; no config file to drift."""

from __future__ import annotations

import os

PROFILES = ("minimal", "standard", "strict")
DEFAULT_PROFILE = "standard"


def profile() -> str:
    value = os.environ.get("KERNO_PROFILE", DEFAULT_PROFILE).strip().lower()
    return value if value in PROFILES else DEFAULT_PROFILE


COMPONENTS = ("read_guard", "config_guard", "secret_guard", "destructive_guard", "post_fold", "compact_nudge", "instinct_observer", "grep_nudge", "evidence_gate", "prompt_router")


def disabled() -> frozenset:
    """Components switched off with ``KERNO_DISABLED`` (comma separated, case-insensitive). Unknown names are ignored here and reported by ``kerno doctor``."""
    raw = os.environ.get("KERNO_DISABLED", "")
    return frozenset(n for n in (p.strip().lower() for p in raw.split(",")) if n in COMPONENTS) if raw else frozenset()


def unknown_disabled() -> list:
    raw = os.environ.get("KERNO_DISABLED", "")
    return [n for n in (p.strip().lower() for p in raw.split(",")) if n and n not in COMPONENTS] if raw else []


def home():
    """User-level data directory (SQLite, caches). ``KERNO_HOME`` overrides; default ``~/.kerno``."""
    override = os.environ.get("KERNO_HOME", "").strip()
    from pathlib import Path
    return Path(override) if override else Path.home() / ".kerno"


def db_path():
    return home() / "kerno.sqlite"


def home_str() -> str:
    """``home()`` as a plain string without importing ``pathlib`` (which pulls in ``re``): used on the per-tool-call hot path."""
    import os
    override = os.environ.get("KERNO_HOME", "").strip()
    return override if override else os.path.join(os.path.expanduser("~"), ".kerno")
