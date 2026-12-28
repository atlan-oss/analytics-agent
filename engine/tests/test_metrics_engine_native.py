"""BI units over a native query: one source per table, and the member filters it can carry."""
import importlib.util
from pathlib import Path
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / 'src'
DEPENDENCIES = all(importlib.util.find_spec(name) for name in ('sqlglot', 'yaml', 'jsonschema', 'duckdb'))

if DEPENDENCIES:
    sys.path.insert(0, str(ENGINE))
    import duckdb
    import yaml
    from metrics_agent.lib import evidence
    from metrics_agent.lib import rules as R
    from metrics_agent.plugs.readers import bicompile
    from metrics_agent.stages import a2_question_units as a2

NATIVE_SQL = 'SELECT region, amount, amount * 2 AS doubled FROM retail.fct_sales'
ROWS = [('north', 10), ('north', 30), ('south', 20), ('east', 20), ('west', 5), (None, 50)]


def native_unit(filters, **extra):
    return {'unit_id': 'u', 'warehouse_tables': ['retail.fct_sales'], 'group_by': ['region'],
            'measures': [{'name': 'Avg Amount', 'aggregation': None, 'formula_language': 'dax',
                          'formula': 'AVERAGE(Sales[Amount])'}],
            'filters': filters, 'join_graph': [],
            'native_source': {'logical': 'Sales', 'sql': NATIVE_SQL,
                              'columns': {'Region': 'region', 'Amount': 'amount', 'Doubled': 'doubled'}},
            **extra}


def top_n(population='filtered', n=2):
    return {'scope': 'visual', 'stage': 'dimension', 'column': 'region', 'op': 'top_n',
            'table': 'retail.fct_sales',
            'value': {'n': n, 'by': '[Avg Amount]', 'direction': 'desc', 'ties': True,
                      'population': population, 'empty_members': 'excluded'}}


@unittest.skipUnless(DEPENDENCIES, 'needs the metrics engine dependencies (sqlglot, PyYAML, jsonschema, duckdb)')
class NativeSourceBindingTest(unittest.TestCase):
    def test_a_native_query_over_a_physical_table_is_the_source_of_a_unit_without_measures(self):
        tables = [{'name': 'db.marts.accounts', 'logical_name': 'Accounts',
                   'source_lineage': {'object': 'accounts', 'native_sql': 'SELECT 1'}}]
        logical_of = a2._logical_of(tables, {'accounts': {'sql': 'SELECT 1'}})
        self.assertEqual(logical_of, {'db.marts.accounts': 'accounts'})
        self.assertEqual(a2._native_for([], {}, {'accounts': 'native'}, ['db.marts.accounts'],
                                        logical_of), 'native')

    def test_two_native_queries_over_one_object_keep_the_physical_binding(self):
        tables = [{'name': 'db.marts.accounts', 'logical_name': 'Open',
                   'source_lineage': {'native_sql': 'SELECT 1'}},
                  {'name': 'db.marts.accounts', 'logical_name': 'Closed',
                   'source_lineage': {'native_sql': 'SELECT 2'}}]
        logical_of = a2._logical_of(tables, {'open': {}, 'closed': {}})
        self.assertEqual(logical_of, {})

    def test_a_statement_sourced_table_is_still_bound(self):
        tables = [{'name': 'Report', 'logical_name': 'Report',
                   'source_lineage': {'statement_is_source': True, 'native_sql': 'SELECT 1'}}]
        self.assertEqual(a2._logical_of(tables, {'report': {}}), {'Report': 'report'})


