"""Window-safe launcher for the branchpublish CLI.

``python -I`` ignores the current directory and ``PYTHONPATH``, so a script that
lives outside the package cannot import it without help.  This launcher puts
*only* this repository's root on ``sys.path`` and then delegates.  It is the
recommended entry point on Windows because it is immune to a stray ``json.py``
in the working directory.
"""

from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from branchpublish.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
