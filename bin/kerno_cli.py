"""CLI entry point that works without installing the package (and under ``python -I``): puts its own ``src`` on the path."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

from kerno.__main__ import main  # noqa: E402

sys.exit(main(sys.argv[1:]))
