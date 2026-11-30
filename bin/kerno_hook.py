"""Hook entry point. Runs from a file path, NOT ``-m kerno``: under ``python -I`` the user site-packages and PYTHONPATH are ignored, so a
pip --user install would not be importable. The script puts its own ``src`` on the path instead (works for a plain checkout and any pip layout).
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

from kerno.hooks.dispatcher import main  # noqa: E402

sys.exit(main(sys.argv))
