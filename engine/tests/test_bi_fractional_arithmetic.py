import sqlite3
import unittest

import plain_pytest  # noqa: F401  the engine's path, or a skip where its packages are missing
import sqlglot
from sqlglot import exp

from engine_steps import READER_DATA
from metrics_agent.lib import rules
from metrics_agent.plugs.readers import bicompile


RULES = rules.load(READER_DATA / "bi_compiler_rules.yml")
TYPED = ("postgres", "redshift", "tsql", "sqlite", "trino", "presto", "snowflake", "databricks")


def statement(formula, language, dialect):
    unit = {"unit_id": "tile", "warehouse_tables": ["orders"], "group_by": [],
            "measures": [{"name": "answer", "formula": formula, "formula_language": language}],
            "filters": [], "top_n": None, "join_graph": []}
    result = bicompile.compile_unit(unit, RULES, dialect, columns={"orders": {"a", "b", "day"}},
                                    types={("orders", "day"): "dateTime"})
    if not result.sql:
        raise AssertionError(result.reason)
    return result.sql


class FractionalArithmetic(unittest.TestCase):
    def assert_fractional(self, div, dialect):
        if dialect == "postgres":
            self.assertIsInstance(div.this, exp.Mul)
            self.assertEqual(div.this.expression.this, "1.0")
        else:
            self.assertIsInstance(div.this, exp.Cast)
            kind = div.this.args["to"].this
            self.assertIn(kind, (exp.DataType.Type.FLOAT, exp.DataType.Type.DOUBLE))

    def test_integer_inputs(self):
        examples = [("dax", "DIVIDE(SUM(Orders[a]), SUM(Orders[b]))"),
                    ("dax", "DIVIDE(SUM(Orders[a]), SUM(Orders[b]), 3)"),
                    ("dax", "DIVIDE(SUM(Orders[a])+1,SUM(Orders[b])+2,7)"),
                    ("dax", "SUMX(Orders, Orders[a] / 2)"),
                    ("tableau-calc", "SUM([a]) / SUM([b])"),
                    ("tableau-calc", "(SUM([a]) + 2) / 6")]
        for dialect in TYPED:
            for language, formula in examples:
                with self.subTest(dialect=dialect, formula=formula):
                    sql = statement(formula, language, dialect)
                    expressions = list(sqlglot.parse_one(sql, read=dialect).find_all(exp.Div))
                    self.assertTrue(expressions, sql)
                    for div in expressions:
                        self.assert_fractional(div, dialect)
                    if dialect == "sqlite":
                        with sqlite3.connect(":memory:") as db:
                            db.execute("CREATE TABLE orders(a INTEGER, b INTEGER)")
                            db.execute("INSERT INTO orders VALUES (1, 2)")
                            self.assertEqual(db.execute(sql).fetchone(), (0.5,))

    def test_div_keeps_every_unit_of_a_whole_number(self):
        """Tableau's DIV is a division of whole numbers. Through a floating-point number, 9,007,199,254,740,993 comes back one less."""
        numbers = [(9007199254740993, 1), (-9007199254740993, 2), (11, 2), (-11, 2), (7, 0), (None, 3)]
        import duckdb
        for dialect in ("sqlite", "duckdb"):
            with sqlite3.connect(":memory:") if dialect == "sqlite" else duckdb.connect() as db:
                db.execute("CREATE TABLE orders(a BIGINT, b BIGINT)")
                for a, b in numbers:
                    db.execute("DELETE FROM orders")
                    db.execute("INSERT INTO orders VALUES (?, ?)", (a, b))
                    for formula in ("DIV([a], [b])", "DIV(SUM([a]), SUM([b]))"):
                        with self.subTest(formula, dialect=dialect, a=a, b=b):
                            wanted = None if a is None or not b else abs(a) // b * (1 if a > 0 else -1)
                            sql = statement(formula if "SUM" in formula else f"MAX({formula})", "tableau-calc", dialect)
                            self.assertEqual(db.execute(sql).fetchone(), (wanted,))
        for dialect in TYPED:
            self.assertNotRegex(statement("MAX(DIV([a], [b]))", "tableau-calc", dialect), r"1\.0|REAL|FLOAT|DOUBLE")

    def test_div_where_a_division_keeps_six_decimals(self):
        """Snowflake rounds the division of two whole numbers to six decimals (docs.snowflake.com/en/sql-reference/operators-arithmetic, read
        29 December 2026), so 19,999,999 / 10,000,000 is 2 there. Its whole part is 1."""
        import duckdb
        tree = sqlglot.parse_one(statement("MAX(DIV([a], [b]))", "tableau-calc", "snowflake"), read="snowflake")
        six_decimals = tree.transform(lambda node: sqlglot.parse_one(f"ROUND(CAST({node.sql('duckdb')} AS DECIMAL(38, 12)), 6)", read="duckdb") if isinstance(node, exp.Div) else node)
        for a, b, wanted in ((19999999, 10000000, 1), (9999999, 10000000, 0), (-19999999, 10000000, -1), (11, 2, 5), (-11, 2, -5), (7, 0, None), (None, 3, None)):
            with self.subTest(a=a, b=b), duckdb.connect() as db:
                db.execute("CREATE TABLE orders(a BIGINT, b BIGINT)")
                db.execute("INSERT INTO orders VALUES (?, ?)", (a, b))
                self.assertEqual(db.execute(six_decimals.sql("duckdb")).fetchone(), (wanted,))

    def test_calculated_column_divides_each_whole_value(self):
        unit = {"unit_id": "tile", "warehouse_tables": ["orders"], "group_by": ["part"],
                "group_by_tables": ["orders"], "filters": [], "join_graph": [],
                "measures": [{"name": "sales", "formula": "SUM(Orders[b])", "formula_language": "dax"}]}
        for dialect in TYPED:
            with self.subTest(dialect=dialect):
                result = bicompile.compile_unit(
                    unit, RULES, dialect, columns={"orders": {"a", "b"}},
                    types={("orders", "a"): "int64", ("orders", "part"): "double"},
                    table_of={"orders": "orders"}, measures={"orders[part]": "Orders[a] / 2"},
                    row_formulas={"orders[part]"})
                self.assertTrue(result.sql, result.reason)
                div = sqlglot.parse_one(result.sql, read=dialect).find(exp.Div)
                self.assertIsNotNone(div, result.sql)
                self.assert_fractional(div, dialect)
                if dialect == "sqlite":
                    with sqlite3.connect(":memory:") as db:
                        db.execute("CREATE TABLE orders(a INTEGER, b INTEGER)")
                        db.execute("INSERT INTO orders VALUES (1,2)")
                        self.assertEqual(db.execute(result.sql).fetchall(), [(0.5, 2)])

    def test_windows_table_calculations_and_the_visual_matrix(self):
        forms = [("dax", "CALCULATE(AVERAGE(Orders[a]),ALL(Orders[b]))"),
                 ("visual", "DIVIDE([base],2)"),
                 ("tableau-calc", "SUM([a]) / TOTAL(SUM([a]))"),
                 ("tableau-calc", "TOTAL(AVG([a]))"),
                 ("tableau-calc", "(ZN(SUM([a])) - LOOKUP(SUM([a]),-1)) / ABS(LOOKUP(SUM([a]),-1))"),
                 ("tableau-calc", "POWER(ZN(SUM([a])) / LOOKUP(SUM([a]),FIRST()), ZN(1 / (INDEX()-1))) - 1")]
        for dialect in TYPED:
            for lang, formula in forms:
                with self.subTest(dialect=dialect, formula=formula):
                    measure = {"name": "answer", "formula": formula, "formula_language": lang}
                    unit = {"unit_id": "tile", "warehouse_tables": ["orders"], "group_by": ["b"],
                            "group_by_tables": ["orders"], "filters": [], "join_graph": [], "measures": [measure]}
                    if lang == "tableau-calc":
                        measure["table_calc"] = {"addressing": ["b"], "partitioning": []}
                    if lang == "visual":
                        measure.update(visual_calc=True, formula_language="dax")
                        unit["measures"].insert(0, {"name": "base", "formula_language": "dax",
                                                    "formula": "SUM(Orders[a])"})
                        unit["visual_matrix"] = {"axes": {"rows": [["b"]]},
                                                 "calcs": [{"name": "answer", "expression": formula}]}
                    result = bicompile.compile_unit(unit, RULES, dialect, columns={"orders": {"a", "b"}},
                                                    table_of={"orders": "orders"})
                    if dialect in ("trino", "presto") and lang != "dax" or dialect == "sqlite" and lang == "tableau-calc":
                        self.assertIn("no rule" if lang == "tableau-calc" else "joins its cells", result.reason)
                        continue
                    self.assertTrue(result.sql, result.reason)
                    divs = list(sqlglot.parse_one(result.sql, read=dialect).find_all(exp.Div))
                    self.assertTrue(divs, result.sql)
                    for div in divs:
                        self.assert_fractional(div, dialect)
                    if dialect == "sqlite":
                        with sqlite3.connect(":memory:") as db:
                            db.execute("CREATE TABLE orders(a INTEGER, b INTEGER)")
                            db.executemany("INSERT INTO orders VALUES (?,1)", [(1,), (2,)])
                            self.assertEqual(db.execute(result.sql).fetchone()[-1], 1.5)

    def test_power_query_divides_before_truncating(self):
        from metrics_agent.plugs.readers.mquery_steps import read_table
        from test_power_query_steps import COLS, m

        for dialect in TYPED:
            for formula in ("([ORDER_ID] + 2) / 3",
                            "Number.IntegerDivide([ORDER_ID], 3)"):
                with self.subTest(dialect=dialect, formula=formula):
                    src = read_table(m(f'Added = Table.AddColumn(T, "part", each {formula})'),
                                     columns=COLS + [("part", "double")], dialect=dialect)
                    self.assertEqual(src.kind, "statement", src.reason)
                    div = sqlglot.parse_one(src.sql, read=dialect).find(exp.Div)
                    self.assertIsNotNone(div, src.sql)
                    self.assert_fractional(div, dialect)

    def test_weekday_does_not_depend_on_the_warehouse_week_start(self):
        for dialect in TYPED + ("duckdb", "bigquery", "oracle"):
            with self.subTest(dialect=dialect):
                sql = statement('WEEKDAY(MAX(Orders[day]),3)', "dax", dialect)
                self.assertIsNotNone(sqlglot.parse_one(sql, read=dialect))
                if dialect == "sqlite":
                    with sqlite3.connect(":memory:") as db:
                        db.execute("CREATE TABLE orders(day TEXT)")
                        db.execute("INSERT INTO orders VALUES ('2024-02-04')")
                        self.assertEqual(db.execute(sql).fetchone(), (6,))

    def test_native_division_is_preserved(self):
        native = "SELECT 1 / 2 AS a"
        unit = {"unit_id": "tile", "warehouse_tables": ["orders"], "group_by": [], "filters": [],
                "join_graph": [], "measures": [{"name": "answer", "formula": "SUM(Orders[a])",
                                                "formula_language": "dax"}]}
        for dialect in TYPED:
            with self.subTest(dialect=dialect):
                result = bicompile.compile_unit(unit, RULES, dialect, table_sql={"orders": native},
                                                columns={"orders": {"a"}})
                self.assertIn(native, result.sql, result.reason)

    def test_average_casts_its_input(self):
        for dialect in ("tsql", "redshift", "trino", "presto", "snowflake", "databricks"):
            with self.subTest(dialect=dialect):
                sql = statement("AVERAGE(Orders[a])", "dax", dialect)
                avg = sqlglot.parse_one(sql, read=dialect).find(exp.Avg)
                self.assertIsInstance(avg.this, exp.Cast)

    def test_exact_dialects_keep_their_division(self):
        for dialect in ("bigquery", "duckdb"):
            with self.subTest(dialect=dialect):
                sql = statement("DIVIDE(SUM(Orders[a]), SUM(Orders[b]))", "dax", dialect)
                self.assertEqual(sql, "SELECT SUM(t.a) / NULLIF(SUM(t.b), 0) AS answer\nFROM   orders t")
