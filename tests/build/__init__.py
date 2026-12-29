"""Guided build tests also run under discovery from the repository test folder."""
import os
import sys
import unittest
from pathlib import Path

import tests  # Initialize the shared environment for discovery from tests/.

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[2])]
import locked_runtime  # noqa: E402

# What setup prepared on this computer decides whether a command refreshes its tools first. A test that wants a record names a folder for it.
_recorded, _cache = locked_runtime.summary_path, os.environ.get('XDG_CACHE_HOME')
locked_runtime.summary_path = lambda: Path('no setup here') if os.environ.get('XDG_CACHE_HOME') in (None, _cache) else _recorded()

if sys.version_info < (3, 11):
    # A person's older Python hands the build over to one that uv brings, as test_shared_bootstrap checks. These tests import it directly.
    def load_tests(loader, tests, pattern):
        @unittest.skip('The build tools need Python 3.11 or later.')
        class Build(unittest.TestCase):
            def test_everything_in_this_folder(self):
                pass
        return loader.loadTestsFromTestCase(Build)
