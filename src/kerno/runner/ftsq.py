"""Safe FTS5 queries: whatever the user types (``foo-bar``, ``a::b``, ``x.y()``, a lone quote) must search, never raise a syntax error."""

from __future__ import annotations

import re
import sqlite3
from typing import List

_TOKEN = re.compile(r"[\w.\-/:]+", re.UNICODE)
_WORD = re.compile(r"[^\W_]+(?:_[^\W_]+)*", re.UNICODE)


def tokens(term: str) -> List[str]:
    """Search tokens that contain at least one letter or digit; punctuation-only pieces ("-", "::", "()") are not searchable."""
    return [t for t in _TOKEN.findall(term.replace("\x00", " ")) if any(c.isalnum() for c in t)]


def expressions(term: str) -> List[str]:
    """Quoted phrases joined by AND then OR; every token is a string literal, so no character of it is FTS5 syntax."""
    parts = ['"%s"' % t.replace('"', '""') for t in tokens(term)]
    return [(" %s " % joiner).join(parts) for joiner in ("AND", "OR")] if parts else []


def search(conn, sql: str, term: str, args_for) -> list:
    """Rows of ``sql`` for the first expression that matches. ``args_for(expression)`` builds the parameters. An unexpected FTS5 error falls back to
    plain word tokens, and if even that fails the answer is "no match", never an exception."""
    literal = " OR ".join('"%s"' % w for w in _WORD.findall(term))
    for expression in expressions(term):
        try:
            rows = conn.execute(sql, args_for(expression)).fetchall()
        except sqlite3.OperationalError:
            break
        if rows:
            return rows
    else:
        return []
    try:
        return conn.execute(sql, args_for(literal)).fetchall() if literal else []
    except sqlite3.OperationalError:
        return []
