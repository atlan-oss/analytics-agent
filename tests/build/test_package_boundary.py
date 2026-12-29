import unittest
from pathlib import Path
from unittest.mock import patch

import locked_runtime


class PackageBoundary(unittest.TestCase):
    def test_launching_a_bundled_tool_without_approval_cannot_refresh_packages(self):
        script = Path(locked_runtime.ROOT, 'skills', 'build', 'scripts', 'project.py')
        with patch.object(locked_runtime.shutil, 'which', return_value='/usr/bin/uv'), patch.object(
                locked_runtime, '_probe') as probe, patch.object(
                locked_runtime, 'read_summary', return_value={'fingerprint': 'previous', 'features': []}):
            command = locked_runtime.command(script, ['--help'])
        self.assertIn('--offline', command)
        probe.assert_not_called()