@unittest.skipUnless(DEPENDENCIES, 'needs the metrics engine dependencies (sqlglot, PyYAML, jsonschema, duckdb)')
class NativeTopNTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        global RULES
        table = yaml.safe_load(bicompile.RULES.read_text(encoding="utf-8"))
        languages = {r['evidence'] for r in table['rules']} - set(evidence.CORE_SOURCES)
        with mock.patch.object(evidence, 'sources', lambda: (*languages, *evidence.CORE_SOURCES)):
            RULES = R.load(bicompile.RULES)

    def compile(self, unit):
        return bicompile.compile_unit(unit, RULES, 'duckdb',
                                      columns={'retail.fct_sales': {'region', 'amount'}},
                                      table_of={'sales': 'retail.fct_sales'},
                                      measures={'avg amount': 'AVERAGE(Sales[Amount])'})

    def run_sql(self, sql):
        db = duckdb.connect()
        db.execute('CREATE SCHEMA retail')
        db.execute('CREATE TABLE retail.fct_sales (region TEXT, amount INTEGER)')
        db.executemany('INSERT INTO retail.fct_sales VALUES (?, ?)', ROWS)
        return sorted(db.execute(sql).fetchall(), key=repr)

    def test_a_filtered_top_n_over_a_native_query_keeps_the_ranked_members_with_ties(self):
        result = self.compile(native_unit([top_n()], top_n=2, sort='[Avg Amount] DESC'))
        self.assertEqual(result.coverage, 'translated', result.reason)
        expected = self.run_sql(
            'SELECT region, AVG(amount) FROM retail.fct_sales GROUP BY region '
            'QUALIFY RANK() OVER (ORDER BY AVG(amount) DESC) <= 2')
        self.assertEqual(self.run_sql(result.sql), expected)

    def test_native_window_reads_the_filtered_derived_values_at_each_member(self):
        window = ('CALCULATE(SUM(Sales[Doubled]), OFFSET(-1, ALL(Sales[Region]), '
                  'ORDERBY(Sales[Region], ASC)))')
        m = {'name': 'Previous', 'formula_language': 'dax',
             'formula': f'IF(ISINSCOPE(Sales[Region]), {window})'}
        unit = native_unit([], measures=[m, {'name': 'Sales Value', 'formula_language': 'dax',
                                             'formula': 'SUM(Sales[Doubled])'}])
        unit['native_source']['sql'] += " WHERE region IS NOT NULL AND region <> 'west'"
        got = self.compile(unit)
        self.assertEqual(got.coverage, 'translated', got.reason)
        self.assertCountEqual(self.run_sql(got.sql), [('east', None, 40), ('north', 40, 80),
                                                      ('south', 80, 40)])

    def test_other_member_filters_over_a_native_query_stay_refused(self):
        result = self.compile(native_unit([top_n(population='all')], top_n=2, sort='[Avg Amount] DESC'))
        self.assertEqual(result.coverage, 'refused')
        condition = {'scope': 'visual', 'stage': 'dimension', 'column': 'region', 'op': 'condition',
                     'table': 'retail.fct_sales', 'value': {'expression': '[Avg Amount] > 10'}}
        self.assertEqual(self.compile(native_unit([condition])).coverage, 'refused')


@unittest.skipUnless(DEPENDENCIES, 'needs the metrics engine dependencies (sqlglot, PyYAML, jsonschema, duckdb)')
class NativeEvidenceTest(unittest.TestCase):
    def test_a_literal_from_the_native_query_is_its_evidence_and_no_other_is(self):
        from metrics_agent.stages import a3_translate
        unit = {'native_source': {'sql': 'SELECT IFF(COALESCE(signal_1, 0) > 0, 1, 0) AS fired FROM t'}}
        self.assertTrue(a3_translate._in_native(unit, 'signal_1'))
        self.assertTrue(a3_translate._in_native(unit, 'SIGNAL_1'))
        self.assertFalse(a3_translate._in_native(unit, 'signal'))
        self.assertFalse(a3_translate._in_native({}, 'signal_1'))


