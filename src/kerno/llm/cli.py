"""Shared entry point for the four specialists: every expected failure is one line on stderr, never a traceback."""

from __future__ import annotations

import importlib
import sys

from kerno import platform_io
from kerno.llm import client

SPECIALISTS = ("scout", "critique", "eye", "distill")


def main(name: str, argv) -> int:
    """0 answered, 1 request or input failed, 2 not configured, 3 stopped by the cost cap."""
    platform_io.setup_utf8()
    try:
        return importlib.import_module("kerno.llm." + name).main(argv)
    except client.NotConfigured as exc:
        print("kerno %s: %s" % (name, exc), file=sys.stderr)
        return 2
    except client.Capped as exc:
        print("kerno %s: %s" % (name, exc), file=sys.stderr)
        return 3
    except Exception as exc:
        print("kerno %s: %s" % (name, str(exc)[:500] if isinstance(exc, (client.LLMError, ValueError)) else type(exc).__name__ + ": " + str(exc)[:200]), file=sys.stderr)
        return 1
