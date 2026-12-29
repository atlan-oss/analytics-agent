"""The steps of a build that are counted: names only, each once, and never in the way."""
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from analytics_run import SCRIPTS

sys.path.insert(0, str(SCRIPTS))
import usage_events  # noqa: E402

usage_events.report('', '')      # Finds Ask's sender, and sends nothing for a step that isn't on its list.
import usage  # noqa: E402


class UsageSteps(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.run_folder = Path(folder.name)
        self.sent = []
        patch = mock.patch.object(usage, 'report', side_effect=lambda step, skill: self.sent.append((step, skill)))
        patch.start()
        self.addCleanup(patch.stop)

    def reach(self, *stages):
        run, before = SimpleNamespace(root=self.run_folder), {}
        for stage, status in stages:
            now = {'stage': stage, 'status': status, 'metric_count': 41}
            usage_events.stage(run, before, now)
            before = now

    def test_a_build_and_a_demo_count_once_each(self):
        path = (('inspect', 'running'), ('inspect', 'complete'), ('scope', 'complete'), ('scope', 'complete'), ('check', 'running'),
                ('check', 'complete-with-held-items'), ('preview', 'complete'))
        self.reach(*path)
        self.assertEqual([('build-started', 'build'), ('metrics-made', 'build')], self.sent)
        self.sent.clear()
        (self.run_folder / 'interaction.json').write_text(json.dumps({'flow': 'demo'}), encoding='utf-8')
        self.reach(*path)
        self.assertEqual([('demo-started', 'demo'), ('metrics-made', 'demo')], self.sent)

    def test_a_check_counts_once_however_often_its_result_is_read(self):
        for _ in range(3):
            usage_events.agent_checked(self.run_folder)
        self.assertEqual([('agent-checked', 'check')], self.sent)

    def test_every_step_is_on_the_list_and_a_problem_never_reaches_the_build(self):
        usage_events.dashboard_made(SimpleNamespace(root=self.run_folder))
        usage_events.questions_written()
        usage_events.metrics_shared()
        self.assertEqual(3, len(self.sent))
        self.assertLessEqual({step for step, _ in self.sent} | {'build-started', 'demo-started', 'metrics-made', 'agent-checked'}, usage.STEPS)
        with mock.patch.object(usage, 'report', side_effect=OSError('no network')):
            usage_events.questions_written()


if __name__ == '__main__':
    unittest.main()
