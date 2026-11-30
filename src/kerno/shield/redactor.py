"""Secret redaction: every byte Kerno persists or echoes passes through ``redact`` first. 14 patterns (10 whole-token, 4 key/value shapes)."""

from __future__ import annotations

import re

MASK = "***REDACTED***"

_WHOLE = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.DOTALL),
    re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_\-]{8,}"),                        # OpenAI/Anthropic style
    re.compile(r"AIza[0-9A-Za-z_\-]{16,}"),                                      # Google API key
    re.compile(r"gh[pousr]_[A-Za-z0-9]{16,}"),                                   # GitHub tokens
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"gsk_[A-Za-z0-9]{16,}"),                                         # Groq
    re.compile(r"(?<![A-Za-z0-9])(?:AKIA|ASIA)[0-9A-Z]{16}"),                    # AWS access key id
    re.compile(r"xox[abprs]-[A-Za-z0-9\-]{10,}"),                                # Slack
    re.compile(r"eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"),   # JWT
    re.compile(r"(?<![0-9A-Za-z])[0-9]{8,10}:[A-Za-z0-9_\-]{35}"),               # Telegram bot token
)
_PREFIXED = (   # group 1 is kept, the rest is masked
    re.compile(r"((?:Bearer|Basic)\s+)[A-Za-z0-9._\-~+/=]{8,}"),
    re.compile(r"([a-z][a-z0-9+.\-]*://[^/\s:@]+:)[^/\s@]+(?=@)", re.IGNORECASE),          # scheme://user:PASSWORD@host
    re.compile(r"""((?:api[_\-]?key|token|secret|passw(?:or)?d|passwd|pwd)(?:[_\-]key)?["']?\s*[:=]\s*["']?)(?!\*\*\*)(?![(\[{])(?![A-Za-z_][\w.]*\()[^\s"',;&]{4,}""", re.IGNORECASE),
    re.compile(r"^([+\- ]?\s*(?:export\s+)?[A-Za-z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL)[A-Za-z0-9_]*\s*=\s*)(?!\*\*\*)(?![(\[{])(?![A-Za-z_][\w.]*\()(?!(?:None|True|False|null|undefined|nil)\s*(?:#.*)?$)(?!\d[\d_.]*\s*(?:#.*)?$)\S.*$", re.MULTILINE),    # not code: `X_KEYS = (`, `re.compile(`, `MAX_TOKENS = 1500`
)
PATTERN_COUNT = len(_WHOLE) + len(_PREFIXED)

# Basenames that hold secrets. ``.env.example``/``.env.sample``/``.env.template`` are documentation, not secrets.
_SECRET_FILE = re.compile(
    r"(?:^|[\\/\s\"'=:])(?:\.env(?!\.(?:example|sample|template)\b)(?:\.[\w\-]+)?|\.envrc|\.netrc|id_(?:rsa|ed25519|ecdsa|dsa)[\w.\-]*|"
    r"(?:credentials|secrets)[\w.\-]*\.json|token[\w.\-]*\.json|[\w.\-]+\.(?:pem|key|p12|pfx|ppk|p8|keystore|jks))(?=$|[\s\"'])",
    re.IGNORECASE)


def redact(text: str) -> str:
    for pattern in _WHOLE:
        text = pattern.sub(MASK, text)
    for pattern in _PREFIXED:
        text = pattern.sub(lambda m: m.group(1) + MASK, text)
    return text


def contains_secret(text: str) -> bool:
    return redact(text) != text


def mentions_secret_file(text: str) -> bool:
    return bool(_SECRET_FILE.search(text))
