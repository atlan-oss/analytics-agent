"""Execute row-level currency arithmetic with the types declared by a synthetic DAX model."""
from decimal import Decimal
import importlib.util
from pathlib import Path
import sys
import unittest
from unittest import mock


ENGINE = Path(__file__).resolve().parents[1] / 'src'
DEPENDENCIES = all(importlib.util.find_spec(name)
                   for name in ('duckdb', 'sqlglot', 'yaml', 'jsonschema'))
if DEPENDENCIES:
    sys.path.insert(0, str(ENGINE))
    import duckdb
    import yaml
    from metrics_agent.lib import evidence, rules
    from metrics_agent.plugs.readers import bicompile


@unittest.skipUnless(DEPENDENCIES, 'the engine dependencies are not installed')
class CurrencyIteratorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rows = yaml.safe_load(bicompile.RULES.read_text(encoding="utf-8"))['rules']
        languages = {r['evidence'] for r in rows} - set(evidence.CORE_SOURCES)
        with mock.patch.object(evidence, 'sources', lambda: (*languages, *evidence.CORE_SOURCES)):
            cls.rules = rules.load(bicompile.RULES)

    def evaluate(self, expression, values):
        types = {'unit fee': 'decimal', 'units': 'int64', 'factor': 'double'}
        measure = {'name': 'charge', 'aggregation': None, 'formula_language': 'dax',
                   'formula': f'SUMX ( Fees, {expression} )'}
        unit = {'unit_id': 'u', 'warehouse_tables': ['fees'], 'group_by': [], 'filters': [],
                'join_graph': [], 'measures': [measure]}
        got = bicompile.compile_unit(unit, self.rules, 'duckdb', columns={'fees': set(types)},
                                     table_of={'fees': 'fees'},
                                     types={('fees', k): v for k, v in types.items()})
        self.assertTrue(got.sql, got.reason)
        with duckdb.connect() as db:
            db.execute('CREATE TABLE fees ("unit fee" DECIMAL(19, 4), units BIGINT, factor DOUBLE)')
            db.executemany('INSERT INTO fees VALUES (?, ?, ?)', values)
            return db.execute(got.sql).fetchone()[0]

    def test_round_each_row_before_summing(self):
        data = [('2.0001', 3, 0.125)] * 8 + [(None, 3, 0.125)]
        for expr, expected in (
            ('Fees[unit fee] / (2)', '8.0008'),
            ('(Fees[units] * Fees[unit fee]) / 2', '24.0016'),
            ('Fees[factor] * Fees[unit fee]', '2.0000'),
        ):
            with self.subTest(expr=expr):
                self.assertEqual(self.evaluate(expr, data), Decimal(expected))

    def test_currency_divided_by_a_whole_column_rounds_each_row(self):
        data = [('1.0000', 3, 1)] * 2
        expr = 'Fees[unit fee] / Fees[units]'
        self.assertAlmostEqual(self.evaluate(expr, data), 0.6666, places=9)
        self.assertAlmostEqual(self.evaluate(f'({expr}) * 3', data), 1.9998, places=9)
        self.assertAlmostEqual(self.evaluate(expr, [('80001.0001', -2, 1)]), -40000.5001, places=9)
        self.assertEqual(self.evaluate(expr, [('-1', 0, 1), *data]), float('-inf'))
        self.assertIsNone(self.evaluate(expr, [(None, 0, 1)]))

    def test_context_rounds_each_row_of_a_currency_sum(self):
        import shop
        from test_everyday_formulas import Answers
        from test_dax_by_its_rules import FormulaCompiler, in_context

        make = shop._model
        def model(formulas, kind):
            info = make(formulas, kind)
            orders = next(t for t in info["model"]["tables"] if t["name"] == "Orders")
            next(c for c in orders["columns"] if c["name"] == "Amount")["dataType"] = "decimal"
            return info

        def database(duckdb):
            db = shop.database(duckdb)
            db.execute("ALTER TABLE shop.sales.orders ALTER net_amt TYPE DECIMAL(19,4)")
            db.execute("UPDATE shop.sales.orders SET quantity = -2, net_amt = "
                       "CASE WHEN order_id = 1 THEN 80001.0001 END")
            return db

        with mock.patch.object(shop, "_model", model), mock.patch("test_everyday_formulas.database", database), \
                mock.patch.object(FormulaCompiler, "compile_unit", in_context):
            got = Answers().answers({"charge": ("SUMX(Orders,Orders[Amount]/Orders[Quantity])", None)},
                                    {"card": (None, [])})
        self.assertAlmostEqual(got["charge|card"][0][0], -40000.5001, places=9)

    def test_exact_large_negative_quotient(self):
        self.assertEqual(self.evaluate('Fees[unit fee] / -2', [('800000000000001.0001', 1, 1)]),
                         Decimal('-400000000000000.5001'))

    def test_currency_denominator_and_float_stay_unrounded(self):
        data = [('4.0000', 1, 0.00012)]
        self.assertAlmostEqual(self.evaluate('Fees[factor] / Fees[unit fee]', data), 0.00003)
        self.assertAlmostEqual(self.evaluate('Fees[factor] / 2', data), 0.00006)
