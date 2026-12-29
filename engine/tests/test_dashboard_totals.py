"""Plan dashboard parity from stored identities, then compare independently obtained totals."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

import plain_pytest  # noqa: F401  this copy's engine, or a skip where its packages are missing
from packages import environment
from power_bi_project import project, visual


class DashboardTotals(unittest.TestCase):
    def test_totals_follow_source_ids_and_do_not_use_the_card_formula_as_reference(self):
        from metrics_agent.dashboard import judge, totals, translate

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            run = root / 'run'
            source = project(root / 'shop', [visual('Sales', 'region'), visual('Units')],
                             {'region': 'string', 'amount': 'double'},
                             {'Sales': 'SUM(Orders[amount])', 'Units': 'COUNTROWS(Orders)'})
            translate({'path': str(source), 'folder': str(run), 'tool': 'powerbi', 'dialect': 'sqlite'})
            facts = json.loads((run / 'bi_facts.json').read_text(encoding='utf-8'))
            usage = [u for u in facts['usage'] if '::number::' not in u['unit_id']]
            facts['usage'] = usage
            (run / 'bi_facts.json').write_text(json.dumps(facts), encoding='utf-8')
            source_units = {u['measures'][0]: u['unit_id'] for u in usage}
            statements = {'q-sales': 'Sales', 'q-units': 'Units'}
            queries = [{'vq_id': ident, 'provenance': {'lane': 'bi', 'bi': {'unit_id': source_units[name]}}}
                       for ident, name in statements.items()]
            card = {'name': 'Same label', 'sql': 'site.orders t', 'formula': 'SUM(t.amount)',
                    'bi_definitions': [{'measure': 'Sales', 'statements': ['q-sales']}],
                    'provenance': {'derived_from': ['q-sales']}}
            cards = [
                {**card, 'source_id': 'same'},
                {**card, 'source_id': 'changed', 'formula': 'SUM(t.amount) * 2'},
                {**card, 'source_id': 'filtered', 'mandatory_filters': ["t.region = 'N'"]},
                {**card, 'source_id': 'parameter', 'parameters': [{'name': 'region'}]},
                {**card, 'source_id': 'multiple', 'provenance': {'derived_from': list(statements)},
                 'bi_definitions': card['bi_definitions'] + [{'measure': 'Units', 'statements': ['q-units']}]},
                {**card, 'source_id': 'history', 'provenance': {'derived_from': ['history']}, 'bi_definitions': []},
            ]
            (run / 'verified_queries.json').write_text(json.dumps({'objects': queries}), encoding='utf-8')
            (run / 'metric_cards.json').write_text(json.dumps({'metrics': cards}), encoding='utf-8')
            before = {p: p.read_bytes() for p in run.iterdir() if p.is_file()}
            planned = totals(run)
            done = subprocess.run([sys.executable, '-m', 'metrics_agent.dashboard', 'totals', '--run', str(run)],
                                  capture_output=True, text=True, check=True, env=environment())
            self.assertEqual('', done.stderr)
            self.assertEqual({'ok': True, **planned}, json.loads(done.stdout))
            self.assertEqual(before, {p: p.read_bytes() for p in run.iterdir() if p.is_file()})
            self.assertEqual(['same', 'changed'], [p['source_id'] for p in planned['pairs']])
            self.assertEqual({
                'filtered': 'The metric uses a filter the dashboard number does not have.',
                'parameter': 'The metric or the dashboard number uses a parameter.',
                'multiple': 'The metric comes from several dashboard formulas.',
            }, {m['source_id']: m['reason'] for m in planned['unpaired']})
            with closing(sqlite3.connect(':memory:')) as db:
                db.executescript("ATTACH ':memory:' AS site; CREATE TABLE site.orders(region TEXT, amount REAL);"
                                 "INSERT INTO site.orders VALUES ('N', 5), ('S', 8), (NULL, 3);")
                def execute(sql):
                    return {'rows': db.execute(sql).fetchall()}

                same, changed = (judge(execute(p['metric_sql']), execute(p['dashboard_sql'])) for p in planned['pairs'])
            self.assertEqual({'status': 'same'}, same)
            self.assertEqual({'status': 'different', 'metric': 32, 'dashboard': 16}, changed)

    def test_judge_checks_shape_and_compares_only_finite_numbers(self):
        from metrics_agent.dashboard import judge

        def result(value):
            return {'rows': [{'total': value}]}

        self.assertEqual({'status': 'same'}, judge(result('1.234000001'), result('1.234')))
        self.assertEqual('different', judge(result('1.234000003'), result('1.234'))['status'])
        self.assertEqual('different', judge(result(10**20), result(10**20 + 1))['status'])
        self.assertEqual('different', judge(result('0.0000000001'), result(0))['status'])
        for bad in ({'rows': []}, {'rows': [[1], [2]]}, {'rows': [[1, 2]]}, {'error': 'query failed'},
                    result(None), result('nan'), result(True), result('unknown')):
            with self.subTest(result=bad):
                self.assertEqual("can't be compared", judge(result(1), bad)['status'])

    def test_cli_uses_one_json_reply_for_success_and_bad_input(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            results = root / 'results.json'
            results.write_text('{"metric":{"rows":[[1]]},"dashboard":{"rows":[[1.0]]}}', encoding='utf-8')
            malformed = root / 'malformed.json'
            malformed.write_text('{', encoding='utf-8')
            missing_key = root / 'missing-key.json'
            missing_key.write_text('{"metric":{"rows":[[1]]}}', encoding='utf-8')

            def cli(*args):
                return subprocess.run([sys.executable, '-m', 'metrics_agent.dashboard', *map(str, args)],
                                      capture_output=True, text=True, env=environment())

            done = cli('judge', results)
            self.assertEqual((0, '', {'ok': True, 'status': 'same'}),
                             (done.returncode, done.stderr, json.loads(done.stdout)))
            for args in ([], [malformed], [missing_key], ['totals'], ['totals', '--run', root],
                         ['judge'], ['judge', malformed], ['judge', missing_key], ['judge', root / 'absent']):
                with self.subTest(args=args):
                    done = cli(*args)
                    self.assertEqual((1, ''), (done.returncode, done.stderr))
                    reply = json.loads(done.stdout)
                    self.assertEqual({'ok', 'error'}, reply.keys())
                    self.assertIs(reply['ok'], False)
                    self.assertTrue(reply['error'].endswith('.'))

    def test_importing_judge_needs_neither_sqlglot_nor_yaml(self):
        program = """
import sys
from metrics_agent.dashboard import judge
assert judge({'rows': [[1]]}, {'rows': [[1]]}) == {'status': 'same'}
assert not {'sqlglot', 'yaml'} & sys.modules.keys()
"""
        done = subprocess.run([sys.executable, '-c', program], capture_output=True, text=True, env=environment())
        self.assertEqual((0, '', ''), (done.returncode, done.stdout, done.stderr))


if __name__ == '__main__':
    unittest.main()
