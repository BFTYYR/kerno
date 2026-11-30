"""``UserPromptSubmit``: a very quiet router. Zero model calls, no ``re``, fail-open. Silent for questions and small requests; at most ONE line of
<= 140 characters when the prompt clearly calls for a heavier gear, and at most once per kind per session.

Off with ``KERNO_ROUTER=off``, ``KERNO_DISABLED=prompt_router`` or the ``minimal`` profile.
"""

from __future__ import annotations

import os
import sys

from kerno import config

MAX_LINE = 140
SCAN_CHARS = 4000
LONG_PROMPT = 1200        # a pasted spec or log mentions every keyword: say nothing
# Turkish and English. A kind fires only when a word of EVERY one of its groups is present.
KINDS = (
    ("debug", 25, (("hata", "error", "exception", "traceback", "bug", "çalışmıyor", "calismiyor", "patlıyor", "bozuk", "fails", "failing", "crash"),
                   ("yine", "tekrar", "hâlâ", "hala", "sürekli", "neden", "bulamıyorum", "kök neden", "again", "still", "keeps", "why", "root cause", "intermittent", "randomly")),
     "[kerno] Unclear root cause: consider /kerno-debug, and kerno impact before changing code."),
    ("design", 60, (("mimari", "architecture", "yeni modül", "new module", "yeni sistem", "new system", "veritabanı şeması", "database schema", "baştan tasarla", "redesign", "refactor"),),
     "[kerno] Design-heavy task: consider /kerno-brainstorm or /kerno-plan before writing code."),
    ("ui", 30, (("ekran", "sayfa", "arayüz", "arayuz", "screen", "page", "ui ", "responsive", "mobil"),
                ("tüm", "bütün", "hepsi", "all ", "every", "denetle", "audit")),
     "[kerno] Many screens: consider /kerno-ui-audit (3 widths, light and dark, empty and full)."),
    ("finish", 12, (("commit at", "commitle", "pull request", "pr aç", "birleştir", "yayınla", "open a pr", "merge ", "release it", "ship it"),),
     "[kerno] Wrapping up: consider /kerno-finish (fresh evidence, then merge, PR, keep or discard)."),
)


def route(prompt: str):
    """(kind, line) or None."""
    text = " ".join(prompt[:SCAN_CHARS].replace("İ", "i").lower().split())
    if not text or text.startswith("/") or len(prompt) > LONG_PROMPT or "<pasted_content" in prompt:
        return None
    padded = text + " "
    for kind, minimum, groups, line in KINDS:
        if len(text) >= minimum and all(any(word in padded for word in group) for group in groups):
            return kind, line[:MAX_LINE]
    return None


def _first_time(session_id: str, kind: str) -> bool:
    safe = "".join(ch for ch in session_id if ch.isalnum() or ch in "-_")[:80]
    if not safe:
        return True
    path = os.path.join(config.home_str(), "pressure", safe + ".route." + kind)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "x", encoding="ascii"):
            return True
    except FileExistsError:
        return False
    except OSError:
        return True


def handle(payload: dict) -> int:
    if config.profile() == "minimal" or os.environ.get("KERNO_ROUTER", "").strip().lower() == "off" or "prompt_router" in config.disabled():
        return 0
    prompt = payload.get("prompt")
    found = route(prompt) if isinstance(prompt, str) else None
    if found and _first_time(str(payload.get("session_id") or ""), found[0]):
        sys.stdout.write(found[1])
    return 0
