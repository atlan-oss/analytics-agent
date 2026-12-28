"""Three places where DAX reads a formula otherwise than the compiler did, each pinned to
Power BI's own answer:

- `^` binds tighter than a unary minus: `-2^2` is -4, `(-2)^2` is 4, `2^-1` is 0.5.
- DATE windows a two-digit year (99 is 1999); a year of 100 or more is the year itself.
- An iterator whose expression aggregates with no context transition
  (`SUMX(Customers, SUM(Orders[Amount]))`) adds the visual's whole total once per member; it
  is refused by name rather than compiled as if CALCULATE were there.
"""
from decimal import Decimal
import importlib.util
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / 'src'
DEPENDENCIES = all(importlib.util.find_spec(name) for name in ('sqlglot', 'yaml', 'jsonschema'))

if DEPENDENCIES:
    sys.path.insert(0, str(ENGINE))
    import yaml
    from metrics_agent.lib import evidence
    from metrics_agent.lib import rules as R
    from metrics_agent.plugs.readers import bicompile

MEASURES = {
    'amount': 'SUM ( Orders[Amount] )',
    'neg power': '-2^2',
    'neg power odd': '-2^3',
    'paren power': '(-2)^2',
    'signed exponent': '2^-1',
    'minus power': '0 - 2^2',
    'year 99': 'DATE ( 99, 1, 1 )',
    'year 100': 'DATE ( 100, 1, 1 )',
    'year 2024': 'DATE ( 2024, 3, 1 )',
    'year of max': 'DATE ( MAX ( Orders[Yr] ), 1, 1 )',
    'no transition': 'SUMX ( Customers, SUM ( Orders[Amount] ) )',
    'with calculate': 'SUMX ( Customers, CALCULATE ( SUM ( Orders[Amount] ) ) )',
    'with measure': 'SUMX ( Customers, [Amount] )',
    'per batch': 'AVERAGEX ( VALUES ( Orders[Batch Label] ), [Amount] )',
    'per distinct batch': 'AVERAGEX ( DISTINCT ( Orders[Batch Label] ), [Amount] )',
}
GRAPH = [{'from_table': 'shop.sales.orders', 'from_column': 'customer_id',
          'to_table': 'shop.sales.customers', 'to_column': 'customer_id',
          'cardinality': 'M:1', 'cross_filter': 'single', 'is_active': True,
          'kind': 'relationship'}]


