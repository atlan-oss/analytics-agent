import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing

import tests

ROOT = Path(__file__).resolve().parents[2]
ASK = ROOT / 'skills/ask/scripts/ask.py'
PROJECT = ROOT / 'skills/build/scripts/project.py'
CHECK = ROOT / 'skills/check/scripts/check.py'
DEPENDENCIES = all(importlib.util.find_spec(name) for name in ('jsonschema', 'yaml', 'sqlglot'))


class GuidedAsk(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.db = self.root / 'orders.sqlite'
        with closing(sqlite3.connect(self.db)) as con, con:
            con.execute('CREATE TABLE orders (amount INTEGER)')
            con.executemany('INSERT INTO orders VALUES (?)', [(1,), (2,)])

    def cli(self, script, *args, data=None, env=None, status=0):
        return self.command([sys.executable, str(script), *map(str, args)], data, env, status)

    def command(self, args, data=None, env=None, status=0):
        args = [sys.executable if args[0] == 'python3' else args[0], *args[1:]]
        done = subprocess.run(args, cwd=self.root, text=True, capture_output=True,
                              input=json.dumps(data) if data is not None else '', env={
                                  **os.environ, 'BROWSER': 'true', 'DO_NOT_TRACK': '1', **(env or {})}, encoding='utf-8')
        self.assertEqual(status, done.returncode, done.stdout + done.stderr)
        if status:
            return done.stdout + done.stderr
        return json.loads(done.stdout.splitlines()[-1] if args[1] == str(PROJECT) else done.stdout)

    def write(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding='utf-8')

    def build(self, name='Monday', *, store='.atlan-analytics', formula='SUM(amount)', expected=None, tolerance=None):
        run = self.root / '.atlan-analytics' / name
        self.write(run / 'run.json', {'entrypoint': 'project', 'source_root': str(self.root), 'sources': []})
        self.write(run / 'view/state.json', {'moments': [{'kind': 'connect'}]})
        self.write(run / 'view/stopped.json', {'at': '2026-01-01T00:00:00Z'})
        self.cli(PROJECT, '--run-dir', run, 'bind', self.db, '--schema', 'site')
        definition = {'spec_version': '1.0-draft.4', 'version': 1, 'dialect': 'sqlite',
                      'formula': formula, 'aggregation': {'type': 'sum'}, 'output': {'alias': 'sales', 'unit': 'count', 'datatype': 'number'},
                      'source': {'table': 'site.orders', 'entity': 'site.orders', 'alias': 'orders'}, 'mandatory_filters': [],
                      'dimensions': [], 'extensions': {'atlan_analytics': {'by_hand': True}}, 'examples': [{'source': 'authored', 'question': 'What were sales?',
                                                       'sql': 'SELECT SUM(amount) FROM site.orders'}]}
        self.write(run / 'context/metrics.json', [{'source_id': 'sales', 'name': 'Sales', 'display_name': 'Sales', 'description': 'Sales total',
                                                   'definition': definition}])
        request = self.root / 'check.json'
        self.write(request, {'name': 'Sales', **({'expected_value': expected} if expected is not None else {}),
                             **({'expected_tolerance': tolerance} if tolerance is not None else {})})
        checked = self.cli(PROJECT, '--run-dir', run, 'check-metric', request)
        self.write(run / 'interaction.json', {'mode': 'local'})
        if store != '.atlan-analytics':
            (self.root / store).mkdir(exist_ok=True)
            run = run.rename(self.root / store / name)
        return run, checked

    def find(self):
        return self.cli(ASK, 'definitions', 'find', 'sales')

    def test_no_build_keeps_normal_lookup(self):
        self.assertEqual([], self.find()['definitions'])

    def test_a_fresh_ask_reaches_the_checked_number(self):
        _, checked = self.build()
        entry, = self.find()['definitions']
        self.assertEqual(('Sales', 'Sales total', 'passed'), (entry['name'], entry['meaning'], entry['check']))
        self.assertIn('SUM(amount)', entry['sql'])
        answer = self.command(entry['next']['argv'], entry['next']['input'])
        self.assertEqual(checked['rows'], answer['rows'])

    def test_the_next_command_starts_as_the_person_allows_it(self):
        # The full path of this Python asks again although they allowed `python3`: the demo's first answer stopped there (29 December 2026).
        self.build()
        tools = self.root / 'bin'
        tools.mkdir()
        (tools / 'python3').write_text('#!/bin/sh\n', encoding='utf-8')
        (tools / 'python3').chmod(0o755)
        def first(**env):
            return self.command([sys.executable, str(ASK), 'definitions', 'find', 'sales'], env=env)['definitions'][0]['next']['argv'][0]
        self.assertEqual(sys.executable if os.name == 'nt' else 'python3', first(PATH=str(tools), UV_RUN_RECURSION_DEPTH=''))
        self.assertEqual(sys.executable, first(PATH=str(self.root)), 'no python3 there')
        self.assertEqual(sys.executable, first(PATH=str(tools), UV_RUN_RECURSION_DEPTH='1'), "uv's own python3 is not the person's")

    def test_ask_needs_no_packages_for_a_built_metric_with_an_or(self):
        # One such metric ended the lookup for every metric in the project (third review, 2026-12-29).
        run, _ = self.build()
        path = run / 'context/metrics.json'
        metric, = json.loads(path.read_text(encoding='utf-8'))
        either = json.loads(json.dumps(metric))
        either.update(name='Either', display_name='Either', source_id='either', description='Sales of one or two')
        either['definition']['mandatory_filters'] = ['amount = 1 OR amount = 2', 'amount > 0']
        self.write(path, [metric, either])
        found = self.command([sys.executable, '-I', '-S', str(ASK), 'definitions', 'find', 'sales'])
        sql = {item['name']: item['sql'] for item in found['definitions']}
        self.assertEqual({'Sales', 'Either'}, set(sql))
        self.assertIn('(amount = 1 OR amount = 2)', sql['Either'])

    def test_built_answer_refuses_a_failed_composition(self):
        run, _ = self.build()
        entry, = self.find()['definitions']
        path = run / 'context/candidate-checks.json'
        checks = json.loads(path.read_text(encoding='utf-8'))
        checks['metric:Sales']['composition']['status'] = 'failed'
        self.write(path, checks)
        self.assertEqual('held', self.find()['definitions'][0]['check'])
        self.assertIn('Find it again from Ask.', self.command(entry['next']['argv'], entry['next']['input'], status=2))

    def test_rebinding_hides_checks_until_the_same_source_returns(self):
        run, _ = self.build()
        entry, = self.find()['definitions']
        other = self.root / 'other.sqlite'
        with closing(sqlite3.connect(other)) as con, con:
            con.execute('CREATE TABLE orders (amount INTEGER)')
            con.execute('INSERT INTO orders VALUES (900)')
        args = (PROJECT, '--run-dir', run)
        self.cli(*args, 'bind', other, '--schema', 'site')
        self.assertEqual('not run', self.find()['definitions'][0]['check'])
        self.assertIn('Find it again from Ask.', self.command(entry['next']['argv'], entry['next']['input'], status=2))
        plan = subprocess.run([sys.executable, str(PROJECT.with_name('context_contracts.py')), 'check',
                               '--dir', str(run / 'context')], cwd=self.root, text=True, capture_output=True, encoding='utf-8')
        self.assertIn('Run the current metric before publishing', plan.stdout)
        self.cli(*args, 'check')
        self.cli(*args, 'bind', self.db, '--schema', 'site')
        self.assertEqual([[3]], self.command(entry['next']['argv'], entry['next']['input'])['rows'])

    def test_a_check_of_an_earlier_version_belongs_to_the_source_it_ran_on(self):
        run, _ = self.build()
        path = run / 'context/candidate-checks.json'
        checks = json.loads(path.read_text(encoding='utf-8'))
        checks['metric:Sales'].pop('source_id')
        self.write(path, checks)
        self.assertEqual('passed', self.find()['definitions'][0]['check'], 'an older build keeps answering')
        other = self.root / 'other.sqlite'
        with closing(sqlite3.connect(other)) as con, con:
            con.execute('CREATE TABLE orders (amount INTEGER)')
        self.cli(PROJECT, '--run-dir', run, 'bind', other, '--schema', 'site')
        self.assertEqual('not run', self.find()['definitions'][0]['check'])

    def test_a_check_ends_when_the_connection_the_tables_or_their_columns_change(self):
        sys.path.insert(0, str(PROJECT.parent))
        from check_record import source_id
        file = {'kind': 'sqlite', 'path': 'a.sqlite', 'schema': 'site', 'schema_hash': '1', 'tables': ['site.a']}
        host = {'kind': 'warehouse', 'dialect': 'snowflake', 'tool': 'snow', 'via': 'cli', 'profile': 'test'}
        for binding, changes in ((file, ({'schema_hash': '2'}, {'tables': ['site.a', 'site.b']})),
                                 (host, ({'profile': 'live'}, {'server': 'other'}, {'runner': 'other'}))):
            for change in changes:
                self.assertNotEqual(source_id(binding), source_id({**binding, **change}), change)
        self.assertEqual(source_id(host), source_id({**host, 'binds': 'native'}), 'how inputs are passed changes no number')
        self.assertEqual(source_id({**file, 'tables': ['a', 'b']}), source_id({**file, 'tables': ['b', 'a', 'b']}))
        # A guided build records the connection first and names the tool later: both describe one source.
        from check_record import execution_binding
        named = {'execution': {'kind': 'warehouse', 'dialect': 'snowflake', 'tool': 'snow'}}
        one, two = (execution_binding(named, {'warehouse': {'kind': 'snowflake', 'tool': 'snow', 'profile': p}}) for p in ('test', 'live'))
        self.assertNotEqual(source_id(one), source_id(two))

    def test_warehouse_checks_follow_the_tool_and_dialect(self):
        run, _ = self.build()
        args = (PROJECT, '--run-dir', run)
        self.cli(*args, 'bind-warehouse', '--dialect', 'sqlite', '--tool', 'read-one')
        request = {'name': 'Sales'}
        self.cli(*args, 'check-metric', '-', data=request)
        self.cli(*args, 'check-metric', '-', data={**request, 'result': {'rows': [[3]]}})
        self.cli(*args, 'bind-warehouse', '--dialect', 'sqlite', '--tool', 'read-two')
        self.assertEqual('not run', self.find()['definitions'][0]['check'])
        state = run / 'run.json'
        manifest = json.loads(state.read_text(encoding='utf-8'))
        manifest.pop('execution')
        self.write(state, manifest)
        self.write(run / 'state.json', {'warehouse': {'kind': 'sqlite', 'tool': 'read-one', 'binds': 'none'}})
        entry, = self.find()['definitions']
        self.assertEqual('passed', entry['check'])
        self.assertEqual('execute_in_host', self.command(entry['next']['argv'], entry['next']['input'])['status'])

    def test_warehouse_reply_keeps_the_issued_reference(self):
        run, _ = self.build()
        args = (PROJECT, '--run-dir', run)
        self.cli(*args, 'bind-warehouse', '--dialect', 'sqlite', '--tool', 'read-sales')
        request = {'name': 'Sales'}
        reply = {**request, 'result': {'rows': [[3]]}}
        path = run / 'context/candidate-checks.json'
        before = path.read_bytes()
        self.cli(*args, 'check-metric', '-', data={**request, 'expected_value': 100, 'expected_tolerance': 2})
        message = self.cli(*args, 'check-metric', '-', data={**reply, 'expected_value': 3}, status=2)
        self.assertIn('expected_value differs from the issued statement', message)
        self.assertIn('expected_tolerance differs from the issued statement',
                      self.cli(*args, 'check-metric', '-', data={**reply, 'expected_tolerance': 3}, status=2))
        self.assertEqual(before, path.read_bytes())
        self.assertFalse(self.cli(*args, 'check-metric', '-', data=reply)['passed'])
        self.cli(*args, 'check-metric', '-', data={**request, 'expected_value': 4, 'expected_tolerance': 2})
        self.assertTrue(self.cli(*args, 'check-metric', '-', data={**reply, 'expected_value': 4})['passed'])
        self.cli(*args, 'check-metric', '-', data={**request, 'expected_value': None})
        self.assertFalse(self.cli(*args, 'check-metric', '-', data={**reply, 'expected_value': 100})['passed'])

    def test_an_unfinished_query_does_not_grade_as_empty(self):
        result = self.root / 'statement.json'
        empty = self.root / 'empty.json'
        self.write(empty, [])
        manifest = {'schema': {'columns': [{'name': 'sales'}]}}
        for state in ('PENDING', 'RUNNING', 'SUCCEEDED', 'OTHER', ''):
            with self.subTest(state=state):
                self.write(result, {'status': {'state': state}, 'manifest': manifest})
                grade = self.cli(PROJECT.with_name('analytics_eval.py'), 'grade', '--gold', result, '--agent', empty)
                self.assertEqual(int(state == 'SUCCEEDED'), grade['grade']['pass'])
                if state in ('PENDING', 'RUNNING'):
                    self.assertIn('still running', grade['reason'])

    def test_snowflake_statement_status_is_not_a_result(self):
        result = self.root / 'statement.json'
        empty = self.root / 'empty.json'
        self.write(empty, [])
        for response in (
            {'statementStatusUrl': '/api/v2/statements/example'},
            {'result_set': {'code': '333334', 'data': []}},
            {'code': '333334', 'data': []},
        ):
            with self.subTest(response=response):
                self.write(result, response)
                grade = self.cli(PROJECT.with_name('analytics_eval.py'), 'grade', '--gold', empty, '--agent', result)
                self.assertEqual(0, grade['grade']['exec_ok'])
                self.assertIn('still running', grade['reason'])
        self.write(result, {'resultSetMetaData': {'rowType': [{'name': 'sales'}], 'numRows': 0}})
        grade = self.cli(PROJECT.with_name('analytics_eval.py'), 'grade', '--gold', empty, '--agent', result)
        self.assertEqual(1, grade['grade']['pass'])

    def test_opening_a_build_updates_only_the_old_readme_instruction(self):
        run, _ = self.build()
        readme = run / 'README.md'
        old = b'load the `analytics-build` skill (in Claude Code, `/analytics-agent:analytics-build`)'
        current = b'load the `build` skill (in Claude Code, `/analytics-agent:build`)'
        original = b'Notes\r\n' + old + b'\r\nMore notes\r\n'
        readme.write_bytes(original)
        self.cli(PROJECT, '--run-dir', run, 'status')
        self.assertEqual(original.replace(old, current), readme.read_bytes())
        stamp = readme.stat().st_mtime_ns
        self.cli(PROJECT, '--run-dir', run, 'status')
        self.assertEqual(stamp, readme.stat().st_mtime_ns)

    def test_ask_finds_a_legacy_local_build_after_pause_resume_and_sharing(self):
        run, _ = self.build()
        path = run / 'context/candidate-checks.json'
        checks = json.loads(path.read_text(encoding='utf-8'))
        checks['metric:Sales'].pop('source_id', None)
        self.write(path, checks)
        self.write(run / 'interaction.json', {'version': 1, 'mode': 'local', 'focus': None})
        self.cli(PROJECT, '--run-dir', run, 'journey', 'pause')
        self.assertEqual([item['check'] for item in self.find()['definitions']], ['passed'])
        self.cli(PROJECT, '--run-dir', run, 'journey', 'resume')
        self.assertEqual([item['check'] for item in self.find()['definitions']], ['passed'])
        manifest = json.loads((run / 'run.json').read_text(encoding='utf-8'))
        manifest['publication'] = {'workspace_id': 'workspace_example', 'artifacts': []}
        self.write(run / 'run.json', manifest)
        self.assertEqual([item['check'] for item in self.find()['definitions']], ['passed'])

    def test_ask_ranks_passing_matches_before_cutting_to_ten(self):
        run, _ = self.build()
        path = run / 'context/metrics.json'
        checked, = json.loads(path.read_text(encoding='utf-8'))
        held = [{**checked, 'name': f'sales-{n}', 'display_name': f'Sales {n}',
                 'definition': {**checked['definition'], 'review_status': 'rejected'}}
                for n in range(12)]
        self.write(path, [*held, checked])
        found = self.find()['definitions']
        self.assertEqual(len(found), 10)
        self.assertEqual((found[0]['name'], found[0]['check']), ('Sales', 'passed'))

    def test_ask_can_check_a_skipped_metric_and_query_before_using_them(self):
        run, _ = self.build()
        query = {'name': 'sales-detail', 'display_name': 'Sales detail',
                 'definition': {'spec_version': '1.0-draft.1', 'dialect': 'sqlite', 'review_status': 'verified',
                                'question': 'What were sales by amount?', 'sql': 'SELECT amount FROM site.orders'}}
        self.write(run / 'context/queries.json', [query])
        self.write(run / 'context/candidate-checks.json', {})
        found = self.find()['definitions']
        self.assertEqual([item['check'] for item in found], ['not run', 'not run'])
        for item in found:
            next_check = item['next']
            metric = item['kind'] == 'metric'
            self.assertEqual(next_check['argv'][-2:], ['check-metric' if metric else 'check-query', '-'])
            self.assertEqual(next_check['input'], {'name': 'Sales', 'example_index': 0} if metric else {'name': 'sales-detail'})
            self.assertTrue(self.command(next_check['argv'], next_check['input'])['rows'])
        self.assertEqual([item['check'] for item in self.find()['definitions']], ['passed', 'passed'])

    def test_a_mark_that_powershell_adds_before_a_request_is_ignored(self):
        run, _ = self.build()
        done = subprocess.run([sys.executable, str(PROJECT), '--run-dir', str(run), 'check-metric', '-'], cwd=self.root,
                              input=json.dumps({'name': 'Sales'}).encode('utf-8-sig'), capture_output=True)
        self.assertEqual(json.loads(done.stdout.splitlines()[-1]).get('rows'), [[3]], done.stdout + done.stderr)

    def test_publication_plan_holds_a_metric_that_has_not_run(self):
        run, _ = self.build()
        self.write(run / 'context/candidate-checks.json', {})
        script = PROJECT.with_name('context_contracts.py')
        done = subprocess.run([sys.executable, str(script), 'check', '--dir', str(run / 'context')],
                              cwd=self.root, text=True, capture_output=True, encoding='utf-8')
        plan = json.loads(done.stdout)
        self.assertIn('Run the current metric before publishing', str(plan.get('first_refusals')))

    def test_a_metric_the_workspace_already_has_needs_no_run_to_be_reused(self):
        run, _ = self.build()
        body, = json.loads((run / 'context/metrics.json').read_text(encoding='utf-8'))
        self.write(run / 'context/existing.json', [{**body, 'id': 'metric_1', 'kind': 'metric'}])
        self.write(run / 'context/candidate-checks.json', {})
        script = PROJECT.with_name('context_contracts.py')
        done = subprocess.run([sys.executable, str(script), 'check', '--dir', str(run / 'context')],
                              cwd=self.root, text=True, capture_output=True, encoding='utf-8')
        self.assertNotIn('Run the current metric', done.stdout)
        plan = json.loads((run / 'context/plan.json').read_text(encoding='utf-8'))
        self.assertEqual([(m['action'], m['ok']) for m in plan['metrics']], [('reuse', True)], done.stdout)

    def test_privacy_describes_what_sharing_a_scored_check_sends(self):
        guided = (ROOT / 'PRIVACY.md').read_text(encoding='utf-8').split('## Guided builds', 1)[1].split('## Usage events', 1)[0]
        self.assertIn('scored check', guided)
        for field in ('recorded answers', 'SQL', 'scores', 'context', 'workspace', 'access'):
            self.assertIn(field, guided)

    def test_a_saved_query_returns_from_a_build_saved_to_trident(self):
        run, _ = self.build()
        self.write(run / 'interaction.json', {'mode': 'active'})
        manifest = json.loads((run / 'run.json').read_text(encoding='utf-8'))
        query = {'name': 'sales-detail', 'display_name': 'Sales detail', 'description': 'Sales by amount',
                 'definition': {'spec_version': '1.0-draft.1', 'dialect': 'sqlite', 'review_status': 'verified',
                                'question': 'What were sales by amount?', 'sql': 'SELECT amount FROM site.orders'}}
        self.write(run / 'context/queries.json', [query])
        request = self.root / 'query.json'
        self.write(request, {'name': query['name']})
        checked = self.cli(PROJECT, '--run-dir', run, 'check-query', request)
        checks = json.loads((run / 'context/candidate-checks.json').read_text(encoding='utf-8'))
        manifest['publication'] = {'workspace_id': 'workspace_example', 'artifacts': [
            {'kind': 'sql_query', 'name': 'sales-detail', 'id': 'sql_query_example',
             'definition_hash': checks['sql_query:sales-detail']['definition_hash']}]}
        self.write(run / 'run.json', manifest)
        result = self.cli(ASK, 'definitions', 'find', 'sales detail')
        entry = next(d for d in result['definitions'] if d['kind'] == 'sql_query')
        answer = self.command(entry['next']['argv'], entry['next']['input'])
        self.assertEqual(checked['rows'], answer['rows'])

    def test_the_newest_passing_build_wins_and_the_held_build_is_visible(self):
        self.build('Older', store='.atlan-metrics')
        self.build('Newer', formula='SUM(amount) * 2')
        self.build('Held', expected=40)
        found = self.find()['definitions']
        self.assertEqual(['Newer', 'Older', 'Held'], [d['build'] for d in found])
        self.assertIn('expected value', found[-1]['reason'])
        self.assertNotIn('next', found[-1])

    def test_an_earlier_plugin_build_and_a_conflicting_kept_rule_both_appear(self):
        _, checked = self.build('Earlier', store='.atlan-metrics')
        self.write(self.root / '.atlan-analytics/definitions.json', {'definitions': [
            {'name': 'Sales', 'meaning': 'Number of orders', 'sql': 'SELECT COUNT(*) FROM orders'}]})
        rule, metric = self.find()['definitions']
        self.assertEqual('Earlier', metric['build'])
        self.assertIn('COUNT(*)', rule['sql'])
        self.assertIn('SUM(amount)', metric['sql'])
        self.assertEqual(checked['rows'], self.command(metric['next']['argv'], metric['next']['input'])['rows'])

    def test_a_formatted_expected_value_can_hold_or_pass_a_check(self):
        from test_local_project import Project

        for index, (expected, number, tolerance, passed) in enumerate([
            ('1.2M', 1203456, None, True), ('1.2M', 1220000, 1, True), ('1.2M', 1280000, 90000, True),
            ('1.2M', 1280000, None, False), ('63.4%', 0.634, None, True), ('63.4%', 63.4, None, True),
            ('63.4%', 63.4, 0, False), ('(80)', -80, None, True), ('£30,084', 30084, None, True),
            ('1.234,50 €', 1234.50, None, True), ('0.5%', 0.5, None, True),
            (3, 4, 1, True), (3, 4, 0, False),
        ]):
            with self.subTest(expected=expected, number=number, tolerance=tolerance):
                run, check = self.build(str(index), formula=f'SUM(amount) * 0 + {number}',
                                        expected=expected, tolerance=tolerance)
                if passed:
                    self.assertEqual([[number]], check['rows'])
                    if expected == '0.5%':
                        self.assertIn("can't be compared", check.get('reason', ''))
                else:
                    self.assertIn('expected value', check['errors'][0])
                project = Project(run)
                project.bind_warehouse('sqlite', 'test-query')
                body = {'name': 'Sales', 'expected_value': expected,
                        **({'expected_tolerance': tolerance} if tolerance is not None else {})}
                project.check_metric(body)
                result = project.check_metric({**body, 'result': {'rows': [[number]]}})
                self.assertEqual(passed, result['passed'])
                if expected == '0.5%':
                    self.assertIn("can't be compared", result.get('reason', ''))

    def test_accuracy_keeps_query_labels_that_look_like_written_numbers(self):
        gold, answer = self.root / 'gold.json', self.root / 'answer.json'
        for path in (gold, answer):
            self.write(path, {'columns': ['band', 'count'], 'rows': [['5M', 3], ['10k', 9]]})
        graded = self.cli(PROJECT.with_name('analytics_eval.py'), 'grade', '--gold', gold, '--agent', answer)
        self.assertEqual(1, graded['grade']['pass'])

    def test_accuracy_preserves_whole_numbers_with_leading_zeroes_as_codes(self):
        gold, answer = self.root / 'gold.json', self.root / 'answer.json'
        for expected, actual, passed in [('00123', '123', 0), ('00123', 123, 0), ('123', 123, 1),
                                         ('0', 0, 1), ('-0', 0, 1), ('0.5', 0.5, 1), ('00.5', 0.5, 1)]:
            with self.subTest(expected=expected, actual=actual):
                self.write(gold, {'columns': ['code'], 'rows': [[expected]]})
                self.write(answer, {'columns': ['code'], 'rows': [[actual]]})
                graded = self.cli(PROJECT.with_name('analytics_eval.py'), 'grade', '--gold', gold, '--agent', answer)
                self.assertEqual(passed, graded['grade']['pass'])

    def dashboard(self, run, *, count=0):
        if not DEPENDENCIES:
            self.skipTest('needs the metrics engine dependencies (sqlglot, PyYAML, jsonschema)')
        program = """
import json
from pathlib import Path
import sys
from metrics_agent.dashboard import translate
from power_bi_project import project, visual

run, count = Path(sys.argv[1]), int(sys.argv[2])
engine = run / 'engine'
source = project(run / 'shop', [visual('Sales')], {'amount': 'double'}, {'Sales': 'SUM(Orders[amount])'})
translate({'path': str(source), 'folder': str(engine), 'tool': 'powerbi', 'dialect': 'sqlite'})
facts = json.loads((engine / 'bi_facts.json').read_text())
unit = next(u for u in facts['usage'] if '::number::' not in u['unit_id'])
(engine / 'verified_queries.json').write_text(json.dumps({'objects': [
    {'vq_id': 'sales', 'provenance': {'lane': 'bi', 'bi': {'unit_id': unit['unit_id']}}}]}))
path = run / 'context/metrics.json'
base, = json.loads(path.read_text())
cards, bodies = [], []
definitions = [(f'Sales {i:02}', 'SUM(missing)' if i == 10 else 'SUM(amount)', []) for i in range(count)] if count else [
    ('Sales', 'SUM(amount)', []), ('Changed', 'SUM(amount) * 2', []), ('Filtered', 'SUM(amount)', ['amount > 1'])]
for name, formula, filters in definitions:
    cards.append({'source_id': name, 'name': name, 'sql': 'site.orders', 'formula': formula, 'output': {'alias': 'sales'},
                  'mandatory_filters': filters, 'bi_definitions': [{'measure': 'Sales', 'statements': ['sales']}],
                  'provenance': {'derived_from': ['sales']}})
    bodies.append({**base, 'name': name, 'display_name': name, 'source_id': name,
                   'definition': {**base['definition'], 'formula': formula, 'mandatory_filters': filters,
                                  'provenance': {'source': 'dashboard', 'proposed_by': 'test', 'derived_from': ['sales']}}})
path.write_text(json.dumps(bodies))
(engine / 'metric_cards.json').write_text(json.dumps({'metrics': cards}))
(engine / 'verified_queries.bi.json').write_text(json.dumps({'objects': [{
    'vq_id': 'sales', 'witness': {'result': 'pass', 'sample': [[2]]},
    'provenance': {'bi': {'visual': 'Sales chart'}}}]}))
meta = run / 'run.json'
meta.write_text(json.dumps({**json.loads(meta.read_text()), 'engine_run': str(engine)}))
"""
        env = {'PYTHONPATH': os.pathsep.join(map(str, (ROOT / 'engine/src', ROOT / 'engine/tests')))}
        subprocess.run([sys.executable, '-c', program, str(run), str(count)], env={**os.environ, **env},
                       check=True, capture_output=True)
        return env

    def test_dashboard_totals_are_checked_on_the_bound_data(self):
        run, _ = self.build()
        env = self.dashboard(run)
        result = self.cli(PROJECT, '--full', '--run-dir', run, 'check-all', env=env)
        self.assertEqual(2, result['passed'])
        self.assertEqual('Differs from the dashboard\'s own formula: 6 here, 3 there', result['failed'][0]['reason'])
        checks = json.loads((run / 'context/candidate-checks.json').read_text(encoding='utf-8'))
        self.assertEqual('same', checks['metric:Sales']['dashboard_total']['status'])
        self.assertEqual('unpaired', checks['metric:Filtered']['dashboard_total']['status'])
        # Its chart's own figure was compared all the same, so the page doesn't also say that nothing could be.
        self.write(run / 'engine/merged_metrics.json', {'metrics': [{'name': 'Filtered', 'sources': []}]})
        shown = "import json, sys; sys.path.insert(0, sys.argv[1]); import side_page; print(json.dumps(side_page.snapshot(sys.argv[2])['metrics']))"
        metrics = {m['name']: m for m in self.command([sys.executable, '-c', shown, str(PROJECT.parent), str(run)], env=env)}
        self.assertEqual('Sales chart', metrics['Filtered']['tile']['name'])
        self.assertNotIn('dashboard_reason', metrics['Filtered'])

    def edit(self, run, name, formula, env):
        request = self.root / 'edit.json'
        self.write(request, {'name': name, 'changes': [{'path': 'formula', 'value': formula}]})
        return self.cli(ROOT / 'skills/analytics-toolkit/scripts/toolkit.py', 'metrics', 'edit', '--run-dir', run, request, env=env)

    def test_a_rule_changed_on_purpose_may_differ_from_the_dashboard(self):
        run, _ = self.build()
        env = self.dashboard(run)
        args = (PROJECT, '--full', '--run-dir', run)
        self.cli(*args, 'check-all', env=env)
        self.assertEqual([3, 30], self.edit(run, 'Sales', 'SUM(amount) * 10', env)['checked'])
        self.assertTrue(self.cli(*args, 'check-dashboard', '-', data={}, env=env)['done'])
        checks = json.loads((run / 'context/candidate-checks.json').read_text(encoding='utf-8'))
        self.assertEqual({'status': 'unpaired', 'reason': 'You changed its rule, so it no longer has to match the dashboard.'},
                         checks['metric:Sales']['dashboard_total'])
        found = {item['name']: item['check'] for item in self.find()['definitions']}
        self.assertEqual('passed', found['Sales'])
        # A second change, and running it again, stay the person's own.
        self.edit(run, 'Sales', 'SUM(amount) * 100', env)
        self.assertNotIn('Sales', [f['name'] for f in self.cli(*args, 'check-all', env=env)['failed']])

    def test_a_correction_is_compared_with_the_dashboard_again(self):
        run, _ = self.build()
        env = self.dashboard(run)
        args = (PROJECT, '--full', '--run-dir', run)
        self.cli(*args, 'check-all', env=env)
        for formula, status in (('SUM(amount) * 3', 'different'), ('SUM(amount)', 'same')):
            self.edit(run, 'Changed', formula, env)
            self.assertEqual('held', next(item['check'] for item in self.find()['definitions'] if item['name'] == 'Changed'))
            result = self.cli(*args, 'check-dashboard', '-', data={}, env=env)
            self.assertEqual(status, result['dashboard_totals']['metric:Changed']['status'])
        check = json.loads((run / 'context/candidate-checks.json').read_text(encoding='utf-8'))['metric:Changed']
        self.assertEqual(('example_executed', []), (check['status'], check['errors']))

    def test_a_difference_stays_until_it_is_compared_or_meant(self):
        run, _ = self.build()
        env = self.dashboard(run)
        args = (PROJECT, '--full', '--run-dir', run)
        toolkit = (ROOT / 'skills/analytics-toolkit/scripts/toolkit.py', 'metrics', 'edit', '--run-dir', run)
        self.cli(*args, 'check-all', env=env)
        request = self.root / 'edit.json'
        self.write(request, {'name': 'Changed', 'changes': [{'path': 'mandatory_filters', 'value': ['amount > 1']}]})
        self.cli(*toolkit, request, env=env)
        result = self.cli(*args, 'check-dashboard', '-', data={}, env=env)
        self.assertEqual('unpaired', result['dashboard_totals']['metric:Changed']['status'])
        changed = lambda: next(item for item in self.find()['definitions'] if item['name'] == 'Changed')  # noqa: E731
        self.assertEqual('held', changed()['check'])
        self.assertIn("can't be compared", changed()['reason'])
        self.write(request, {'name': 'Changed', 'differs_on_purpose': True})
        self.cli(*toolkit, request, env=env)
        self.assertEqual('passed', changed()['check'])

    def test_save_uses_both_dashboard_comparisons_and_keeps_finished_builds(self):
        run, _ = self.build()
        env = self.dashboard(run)
        args = (PROJECT, '--full', '--run-dir', run)
        self.cli(*args, 'check-all', env=env)
        question = self.cli(*args, 'question', 'save')['question']
        self.assertIn("the 3 dashboard metrics give the same number as their tiles' formulas (2 of 3 do)", ' '.join(question.split()))
        self.assertIn('2 of 3 match the dashboard', question)
        self.assertNotIn("Same total as the dashboard's own formula", question)

        checks_path = run / 'context/candidate-checks.json'
        checks = json.loads(checks_path.read_text(encoding='utf-8'))
        for check in checks.values():
            check.pop('dashboard_total')
        checks['metric:Changed'].update(status='example_executed', errors=[])
        self.write(checks_path, checks)
        waiting = self.cli(*args, 'question', 'save', status=2)
        self.assertIn('PROJECT check-dashboard -', waiting)
        for stage in ('preview', 'publish', 'ready'):
            self.cli(*args, 'progress', '--stage', stage, '--status', 'complete')
            old_question = self.cli(*args, 'question', 'save')['question']
            self.assertIn('all passed', old_question)
            self.assertIn('1 of 3 match the dashboard', old_question)

    def test_a_metric_that_differed_is_compared_again_when_it_runs_again(self):
        run, _ = self.build()
        env = self.dashboard(run)
        args = (PROJECT, '--full', '--run-dir', run)
        self.cli(*args, 'check-all', env=env)
        path, request = run / 'context/candidate-checks.json', self.root / 'again.json'
        self.write(request, {'name': 'Changed'})
        self.cli(*args, 'check-metric', request, env=env)
        check = json.loads(path.read_text(encoding='utf-8'))['metric:Changed']
        self.assertEqual({'status': 'again'}, check.get('dashboard_total'))
        entry, = [item for item in self.cli(ASK, 'definitions', 'find', 'changed')['definitions'] if item['name'] == 'Changed']
        self.assertEqual('held', entry['check'])
        self.assertIn('Compare it again with PROJECT check-dashboard.', entry['reason'])
        request = {'key': 'metric:Changed', 'definition_hash': check['definition_hash']}
        self.assertIn('Find it again from Ask.', self.cli(*args, 'built-answer', '-', data=request, status=2, env=env))
        plan = subprocess.run([sys.executable, str(PROJECT.with_name('context_contracts.py')), 'check',
                               '--dir', str(run / 'context')], cwd=self.root, text=True, capture_output=True, encoding='utf-8')
        self.assertIn('Compare it again with PROJECT check-dashboard.', plan.stdout)
        self.assertIn('PROJECT check-dashboard -', self.cli(*args, 'question', 'save', status=2))
        self.cli(PROJECT, '--run-dir', run, 'check-dashboard', '-', data={}, env=env)
        again = json.loads(path.read_text(encoding='utf-8'))['metric:Changed']
        self.assertEqual(('held', 'different'), (again['status'], again['dashboard_total']['status']))

    def test_a_build_without_a_dashboard_says_nothing_about_one(self):
        run, _ = self.build()
        self.cli(PROJECT, '--run-dir', run, 'check-all')
        self.assertNotIn('dashboard_total', json.loads((run / 'context/candidate-checks.json').read_text(encoding='utf-8'))['metric:Sales'])

    def test_a_missing_dashboard_input_does_not_stop_check_all(self):
        run, _ = self.build()
        env = self.dashboard(run)
        (run / 'engine/verified_queries.json').unlink()
        args = (PROJECT, '--full', '--run-dir', run)
        checked = self.cli(*args, 'check-all', env=env)
        self.assertEqual(3, checked['passed'])
        self.assertIn('all passed', self.cli(*args, 'question', 'save')['question'])
        checks = json.loads((run / 'context/candidate-checks.json').read_text(encoding='utf-8'))
        self.assertIn('reason', checks['metric:Sales']['dashboard_total'])

    def test_structure_keeps_the_dashboard_verdict_only_for_the_same_definition(self):
        run, _ = self.build()
        env = self.dashboard(run)
        args = (PROJECT, '--full', '--run-dir', run)
        self.cli(*args, 'check-all', env=env)
        path = run / 'context/candidate-checks.json'
        before = json.loads(path.read_text(encoding='utf-8'))['metric:Changed']
        self.cli(*args, 'check', env=env)
        after = json.loads(path.read_text(encoding='utf-8'))['metric:Changed']
        self.assertEqual(before['dashboard_total'], after['dashboard_total'])
        self.assertEqual(before['errors'], after['errors'])
        self.assertEqual('held', after['status'])

        metrics = run / 'context/metrics.json'
        items = json.loads(metrics.read_text(encoding='utf-8'))
        next(item for item in items if item['name'] == 'Changed')['definition']['formula'] = 'SUM(amount)'
        self.write(metrics, items)
        self.cli(*args, 'check', env=env)
        after = json.loads(path.read_text(encoding='utf-8'))['metric:Changed']
        self.assertNotIn('dashboard_total', after)
        self.assertEqual([], after['errors'])

    def test_warehouse_totals_retry_the_failed_group_and_resume(self):
        from test_local_project import Project

        run, _ = self.build()
        env = self.dashboard(run, count=30)
        args = (PROJECT, '--full', '--run-dir', run)
        self.cli(*args, 'bind-warehouse', '--dialect', 'sqlite', '--tool', 'test-query')
        metrics = json.loads((run / 'context/metrics.json').read_text(encoding='utf-8'))
        project = Project(run)
        for item in metrics:
            project.check_metric({'name': item['name']})
            result = project.check_metric({'name': item['name'], 'result': {'rows': [[3]]}})
            self.assertTrue(result['passed'])

        def comparison(data):
            return self.cli(PROJECT, '--run-dir', run, 'check-dashboard', '-', data=data, env=env)

        plan = comparison({})
        self.assertEqual('execute_in_host', plan['status'])
        self.assertEqual(2, len(plan['statements']))
        self.assertEqual(plan['plan_id'], comparison({})['plan_id'])
        asked = set()
        iterations = 0
        with closing(sqlite3.connect(':memory:')) as con:
            con.execute('ATTACH DATABASE ? AS site', (str(self.db),))
            while not plan['done']:
                results = {}
                for key, statement in plan['statements'].items():
                    sql = statement['sql']
                    self.assertEqual('execute_in_host', statement['status'])
                    self.assertNotIn('CAST(', sql.upper())
                    self.assertLessEqual(sql.count('UNION ALL'), 24)
                    self.assertLessEqual(len(sql), 12000)
                    self.assertIn('\n) AS metric', sql)
                    try:
                        rows = con.execute(sql).fetchall()
                    except sqlite3.OperationalError as exc:
                        results[key] = {'error': str(exc)}
                    else:
                        self.assertTrue(asked.isdisjoint(row[0] for row in rows))
                        asked.update(row[0] for row in rows)
                        results[key] = {'rows': rows}
                plan = comparison({'plan_id': plan['plan_id'], 'results': results})
                self.assertEqual(plan.get('plan_id'), comparison({}).get('plan_id'))
                self.assertTrue(plan['next'])
                iterations += 1
                self.assertLess(iterations, 7)
        self.assertEqual(29, len(asked))
        checks = json.loads((run / 'context/candidate-checks.json').read_text(encoding='utf-8'))
        self.assertEqual("can't be compared", checks['metric:Sales 10']['dashboard_total']['status'])
        self.assertEqual(29, sum(c.get('dashboard_total', {}).get('status') == 'same' for c in checks.values()))

    def test_a_warehouse_dashboard_hold_survives_retries_and_unavailable_results(self):
        run, _ = self.build()
        env = self.dashboard(run)
        args = (PROJECT, '--full', '--run-dir', run)
        self.cli(*args, 'bind-warehouse', '--dialect', 'sqlite', '--tool', 'test-query')
        request = {'name': 'Changed'}

        def run_check(value):
            self.cli(*args, 'check-metric', '-', data=request, env=env)
            return self.cli(*args, 'check-metric', '-', data={**request, 'result': {'rows': [[value]]}}, env=env)

        def compare(data):
            return self.cli(*args, 'check-dashboard', '-', data=data, env=env)

        def reply(value):
            plan = compare({})
            self.assertEqual(plan['plan_id'], compare({})['plan_id'])
            return compare({'plan_id': plan['plan_id'], 'results': {'1': value}})

        def found():
            return self.cli(ASK, 'definitions', 'find', 'changed')['definitions'][0]

        run_check(6)
        self.assertEqual('different', reply({'rows': [['m1', 6, 3]]})['dashboard_totals']['metric:Changed']['status'])
        self.assertFalse(run_check(6)['passed'])
        self.assertEqual('held', found()['check'])
        reply({'error': 'Comparison query failed'})
        self.assertIn('query failed', found()['reason'])
        self.assertFalse(run_check(3)['passed'])
        reply({'rows': [['m1', 3, 3]]})
        self.assertEqual('passed', found()['check'])

    def test_a_warehouse_retry_rejects_the_previous_comparison_plan(self):
        run, _ = self.build()
        env = self.dashboard(run)
        args = (PROJECT, '--full', '--run-dir', run)
        self.cli(*args, 'bind-warehouse', '--dialect', 'sqlite', '--tool', 'test-query')
        request = {'name': 'Changed'}
        previous = None
        for value, expected in ((6, 'different'), (3, 'same')):
            self.cli(*args, 'check-metric', '-', data=request, env=env)
            self.cli(*args, 'check-metric', '-', data={**request, 'result': {'rows': [[value]]}}, env=env)
            plan = self.cli(*args, 'check-dashboard', '-', data={}, env=env)
            if previous:
                stale = self.cli(*args, 'check-dashboard', '-', data=previous, status=2, env=env)
                self.assertIn('Use the current plan_id', stale)
            previous = {'plan_id': plan['plan_id'], 'results': {'1': {'rows': [['m1', value, 3]]}}}
            result = self.cli(*args, 'check-dashboard', '-', data=previous, env=env)
            self.assertEqual(expected, result['dashboard_totals']['metric:Changed']['status'])

    def test_ask_skips_a_build_root_it_cannot_list(self):
        self.build(store='.atlan-metrics')
        (self.root / '.atlan-analytics').mkdir(exist_ok=True)
        program = """
from pathlib import Path
import runpy
import sys
from unittest.mock import patch

real = Path.iterdir
def list_folder(path):
    if path.name == '.atlan-analytics':
        raise PermissionError('test: folder cannot be listed')
    return real(path)

sys.path.insert(0, str(Path(sys.argv[1]).parent))
sys.argv = sys.argv[1:]
with patch.object(Path, 'iterdir', list_folder):
    runpy.run_path(sys.argv[0], run_name='__main__')
"""
        result = self.command([sys.executable, '-c', program, str(ASK), 'definitions', 'find', 'sales'])
        self.assertEqual(['Sales'], [d['name'] for d in result['definitions']])

    def test_a_remembered_member_workspace_is_proposed(self):
        self.write(self.root / '.atlan/share.json', {'workspace_id': 'member'})
        result = self.cli(CHECK, 'workspaces', '--from', '-', data={
            'personal_workspace_id': 'own', 'items': [
                {'id': 'member', 'display_name': 'Project workspace', 'can_manage': False},
                {'id': 'own', 'display_name': 'Personal'},
                {'id': 'admin', 'display_name': 'Shared workspace', 'can_manage': True}]})
        self.assertEqual(['member', 'own', 'admin'], result['workspaces'])
        self.assertIn('name another', result['question'])
