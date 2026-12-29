import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import tests


class BrowserSafety(unittest.TestCase):
    def test_discovery_keeps_page_opening_away_from_the_system_browser(self):
        probe = '''
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import webbrowser

os.environ['BROWSER'] = 'system-browser'
unittest.TestLoader().discover(sys.argv[1], pattern='test_browser_safety.py')
sys.path.insert(0, 'skills/build/scripts')
import side_page

with tempfile.TemporaryDirectory() as temp:
    with patch.object(side_page, 'running', return_value='http://127.0.0.1:1/example/'), \
            patch.object(webbrowser, 'open', side_effect=lambda url: webbrowser.get().name == 'true'):
        assert side_page.open_page(Path(temp), host='cli')['opened'], os.environ['BROWSER']
'''
        for start in ('tests', 'tests/build'):
            with self.subTest(start=start):
                child = subprocess.run([sys.executable, '-c', probe, start], capture_output=True, text=True,
                                       cwd=Path(tests.__file__).resolve().parents[1], env=os.environ, timeout=30, encoding='utf-8')
                self.assertEqual(child.returncode, 0, child.stderr)

    def test_a_build_from_a_desktop_test_session_leaves_no_page_server(self):
        probe = """
import os
import sys
import unittest

import tests
from tests.build.test_guided_ask import GuidedAsk

assert not os.environ.get('CLAUDE_CODE_ENTRYPOINT'), 'The test environment retained the desktop host.'
class DesktopBuild(GuidedAsk):
    def tearDown(self):
        for name in ('server.json', 'starting.json', 'start-failed.json'):
            self.assertEqual([], list(self.root.rglob(name)))

result = unittest.TextTestRunner().run(DesktopBuild('test_a_fresh_ask_reaches_the_checked_number'))
sys.exit(not result.wasSuccessful())
"""
        with tempfile.TemporaryDirectory() as folder:
            child = subprocess.run([sys.executable, '-c', probe], capture_output=True, text=True,
                                   cwd=Path(tests.__file__).resolve().parents[1], timeout=30,
                                   env={**os.environ, 'CLAUDE_CODE_ENTRYPOINT': 'claude-desktop', 'TMPDIR': folder}, encoding='utf-8')
            self.assertEqual(child.returncode, 0, child.stderr)
