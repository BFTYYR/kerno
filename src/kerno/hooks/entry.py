"""Hook entry point that ships INSIDE the package: ``python -I -S <this file> <event>`` works from a source checkout and from any pip / pipx / venv
install. ``-S`` skips ``site``, so the script puts the directory that contains the ``kerno`` package (``src`` or ``site-packages``) on the path itself.
"""

import os
import sys
from pathlib import Path

_here = os.path.dirname(os.path.abspath(__file__))
sys.path[:] = [p for p in sys.path if os.path.abspath(p or os.curdir) != _here]      # modules next to this file must not shadow anything
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from kerno.hooks.dispatcher import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(sys.argv))
