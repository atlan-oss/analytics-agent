import unittest
from pathlib import Path
from unittest.mock import patch

import locked_runtime


class PackageBoundary(unittest.TestCase):
    def test_launching_a_bundled_tool_cannot_refresh_packages(self):
        script = Path(locked_runtime.ROOT, 'skills', 'analytics-build', 'scripts', 'project.py')
        with patch.object(locked_runtime, '_probe') as probe:
            with patch.object(locked_runtime, 'read_summary', return_value={'fingerprint': 'previous', 'features': []}):
                with patch.object(locked_runtime, 'refresh_approved', return_value=True):
                    command = locked_runtime.command(script, ['--help'])
        self.assertIn('--offline', command)
        probe.assert_not_called()