@unittest.skipUnless(DEPENDENCIES, 'the engine dependencies are not installed')
class DaxConformanceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        table = yaml.safe_load(bicompile.RULES.read_text(encoding="utf-8"))
        languages = {r['evidence'] for r in table['rules']} - set(evidence.CORE_SOURCES)
        with mock.patch.object(evidence, 'sources', lambda: (*languages, *evidence.CORE_SOURCES)):
            cls.rules = R.load(bicompile.RULES)

    def compile(self, name, group_by=(), group_tables=(), renames=None):
        unit = {'unit_id': 'u', 'warehouse_tables': ['shop.sales.orders', 'shop.sales.customers'],
                'group_by': list(group_by), 'group_by_tables': list(group_tables),
                'filters': [], 'join_graph': GRAPH,
                'measures': [{'name': name, 'aggregation': None, 'formula_language': 'dax',
                              'formula': MEASURES[name.lower()]}]}
        return bicompile.compile_unit(
            unit, self.rules, 'duckdb',
            columns={'shop.sales.orders': {'order_id', 'customer_id', 'amount', 'yr'},
                     'shop.sales.customers': {'customer_id', 'country'}},
            table_of={'orders': 'shop.sales.orders', 'customers': 'shop.sales.customers'},
            measures=MEASURES, renames=renames)

    def sql(self, name, **kw):
        got = self.compile(name, **kw)
        self.assertTrue(got.sql, got.reason)
        return ' '.join(got.sql.split())

    @unittest.skipUnless(importlib.util.find_spec("duckdb"), "needs DuckDB")
    def test_percentiles_interpolate_the_filtered_population(self):
        import duckdb

        with duckdb.connect() as db:
            db.execute("ATTACH ':memory:' AS shop")
            db.execute("CREATE SCHEMA shop.sales")
            db.execute("CREATE TABLE shop.sales.orders(amount DOUBLE)")
            db.execute("INSERT INTO shop.sales.orders VALUES (NULL), (NULL), (4), (10), (16)")
            def value(formula):
                with mock.patch.dict(MEASURES, {'quantile': formula}):
                    return db.execute(self.sql('Quantile')).fetchone()[0]

            self.assertEqual(value('PERCENTILE.EXC(Orders[Amount], 0.25)'), 4)
            self.assertEqual(value('PERCENTILE.INC(Orders[Amount], 0.25)'), 7)
            self.assertIsNone(value('PERCENTILEX.INC(Orders, Orders[Amount], 0.25)'))
            self.assertEqual(value('PERCENTILEX.INC(Orders, Orders[Amount], 0.375)'), 2)
            self.assertEqual(value('PERCENTILEX.EXC(Orders, Orders[Amount] * 2, 0.75)'), 26)
            self.assertIsNone(value('PERCENTILEX.EXC(FILTER(Orders, FALSE()), Orders[Amount], 0.5)'))
            with self.assertRaisesRegex(duckdb.Error, "percentile rank"):
                value('PERCENTILE.EXC(Orders[Amount], 0.1)')
    def test_related_lookup_keeps_iterator_table_as_the_measure_home(self):
        graph = [{'from_table': 'movements', 'from_column': 'bin_id',
                  'to_table': 'bins', 'to_column': 'bin_id', 'cardinality': 'M:1',
                  'cross_filter': 'single', 'is_active': True, 'kind': 'relationship'}]
        formulas = {'work': 'SUMX(Movements, Movements[pieces] * RELATED(Bins[effort]))',
                    'unassigned': 'COUNTROWS(FILTER(Movements, ISBLANK(RELATED(Bins[bin_id]))))'}
        unit = {'unit_id': 'u', 'warehouse_tables': ['bins', 'movements'],
                'join_graph': graph, 'group_by': [], 'filters': [],
                'measures': [{'name': n, 'formula': f, 'formula_language': 'dax'}
                             for n, f in formulas.items()]}
        result = bicompile.compile_unit(
            unit, self.rules, 'duckdb', measures=formulas,
            columns={'movements': {'bin_id', 'pieces'}, 'bins': {'bin_id', 'effort'}},
            table_of={'movements': 'movements', 'bins': 'bins'})
        self.assertTrue(result.sql, result.reason)
        with sqlite3.connect(':memory:') as db:
            db.executescript('CREATE TABLE movements(bin_id, pieces);'
                             'INSERT INTO movements VALUES (2, 4), (2, 3), (9, 11);'
                             'CREATE TABLE bins(bin_id, effort);'
                             'INSERT INTO bins VALUES (2, 5), (3, 7);')
            self.assertEqual(db.execute(result.sql).fetchall(), [(35, 1)])

        for inactive, card in ((True, 'M:1'), (False, 'M:M')):
            with self.subTest(inactive=inactive, cardinality=card):
                edge = dict(graph[0], is_active=not inactive, cardinality=card)
                refused = bicompile.compile_unit(
                    dict(unit, join_graph=[edge]), self.rules, 'duckdb', measures=formulas,
                    columns={'movements': {'bin_id', 'pieces'}, 'bins': {'bin_id', 'effort'}},
                    table_of={'movements': 'movements', 'bins': 'bins'})
                self.assertFalse(refused.sql, refused.sql)
    def test_aggregate_calculated_product_reads_each_fact_row(self):
        edge = {'from_table': 'jobs', 'from_column': 'rate_id', 'to_table': 'rates',
                'to_column': 'rate_id', 'cardinality': 'M:1', 'cross_filter': 'single',
                'is_active': True, 'kind': 'relationship'}
        stored = 'jobs[cost]'
        formulas = {stored: "Jobs[hours] * RELATED('Rates'[factor])"}
        types = {('jobs', 'cost'): 'double', ('jobs', 'hours'): 'int64',
                 ('rates', 'factor'): 'double'}

        def compile_one(expr, graph=(edge,), model_types=types):
            unit = {'unit_id': 'u', 'warehouse_tables': ['jobs'], 'join_graph': list(graph),
                    'group_by': [], 'filters': [], 'measures': [
                        {'name': 'result', 'formula': expr, 'formula_language': 'dax'}]}
            return bicompile.compile_unit(
                unit, self.rules, 'duckdb', measures=formulas, row_formulas={stored},
                types=model_types, columns={'jobs': {'rate_id', 'hours', 'open'},
                                            'rates': {'rate_id', 'factor'}},
                table_of={'jobs': 'jobs', 'rates': 'rates'})

        with sqlite3.connect(':memory:') as db:
            db.executescript('CREATE TABLE jobs(rate_id, hours, open);'
                             'CREATE TABLE rates(rate_id, factor REAL);'
                             'INSERT INTO rates VALUES (4, 2.5), (7, NULL);'
                             'INSERT INTO jobs VALUES (4, 2, 1), (4, 3, 0), (8, 9, 1),'
                             '(7, 6, 1), (4, NULL, 1);')
            for formula, expected in [
                    ('SUM(Jobs[cost])', 12.5), ('AVERAGE(Jobs[cost])', 6.25),
                    ('CALCULATE(SUM(Jobs[cost]), Jobs[open] = 1)', 5),
                    ('CALCULATE(SUM(Jobs[cost]), Jobs[rate_id] = 8)', None),
                    ('CALCULATE(AVERAGE(Jobs[cost]), Jobs[rate_id] = 13)', None)]:
                with self.subTest(formula=formula):
                    got = compile_one(formula)
                    self.assertTrue(got.sql, got.reason)
                    self.assertEqual(db.execute(got.sql).fetchone(), (expected,))

        for wrong_edge in (dict(edge, is_active=False), dict(edge, cardinality='M:M')):
            self.assertFalse(compile_one('SUM(Jobs[cost])', [wrong_edge]).sql)
        other = dict(edge, from_column='old_rate', is_active=False)
        switched = 'CALCULATE(SUM(Jobs[cost]), USERELATIONSHIP(Jobs[old_rate], Rates[rate_id]))'
        self.assertFalse(compile_one(switched, [edge, other]).sql)
        self.assertFalse(compile_one('RELATED(Rates[factor])').sql)
        self.assertFalse(compile_one('SUM(Jobs[cost])', model_types={
            **types, ('jobs', 'cost'): 'int64'}).sql)
    @unittest.skipUnless(importlib.util.find_spec('duckdb'), 'needs DuckDB')
    def test_literal_lookup_is_one_context_independent_scalar(self):
        import duckdb
        unit = {'unit_id': 'u', 'warehouse_tables': ['items'], 'group_by': [],
                'group_by_tables': [], 'filters': [], 'join_graph': [],
                'measures': [{'name': 'Lookup', 'formula_language': 'dax',
                              'formula': 'LOOKUPVALUE(Items[Price], Items[Name], "Bolt")'}]}

        def sql():
            got = bicompile.compile_unit(unit, self.rules, 'duckdb',
                                        columns={'items': {'price', 'name', 'colour'}},
                                        table_of={'items': 'items'},
                                        types={('items', 'price'): 'double', ('items', 'name'): 'string'},
                                        measures={}, text_key=True)
            self.assertTrue(got.sql, got.reason)
            return got.sql

        with duckdb.connect() as db:
            db.execute('CREATE TABLE items(price DOUBLE, name VARCHAR, colour VARCHAR)')
            self.assertEqual(db.execute(sql()).fetchall(), [(None,)])
            db.execute("INSERT INTO items VALUES (3, 'Bolt', 'Red'), (3, 'BOLT', 'Blue'), "
                       "(9, 'Nut', 'Green')")
            self.assertEqual(db.execute(sql()).fetchall(), [(3,)])
            unit.update(group_by=['colour'], group_by_tables=['items'])
            self.assertCountEqual(db.execute(sql()).fetchall(), [('Red', 3), ('Blue', 3), ('Green', 3)])
            unit['measures'][0]['formula'] = (
                'CALCULATE(LOOKUPVALUE(Items[Price], Items[Name], "Bolt"), Items[Colour] = "Green")')
            self.assertCountEqual(db.execute(sql()).fetchall(), [('Red', 3), ('Blue', 3), ('Green', 3)])
            db.execute("CREATE TABLE orders(item_name VARCHAR)")
            db.execute("INSERT INTO orders VALUES ('Unlisted')")
            unit.update(blank_rows='hidden', join_graph=[
                {'from_table': 'orders', 'from_column': 'item_name', 'to_table': 'items',
                 'to_column': 'name', 'cardinality': 'M:1', 'cross_filter': 'single',
                 'is_active': True, 'kind': 'relationship'}])
            self.assertCountEqual(db.execute(sql()).fetchall(),
                                  [('Red', 3), ('Blue', 3), ('Green', 3), (None, 3)])
            db.execute("INSERT INTO items VALUES (NULL, 'bolt', 'Red')")
            with self.assertRaises(duckdb.Error):
                db.execute(sql()).fetchall()

    # -- `^` before the sign
    def test_power_binds_tighter_than_unary_minus(self):
        self.assertIn('-POWER(2, 2)', self.sql('Neg Power'))
        self.assertIn('-POWER(2, 3)', self.sql('Neg Power Odd'))

    def test_parenthesised_base_and_signed_exponent(self):
        self.assertIn('POWER((-2), 2)', self.sql('Paren Power'))
        self.assertIn('POWER(2, -1)', self.sql('Signed Exponent'))
        self.assertIn('POWER(2, 2)', self.sql('Minus Power'))

    @unittest.skipUnless(importlib.util.find_spec("duckdb"), "duckdb is not installed")
    def test_directional_rounding_of_numeric_literals(self):
        import duckdb

        cases = {
            'ROUNDDOWN(1.06, 2)': '1.06',
            'ROUNDUP(-3.07, 2)': '-3.07',
            'ROUNDDOWN(-3.879, 1)': '-3.8',
            'ROUNDUP(-3.879, 1)': '-3.9',
            'ROUNDUP(7.001, 0)': '8',
            'ROUNDDOWN(176, -1)': '170',
            'ROUNDUP(-176, -1)': '-180',
            'TRUNC(-7.89)': '-7',
            'TRUNC(24.691, 2)': '24.69',
        }
        with duckdb.connect() as db:
            for formula, value in cases.items():
                with self.subTest(formula=formula):
                    sql, _ = bicompile.compile_expression(formula, 'dax', self.rules, 't', 'duckdb')
                    actual = db.execute(f"SELECT {sql}").fetchone()[0]
                    self.assertEqual(Decimal(str(actual)), Decimal(value))

    def test_directional_rounding_requires_known_numeric_precision(self):
        for formula in ('ROUNDUP(SUM([Amount]), 1)', 'TRUNC(1.0000000000000099, 2)',
                        'ROUNDDOWN(3, 0.5)', 'ROUNDUP(1.2)', 'TRUNC(1, 2, 3)'):
            with self.subTest(formula=formula):
                with self.assertRaises(bicompile.CompileError):
                    bicompile.compile_expression(formula, 'dax', self.rules, 't', 'duckdb')

    # -- DATE's year
    def test_two_digit_year_is_windowed(self):
        self.assertIn('make_date(1999, 1, 1)', self.sql('Year 99'))

    def test_year_of_100_and_up_is_kept(self):
        self.assertIn('make_date(100, 1, 1)', self.sql('Year 100'))
        self.assertIn('make_date(2024, 1, 1)', self.sql('Year 2024'))

    def test_computed_year_is_windowed_in_sql(self):
        sql = self.sql('Year of Max')
        self.assertIn('BETWEEN 50 AND 99 THEN', sql)
        self.assertIn('+ 1900', sql)

    def test_dax_year(self):
        self.assertEqual([bicompile.dax_year(y) for y in (0, 49, 50, 99, 100, 1899, 2024)],
                         [2000, 2049, 1950, 1999, 100, 1899, 2024])

    def test_member_iterator_groups_by_the_source_column(self):
        for name in ('Per Batch', 'Per Distinct Batch'):
            with self.subTest(name=name):
                sql = self.sql(name, renames={('orders', 'batch label'): 'order_id'})
                self.assertIn('GROUP BY t.order_id', sql)
                self.assertNotIn('Batch Label', sql)

    # -- an iterator with no context transition
    def test_iterator_without_transition_is_refused_by_name(self):
        got = self.compile('No Transition', group_by=['country'],
                           group_tables=['shop.sales.customers'])
        self.assertFalse(got.sql)
        self.assertIn('no context transition', str(got.reason))

    def test_iterator_with_transition_still_compiles(self):
        for name in ('With Calculate', 'With Measure'):
            with self.subTest(name=name):
                self.sql(name, group_by=['country'], group_tables=['shop.sales.customers'])


if __name__ == '__main__':
    unittest.main()
