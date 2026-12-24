"""The plugin's own connection to Atlan Trident, the same in every AI tool."""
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
        for name, kind in (('.mcp.json', 'http'), ('mcp.json', 'streamable-http')):
            self.assertEqual({'atlan-trident': {'type': kind, 'url': 'https://api.atlan.com/mcp'}}, read(name)['mcpServers'], name)

    def test_tools_that_need_to_be_told_are_told(self):
        for name in ('.codex-plugin/plugin.json', '.cortex-plugin/plugin.json'):
            self.assertEqual('./.mcp.json', read(name).get('mcpServers'), name)

    def test_changing_the_connection_needs_a_release(self):
        self.assertLessEqual({'.mcp.json', 'mcp.json'}, set(release.PLUGIN))