@unittest.skipUnless(DEPENDENCIES, 'needs the metrics engine dependencies (sqlglot, PyYAML, jsonschema, duckdb)')
class CachedSignInTest(unittest.TestCase):
    """Without a terminal, a person's unexpired cached sign-in is reused, and only that."""

    def setUp(self):
        import json
        import os
        import tempfile
        import time
        from metrics_agent_powerbi import pbi_definition_extract as X
        from metrics_agent_powerbi import plug
        self.X, self.plug, self.json, self.time = X, plug, json, time
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = {'XDG_CACHE_HOME': self.tmp.name}
        drop = [n for n in ('PBI_TENANT_ID', 'PBI_CLIENT_ID', 'PBI_CLIENT_SECRET', 'PBI_ACCESS_TOKEN',
                            'PBI_PUBLIC_CLIENT_ID', 'PBI_SIGN_IN', 'PBI_CLIENT_CERTIFICATE_PATH') if n in os.environ]
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        for n in drop:
            os.environ.pop(n)
        terminal = mock.patch.object(plug, 'at_terminal', return_value=False)
        terminal.start()
        self.addCleanup(terminal.stop)
        self.path = X._cache_path('organizations', X.DEFAULT_PUBLIC_CLIENT_ID, X.DEFAULT_SCOPE)

    def cache(self, expires_in):
        import os
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, 'w') as handle:
            self.json.dump({'access_token': 'cached-value', 'expires_at': self.time.time() + expires_in}, handle)

    def test_no_terminal_and_no_cache_is_refused(self):
        self.assertIsNone(self.plug.sign_in({}))
        self.assertIsNone(self.plug.sign_in({'sign_in': 'browser'}))

    def test_an_unexpired_cache_is_reused_without_asking(self):
        self.cache(1800)
        self.assertEqual(self.plug.sign_in({}), 'cached')
        self.assertEqual(self.plug.sign_in({'sign_in': 'device'}), 'cached')
        with mock.patch.object(self.plug, 'fetch_wait', return_value=60):
            cmd = self.plug.PowerBIFabric({'targets': ['https://app.powerbi.com/groups/w/reports/r']}).command(Path(self.tmp.name))
        self.assertEqual(cmd[cmd.index('--auth') + 1], 'cached')
        self.assertNotIn('--no-token-cache', cmd)

    def test_an_expired_cache_is_refused_and_the_extractor_never_asks(self):
        self.cache(-10)
        self.assertIsNone(self.plug.sign_in({}))
        import argparse
        args = argparse.Namespace(auth='cached', tenant='organizations', client_id=self.X.DEFAULT_PUBLIC_CLIENT_ID,
                                  scope=self.X.DEFAULT_SCOPE, no_token_cache=False, sign_in_timeout=1)
        with self.assertRaises(self.X.AuthError):
            self.X.acquire_token(args)


@unittest.skipUnless(DEPENDENCIES, 'needs the metrics engine dependencies (sqlglot, PyYAML, jsonschema, duckdb)')
class DetailTableTest(unittest.TestCase):
    """Detail tables over a native query: bound to it, quoted, scoped and described as they run."""

    def test_a_filter_on_a_table_no_relationship_reaches_does_not_apply(self):
        rels = [{'from_table': 'Activity', 'to_table': 'Snapshot', 'is_active': True},
                {'from_table': 'Orders', 'to_table': 'Snapshot', 'is_active': False}]
        self.assertTrue(a2._related('snapshot', {'activity'}, rels))
        self.assertTrue(a2._related('Activity', {'snapshot'}, rels))
        self.assertFalse(a2._related('snapshot', {'funnel'}, rels))
        # An inactive relationship carries no filter either.
        self.assertFalse(a2._related('snapshot', {'orders'}, rels))

    def test_a_column_name_that_cannot_be_bare_is_quoted_and_a_bare_one_is_left_as_written(self):
        self.assertEqual(bicompile._legal('ACCOUNT_ID'), 'ACCOUNT_ID')
        self.assertEqual(bicompile._legal('Pod'), 'Pod')
        self.assertEqual(bicompile._legal('ai maturity level'), '"ai maturity level"')
        self.assertEqual(bicompile._legal('Close "Date"'), '"Close ""Date"""')

    def test_a_literal_inside_a_moving_date_is_not_the_operand(self):
        from metrics_agent.lib import sqlshape

        def first(where):
            f = sqlshape.extract_feat(sqlshape.parse(f'SELECT pod FROM t WHERE {where}', 'snowflake'), [])
            return f['filters'][0]['value'], f['filters'][0]['value_kind']
        self.assertEqual(first("qs >= DATEADD(QUARTER, -5, DATE_TRUNC('QUARTER', CURRENT_DATE))")[1], 'expression')
        self.assertEqual(first("d >= TO_DATE('2026-01-01')"), ('2026-01-01', 'literal'))
        self.assertEqual(first("d >= '2026-01-01'::DATE"), ('2026-01-01', 'literal'))
        self.assertEqual(first('n > -5'), ('-5', 'literal'))


if __name__ == '__main__':
    unittest.main()
