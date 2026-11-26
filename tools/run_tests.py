"""Test launcher that is safe to run with ``python -I``.

``-I`` removes the current directory from ``sys.path``, so ``python -m unittest``
cannot find the package or the test modules on Windows.  This launcher adds the
repository root and ``tests/`` explicitly and then runs discovery, which is what
``README.md`` documents.
"""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TESTS = os.path.join(ROOT, "tests")

for p in (TESTS, ROOT):
    if p not in sys.path:
        sys.path.insert(0, p)

if __name__ == "__main__":
    loader = unittest.TestLoader()
    suite = loader.discover(TESTS, pattern="test_*.py", top_level_dir=TESTS)
    runner = unittest.TextTestRunner(verbosity=2, buffer=False)
    result = runner.run(suite)
    sys.exit(0 if result.wasSuccessful() else 1)
