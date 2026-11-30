"""JSON loading without importing ``json``.

Measured on Windows (``python -X importtime``): ``import json`` pulls in ``re`` -> ``enum``/``functools``/``collections`` and costs ~40 ms,
which is most of a hook's start-up. The C scanner behind ``json`` (``_json.make_scanner``) needs none of that. If it is missing (PyPy) or
rejects the input, fall back to the stdlib ``json`` so behaviour never differs, only speed.
"""

from __future__ import annotations


class _Context:
    strict = True
    object_hook = None
    object_pairs_hook = None
    parse_float = float
    parse_int = int

    @staticmethod
    def parse_constant(name):
        raise ValueError("unsupported constant %s" % name)


_MISS = object()


def _fast(text):
    try:
        from _json import make_scanner
        obj, end = make_scanner(_Context)(text, 0)
    except Exception:
        return _MISS            # C scanner missing or input rejected: caller falls back to the stdlib parser
    return obj if end == len(text) else _MISS


def loads(text: str):
    parsed = _fast(text.strip())
    if parsed is not _MISS:
        return parsed
    import json
    return json.loads(text)
