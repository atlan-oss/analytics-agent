"""The plugin's own connection to Atlan Trident, for Claude only."""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import release  # noqa: E402

read = lambda name: json.loads((ROOT / name).read_text(encoding='utf-8'))  # noqa: E731


class ConnectionTest(unittest.TestCase):
    def test_one_server_at_tridents_main_address(self):
        self.assertEqual({'atlan-trident': {'type': 'http', 'url': 'https://api.atlan.com/mcp'}}, read('.mcp.json')['mcpServers'])

    def test_other_tools_show_nothing_until_the_person_wants_it(self):
        """Codex warns at every start about a connection that nobody signed in to."""
        self.assertFalse((ROOT / 'mcp.json').exists())
        for name in ('plugin.json', '.codex-plugin/plugin.json', '.cortex-plugin/plugin.json', '.cursor-plugin/plugin.json'):
            self.assertNotIn('mcpServers', read(name), name)

    def test_changing_the_connection_needs_a_release(self):
        self.assertIn('.mcp.json', release.PLUGIN)
