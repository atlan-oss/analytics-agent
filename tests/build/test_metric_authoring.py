"""Exact execution checks for accepted metric contracts."""
from pathlib import Path
import sys
import unittest

SCRIPTS = Path(__file__).resolve().parents[2] / 'skills/build/scripts'
sys.path.insert(0, str(SCRIPTS))
import context_contracts as mine
import test_local_project as fixtures
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'skills/analytics-toolkit/scripts'))
from kit import metrics  # noqa: E402


class CardExecution(unittest.TestCase):
    setUp = fixtures.SQLiteFlow.setUp
    def card(self):
        return {'name': 'cost', 'display_name': 'Cost', 'description': 'Recorded cost.',
                'definition': {'spec_version': mine.METRIC_SPEC, 'version': 1, 'dialect': 'sqlite',
                    'formula': 'SUM(cost_rows.cost)', 'aggregation': {'type': 'sum'},
                    'output': {'alias': 'cost', 'datatype': 'decimal'},
                    'source': {'entity': 'cost_rows', 'alias': 'cost_rows',
                               'sql': "(SELECT cost FROM site.work WHERE kind = 'rework')"},
                    'extensions': {'atlan_analytics': {'declared': ['example:Cost']}},
                    'mandatory_filters': [], 'examples': [
                        {'source': 'declared:example', 'sql': "SELECT SUM(cost) FROM site.work WHERE kind = 'rework'"}]}}

    def save(self, card):
        self.run.write(self.run.context / 'metrics.json', [card])
        self.run.write(self.run.context / 'queries.json', [])


    def test_example_success_cannot_hide_invalid_outer_filter(self):
        card = self.card()
        card['definition']['mandatory_filters'] = ["site.work.kind = 'rework'"]
        self.save(card)
        with self.assertRaises(ValueError): self.run.check_metric({'name': 'cost'})
        check = self.run.read(self.run.context / 'candidate-checks.json')['metric:cost']
        self.assertEqual(check['status'], 'held')
        card['definition']['mandatory_filters'] = []
        self.save(card)
        self.run.check_metric({'name': 'cost'})
        check = self.run.read(self.run.context / 'candidate-checks.json')['metric:cost']
        self.assertEqual(check['composition']['rows'], [[14.75]])
        self.assertEqual(check['composition']['coverage'], 'formula_source_mandatory_filters')

    def test_edit_metric_keeps_the_old_version_and_refuses_a_failing_rule(self):
        self.save(self.card())
        out = metrics.edit_metric(self.run, {'name': 'cost', 'changes': [
            {'path': 'source.sql', 'value': "(SELECT cost FROM site.work WHERE kind <> 'rework')"},
            {'path': 'examples', 'value': [{'source': 'declared:example',
                                            'sql': "SELECT SUM(cost) FROM site.work WHERE kind <> 'rework'"}]}]})
        card = self.run.read(self.run.context / 'metrics.json')[0]
        self.assertEqual((out['version'], card['definition']['version']), (2, 2))
        self.assertIn("<> 'rework'", card['definition']['source']['sql'])
        self.assertIn("= 'rework'", self.run.read(Path(out['previous']))['definition']['source']['sql'])
        metrics.edit_metric(self.run, {'name': 'cost', 'changes': [{'path': 'description', 'value': 'Cost of non-rework work.'}]})
        self.assertEqual(self.run.read(self.run.context / 'metrics.json')[0]['description'], 'Cost of non-rework work.')
        with self.assertRaises(ValueError):
            metrics.edit_metric(self.run, {'name': 'cost', 'changes': [{'path': 'source.sql', 'value': '(SELECT nope FROM nowhere)'}]})
        self.assertEqual(self.run.read(self.run.context / 'metrics.json')[0]['definition']['version'], 3)
        self.assertEqual(self.run.checks_due()['due'], 0, 'the old rule keeps its own test')
        with self.assertRaises(ValueError):
            metrics.edit_metric(self.run, {'name': 'cost', 'changes': [{'path': 'version', 'value': 9}]})

    def test_a_changed_rule_names_the_words_that_still_describe_the_old_one(self):
        # The demo of 2026-12-29: gross margin counted only complete jobs, and its description still said "not cancelled".
        card = self.card()
        card['definition'].update(population='Rework only.', exclusions=['Everything but rework'])
        self.save(card)
        change = {'path': 'source.sql', 'value': "(SELECT cost FROM site.work WHERE kind <> 'rework')"}
        example = {'path': 'examples', 'value': [{'source': 'declared:example', 'sql': "SELECT SUM(cost) FROM site.work WHERE kind <> 'rework'"}]}
        out = metrics.edit_metric(self.run, {'name': 'cost', 'changes': [change, example]})
        self.assertEqual(out['still_says'], {'description': 'Recorded cost.', 'population': 'Rework only.',
                                             'exclusions': ['Everything but rework']})
        self.assertIn('still_says', out['next'])
        back = {'path': 'source.sql', 'value': "(SELECT cost FROM site.work WHERE kind = 'rework')"}
        out = metrics.edit_metric(self.run, {'name': 'cost', 'changes': [back, {'path': 'description', 'value': 'Cost of rework.'}]})
        self.assertEqual(set(out['still_says']), {'population', 'exclusions'}, 'one corrected text says nothing about the others')
        words = [{'path': 'description', 'value': 'Cost of everything else.'}, {'path': 'population', 'value': 'All but rework.'},
                 {'path': 'exclusions', 'value': ['Rework']}]
        shown = out['show_first']
        self.assertIn('20', shown)
        followed = metrics.edit_metric(self.run, {'name': 'cost', 'changes': words})
        self.assertNotIn('still_says', followed)
        # The final demo of 2026-12-29 ended on "£45,009 → £45,009": the card of the words took the place of the rule's.
        self.assertEqual(followed['show_first'], shown)
        later = metrics.edit_metric(self.run, {'name': 'cost', 'changes': [{'path': 'population', 'value': 'Everything but rework.'}]})
        self.assertNotEqual(later['show_first'], shown)
        self.assertNotIn('→', later['show_first'].splitlines()[0])

    def test_a_rule_that_fails_on_the_warehouse_leaves_the_old_test(self):
        self.save(self.card())
        self.run.bind_warehouse('sqlite', 'test-query')
        self.run.check_metric({'name': 'cost'})
        self.run.check_metric({'name': 'cost', 'result': {'rows': [[14.75]]}})
        metrics.edit_metric(self.run, {'name': 'cost', 'changes': [{'path': 'source.sql', 'value': '(SELECT nope FROM nowhere)'}]})
        with self.assertRaisesRegex(ValueError, 'old rule stays'):
            metrics.edit_metric(self.run, {'name': 'cost', 'result': {'error': 'no such table: nowhere'}})
        self.assertEqual(self.run.checks_due()['due'], 0)

    def test_a_refused_query_or_edit_leaves_the_run_progress_as_it_was(self):
        import json, subprocess, progress
        self.save(self.card())
        progress.update(self.run, 'check', 'complete')
        request = self.run.root / 'bad.json'
        toolkit = Path(metrics.__file__).parents[1] / 'toolkit.py'
        for argv, body in (([str(SCRIPTS / 'project.py'), '--run-dir', str(self.run.root), 'execute'],
                            {'sql': 'SELECT nope FROM nowhere'}),
                           ([str(toolkit), 'metrics', 'edit', '--run-dir', str(self.run.root)],
                            {'name': 'cost', 'changes': [{'path': 'version', 'value': 9}]})):
            request.write_text(json.dumps(body), encoding='utf-8')
            out = subprocess.run([sys.executable, *argv, str(request)], capture_output=True, text=True, encoding='utf-8')
            self.assertEqual(json.loads(out.stdout)['status'], 'blocked', argv[0])
            self.assertEqual(self.run.read(self.run.root / 'progress.json')['status'], 'complete', argv[0])

    def test_execute_takes_its_request_on_stdin_so_no_request_file_is_needed(self):
        # Scenario runs (2026-12-02): a request file in /tmp, a symlink on macOS, was refused at every answer step.
        import json, subprocess
        self.save(self.card())
        out = subprocess.run([sys.executable, str(SCRIPTS / 'project.py'), '--run-dir', str(self.run.root), 'execute', '-'],
                             input=json.dumps({'sql': 'SELECT COUNT(*) AS n FROM site.work'}), capture_output=True, text=True, encoding='utf-8')
        result = json.loads(out.stdout)
        # Final evals (2026-12-02): `-` was compared as a Path to the string '-', so every stdin request fell through to
        # a file named "-" and came back blocked; this test accepted blocked and could not fail.
        self.assertEqual(result['status'], 'ok', result)
        self.assertEqual(len(result['rows']), 1, result)
        # Codex final round 4, the earlier review (2026-12-03): a session's own script ran execute for a dashboard and its
        # rows were seen nowhere else; every query's rows are kept in the run, as they came back
        kept = [json.loads(line) for line in (self.run.root / 'results' / 'queries.jsonl').read_text(encoding='utf-8').splitlines()]
        self.assertEqual(kept[-1], {'command': 'execute', 'columns': result.get('columns'), 'rows': result['rows']})

    def test_execute_takes_the_sql_itself(self):
        # The demo's accuracy check of 2026-12-29: each helper wrote a file for each query, a permission each time.
        import json, subprocess
        self.save(self.card())
        def execute(sql, *arguments):
            out = subprocess.run([sys.executable, str(SCRIPTS / 'project.py'), '--run-dir', str(self.run.root), 'execute', '--sql', '-', *arguments],
                                 capture_output=True, text=True, input=sql, encoding='utf-8')
            return json.loads(out.stdout)
        self.assertEqual(execute("SELECT COUNT(*) AS n FROM site.work WHERE kind = 'rework'\n")['status'], 'ok')
        self.assertEqual(len(execute('SELECT cost FROM site.work', '--limit', '1')['rows']), 1)
        self.assertNotEqual(execute('DELETE FROM site.work')['status'], 'ok')
        # As the check's guide writes it: the shell must not read a quoted column or a `$` in the SQL.
        guide = (SCRIPTS.parents[1] / 'check/references/run.md').read_text(encoding='utf-8')
        self.assertIn("--sql - <<'SQL'", guide)
        self.assertIn('PowerShell', guide)
        if sys.platform == 'win32':
            return
        shell = f'''"{sys.executable}" "{SCRIPTS / 'project.py'}" --run-dir "{self.run.root}" execute --sql - <<'SQL'
SELECT COUNT(*) AS "net sales $(echo no)" FROM site.work
SQL'''
        out = json.loads(subprocess.run(['bash', '-c', shell], capture_output=True, text=True, encoding='utf-8').stdout)
        self.assertIn('net sales $(echo no)', json.dumps(out['columns']))

    def test_a_request_file_under_the_systems_tmp_alias_is_read_and_a_link_of_ones_own_is_not(self):
        # Codex final round 4, the earlier review (2026-12-03), demo-off-script turn 9: `execute
        # /tmp/ticketfuddle-dashboard/2.json` was refused six times, "Use an ordinary local path without symlinks.":
        # on macOS /tmp is the system's link to /private/tmp, so every working folder under /tmp or the temp folder was.
        import json, shutil, subprocess, tempfile, uuid
        import layout
        tmp = Path('/tmp')
        if not tmp.is_symlink():
            self.skipTest('/tmp is no system alias here')
        self.save(self.card())
        folder = tmp / ('atlan-test-' + uuid.uuid4().hex[:8])
        folder.mkdir()
        self.addCleanup(shutil.rmtree, folder, True)
        request = folder / 'q.json'
        request.write_text(json.dumps({'sql': 'SELECT COUNT(*) AS n FROM site.work'}), encoding='utf-8')
        out = subprocess.run([sys.executable, str(SCRIPTS / 'project.py'), '--run-dir', str(self.run.root), 'execute',
                              str(request)], capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(json.loads(out.stdout)['status'], 'ok', out.stdout)
        self.assertFalse(layout.linked(request))
        (folder / 'link').symlink_to(Path(tempfile.gettempdir()), target_is_directory=True)
        self.assertTrue(layout.linked(folder / 'link' / 'q.json'))   # a link someone made is still refused

    def test_edit_metric_reaches_the_embedded_card_notes(self):
        card = self.card()
        card['definition']['extensions']['metrics_agent'] = {'card': {'gotchas': ['rework is not billable'], 'formula': 'x'}}
        self.save(card)
        metrics.edit_metric(self.run, {'name': 'cost', 'changes': [
            {'path': 'extensions.metrics_agent.card.gotchas', 'value': ['rework is billable']}]})
        saved = self.run.read(self.run.context / 'metrics.json')[0]['definition']['extensions']['metrics_agent']['card']
        self.assertEqual(saved['gotchas'], ['rework is billable'])

    def test_metric_is_found_by_its_display_name_or_slug(self):
        card = self.card()
        card['name'] = 'Gross Margin'
        self.save(card)
        for name in ('gross-margin', 'metric:gross-margin', 'GROSS MARGIN'):
            self.run.check_metric({'name': name})
        self.assertIn('metric:Gross Margin', self.run.read(self.run.context / 'candidate-checks.json'))
        with self.assertRaises(ValueError) as refused:
            self.run.check_metric({'name': 'margin'})
        self.assertIn('Saved: metric:Gross Margin', str(refused.exception))

    def test_formula_uses_its_own_parameter_bindings(self):
        card = self.card()
        card['definition'].update(formula='SUM(site.work.cost)',
                                 source={'entity': 'site.work', 'alias': 'work', 'table': 'site.work'})
        card['definition']['examples'][0].update(sql='SELECT SUM(cost) FROM site.work WHERE kind = :kind',
                                               parameters={'kind': 'rework'})
        self.save(card)
        self.run.check_metric({'name': 'cost', 'parameters': {'kind': 'rework'}})
        check = self.run.read(self.run.context / 'candidate-checks.json')['metric:cost']
        self.assertEqual(check['composition']['rows'], [[34.75]])


    def test_scalar_lookup_checks_for_a_second_row_even_with_limit_one(self):
        card = self.card()
        card['definition'].update(formula='site.work.cost', aggregation={'type': 'custom'},
                                 source={'entity': 'site.work', 'alias': 'work', 'table': 'site.work'})
        self.save(card)
        result = self.run.check_metric({'name': 'cost', 'limit': 1})
        self.assertFalse(result['passed'])
        self.assertIn('more than one row', result['errors'][0])
        self.run.check()
        check = self.run.read(self.run.context / 'candidate-checks.json')['metric:cost']
        self.assertEqual(check['status'], 'held')
        self.assertIn('more than one row', check['errors'][0])

    def test_local_and_warehouse_metrics_use_expected_values(self):
        self.save(self.card())
        result = self.run.check_metric({'name': 'cost', 'expected_value': 100})
        self.assertFalse(result['passed'])
        self.assertIn('differs from the expected value', result['errors'][0])
        result = self.run.check_metric({'name': 'cost', 'expected_value': 14.75})
        self.assertEqual(result['rows'], [[14.75]])

        self.run.bind_warehouse('sqlite', 'test-query')
        for number, passed in ((4500000, False), (107000, True)):
            self.run.check_metric({'name': 'cost'})
            result = self.run.check_metric({'name': 'cost', 'result': {'rows': [[number]], 'expected': 107000}})
            self.assertEqual(result['passed'], passed)
