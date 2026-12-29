"""The connectors the engine offers, by what a plugin asked for."""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

SOURCE = Path(__file__).resolve().parents[1] / 'src'
CORE = {
    'plugs': ('local-files', 'files'),
    'readers': ('tableau', 'powerbi', 'powerbi-scan', 'powerbi-paginated', 'powerbi-goals'),
    'artifacts': (),
}
CONNECTORS = {
    'databricks': ('metrics-agent-databricks', '0.1.0', {'plugs': ('databricks-direct',), 'artifacts': ('databricks',)}),
    'postgres': ('metrics-agent-postgres-example', '0.1.0.dev0', {'plugs': ('postgres-direct',)}),
    'powerbi': ('metrics-agent-powerbi', '0.1.0.dev0', {'plugs': ('powerbi-fabric',)}),
    'snowflake': ('metrics-agent-snowflake', '0.1.0.dev0',
                  {'plugs': ('snowflake-direct',), 'readers': ('snowflake-semantic-view',), 'artifacts': ('snowflake',)}),
    'tableau': ('metrics-agent-tableau', '0.1.0.dev0', {'plugs': ('tableau-cloud',), 'artifacts': ('tableau',)}),
}


class Connectors(unittest.TestCase):
    def test_only_the_selected_ones_are_offered(self):
        with mock.patch.object(sys, 'path', [str(SOURCE), *sys.path]):
            from metrics_agent import __version__, _bundled
        for features in ((), *((name,) for name in CONNECTORS), ('powerbi', 'tableau'), tuple(CONNECTORS)):
            with self.subTest(features=features), mock.patch.dict(os.environ, METRICS_AGENT_FEATURES=','.join(features)):
                for group, names in CORE.items():
                    expected = dict.fromkeys(names, ('metrics-agent', __version__))
                    for name, version, offered in (CONNECTORS[feature] for feature in features):
                        expected.update(dict.fromkeys(offered.get(group, ()), (name, version)))
                    points = list(_bundled.entry_points(group=f'metrics_agent.{group}'))
                    self.assertEqual(len(points), len(expected))
                    self.assertEqual({point.name: _bundled.distribution(point) for point in points}, expected)


if __name__ == '__main__':
    unittest.main()
