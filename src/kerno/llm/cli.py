"""Shared entry point for the four specialists: every expected failure is one line on stderr, never a traceback."""

from __future__ import annotations

import importlib
import sys

from kerno import platform_io
from kerno.llm import client

SPECIALISTS = ("scout", "critique", "eye", "distill")


def main(name: str, argv) -> int:
    """0 answered, 1 request or input failed, 2 not configured, 3 stopped by the cost cap, 4 repository not allowed."""
    platform_io.setup_utf8()
    client.DRY_RUN = "--dry-run" in argv
    argv = [a for a in argv if a != "--dry-run"]
    try:
        return importlib.import_module("kerno.llm." + name).main(argv)
    except client.DryRun as plan:
        i = plan.info
        print("kerno %s --dry-run: nothing was sent, nothing was recorded" % name)
        print("  provider %s | model %s | redacted payload %d bytes%s" % (i["provider"], i["model"], i["bytes"], " (input would be cut)" if i["truncated"] else ""))
        print("  estimated input %d-%d tokens, output up to %d | estimated $%.5f - $%.5f%s" % (
            i["tokens_low"], i["tokens_high"], i["max_output"], i["usd_low"], i["usd_high"], " (scout may ask twice)" if name == "scout" else ""))
        print("  EXTERNAL_LLM: %s" % i["policy"])
        return 0
    except client.RepoDenied as exc:
        print("kerno %s: %s" % (name, exc), file=sys.stderr)
        return 4
    except client.NotConfigured as exc:
        print("kerno %s: %s" % (name, exc), file=sys.stderr)
        return 2
    except client.Capped as exc:
        print("kerno %s: %s" % (name, exc), file=sys.stderr)
        return 3
    except Exception as exc:
        print("kerno %s: %s" % (name, str(exc)[:500] if isinstance(exc, (client.LLMError, ValueError)) else type(exc).__name__ + ": " + str(exc)[:200]), file=sys.stderr)
        return 1
