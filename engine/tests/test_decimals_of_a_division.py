"""Power BI and Tableau divide in floating-point numbers. Snowflake doesn't, unless it is asked to: a whole number or a decimal divided by
another keeps six more decimals than its first number, and is rounded there. So 3 defects in 1,234,567 parts are 2.00 per million and not 2.43.

The rounding is on docs.snowflake.com/en/sql-reference/operators-arithmetic (read 29 December 2026): the result has max(S1, min(S1 + 6, 12))
decimals. AVG(x) keeps as many as SUM(x) / COUNT(x) (Snowflake's release notes of May 2019). Both are copied into DuckDB here, and the
statements that the engine writes for Snowflake are run with them."""
from contextlib import closing
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import sqlite3
import tempfile
import unittest

import plain_pytest  # noqa: F401  the engine's path, or a skip where its packages are missing
import duckdb
import sqlglot
from sqlglot import exp

import shop
from engine_steps import Runner
import test_one_measure_asked_in_several_ways as ways
import test_tableau_filter_forms as forms
from metrics_agent.lib import rules
from metrics_agent.plugs.readers import bicompile, powerbi_rdl
from metrics_agent.plugs.readers.mquery_steps import read_table
from metrics_agent.plugs.readers.tableau import TableauReader
from test_power_query_steps import COLS, m

RULES = rules.load(bicompile.RULES)
COLUMNS = shop.physical("Quantity"), shop.physical("Amount")
MACROS = ("CREATE MACRO decimals(type) AS COALESCE(TRY_CAST(regexp_extract(type, ',(\\d+)\\)', 1) AS INT), 0)",
          "CREATE MACRO divided(a, b) AS CASE WHEN 'DOUBLE' IN (typeof(a), typeof(b)) THEN CAST(a AS DOUBLE) / b "
          "ELSE ROUND(CAST(a AS DOUBLE) / b, GREATEST(decimals(typeof(a)), LEAST(decimals(typeof(a)) + 6, 12))) END")


def in_floating_point(node):
    return any(cast.args["to"].this in (exp.DataType.Type.DOUBLE, exp.DataType.Type.FLOAT) for cast in node.find_all(exp.Cast))


def rounding(sql, decimals=0):
    """A statement for Snowflake as DuckDB text that rounds as Snowflake does. `decimals`: how many the averaged column has."""
    def step(node):
        average = node.this if isinstance(node, exp.Window) else node
        if isinstance(average, exp.Avg) and not isinstance(node.parent, exp.Window) and not in_floating_point(average):
            return sqlglot.parse_one(f"ROUND({node.sql('duckdb')}, {decimals + 6})", read="duckdb")
        return node
    tree = sqlglot.parse_one(sql, read="snowflake").transform(step)
    for each in reversed(list(tree.find_all(exp.Div))):
        each.replace(exp.Anonymous(this="divided", expressions=[each.this, each.expression]))
    return tree.sql("duckdb")


def close(one, other):
    return one is other or one is not None and other is not None and abs(float(one) - float(other)) <= 1e-9 * max(1e-6, abs(float(other)))


class TheCopy(unittest.TestCase):
    def test_it_rounds_as_the_page_says(self):
        with duckdb.connect() as con:
            for macro in MACROS:
                con.execute(macro)
            for sql, wanted in (("SELECT 10.1 / 2.1", 4.8095238), ("SELECT 3 / 1234567", 0.000002), ("SELECT CAST(3 AS DOUBLE) / 1234567", 3 / 1234567)):
                self.assertAlmostEqual(con.execute(rounding(sql)).fetchone()[0], wanted, places=15)


class PowerBI(unittest.TestCase):
    DEFECTS, PARTS = "SUM(Orders[Quantity])", "SUM(Orders[Amount])"

    def test_small_rates(self):
        """On cards and in tables, on both routes, over whole numbers and over amounts with two decimals."""
        rate = f"DIVIDE({self.DEFECTS},{self.PARTS})"
        total = lambda rows: sum(q for q, _ in rows) / sum(a for _, a in rows)  # noqa: E731
        formulas = {
            "rate": (rate, total), "per million": (f"{rate}*1000000", lambda rows: total(rows) * 1e6), "by the sign": (f"{self.DEFECTS}/{self.PARTS}*1000000", lambda rows: total(rows) * 1e6),
            "with another answer": (f"DIVIDE({self.DEFECTS},{self.PARTS},0)*1000000", lambda rows: total(rows) * 1e6), "of a measure": ("[rate]*1000000", lambda rows: total(rows) * 1e6),
            "each row": ("SUMX(Orders,Orders[Quantity]/Orders[Amount])*1000000", lambda rows: sum(q / a for q, a in rows) * 1e6),
            "average": ("AVERAGE(Orders[Quantity])*1000000", lambda rows: sum(q for q, _ in rows) / len(rows) * 1e6),
            "average of rows": ("AVERAGEX(Orders,Orders[Quantity]/Orders[Amount])*1000000", lambda rows: sum(q / a for q, a in rows) / len(rows) * 1e6),
            "change": (f"DIVIDE({self.DEFECTS}-{self.PARTS},{self.PARTS})", lambda rows: total(rows) - 1)}
        tiles = [(f"{name}|{beside}|{kind}", [name, beside] if beside else name, by, [], kind) for name in formulas for beside in ("", ways.SECOND)
                 for kind, by in (("card", None), ("tableEx", ways.CATEGORY))]
        got = ways.translated({name: formula for name, (formula, _) in formulas.items()}, tiles, "snowflake")
        orders = [("Bikes", 3, 1234567), ("Gear", 1, 999999), ("Gear", 2, 7), ("Tools", 1, 88888888), ("Bikes", 0, 11), ("Tools", 0, 13)]
        product = {category: next(p[0] for p in shop.PRODUCTS if p[2] == category) for category, *_ in orders}
        for kind, decimals in (("BIGINT", 0), ("DECIMAL(18, 2)", 2)):
            with shop.database(duckdb) as con:
                for macro in MACROS:
                    con.execute(macro)
                con.execute("DELETE FROM shop.sales.orders")
                for column in COLUMNS:
                    con.execute(f"ALTER TABLE shop.sales.orders ALTER {column} TYPE {kind}")
                con.executemany(f"INSERT INTO shop.sales.orders (order_id, product_id, cust_no, {', '.join(COLUMNS)}) VALUES (?, ?, 1, ?, ?)", [(n, product[c], q, a) for n, (c, q, a) in enumerate(orders, 1)])
                for title, statement in got.items():
                    name, _, drawn = title.split("|")
                    with self.subTest(title, kind=kind):
                        self.assertIsInstance(statement, list, statement)
                        names, rows = ways.ask(con, rounding(statement[0][1], decimals))
                        for row in rows:
                            value = row[names.index(name.replace(" ", "_"))]
                            of = [(q, a) for c, q, a in orders if drawn == "card" or c in row]
                            if of:
                                self.assertTrue(close(value, formulas[name][1](of)), (value, formulas[name][1](of)))

    def test_a_rounded_tie_goes_up(self):
        """23 / 40 is 0.575, and just below it as a floating-point number. Power BI rounds the decimal: its recorded answers are 1.01 for ROUND(1.005, 2)
        and 2.68 for ROUND(2.675, 2). Snowflake's page on ROUND says that a FLOAT may go the other way and a decimal doesn't (read 29 December 2026)."""
        part = f"DIVIDE({self.DEFECTS},{self.PARTS})"
        formulas = {"rounded": f"ROUND({part},2)", "average": "ROUND(AVERAGE(Orders[Quantity])/40,2)", "of a measure": "ROUND([part],2)", "part": part}
        got = ways.translated(formulas, [(f"{name}|{beside}", [name, beside] if beside else name, None, []) for name in formulas for beside in ("", ways.SECOND)], "snowflake")
        with shop.database(duckdb) as con:
            for macro in MACROS:
                con.execute(macro)
            con.execute("DELETE FROM shop.sales.orders")
            con.execute(f"INSERT INTO shop.sales.orders (order_id, {', '.join(COLUMNS)}) VALUES (1, 23, 40)")
            for title, statement in got.items():
                with self.subTest(title):
                    self.assertIsInstance(statement, list, statement)
                    names, rows = ways.ask(con, rounding(statement[0][1]))
                    self.assertEqual(float(rows[0][names.index(title.split("|")[0].replace(" ", "_"))]), 0.575 if title.startswith("part") else 0.58)
        for formula in ("ROUND(SUM([q]) / 40, 2)", "ROUND(SUM([q]) / SUM([p]), 2)", "ROUND(AVG([q]) / 40, 2)"):
            made = bicompile.compile_unit({"unit_id": "u", "warehouse_tables": ["sales"], "group_by": [], "measures": [{"name": "answer", "formula": formula, "formula_language": "tableau-calc"}], "filters": [], "top_n": None, "join_graph": []},
                                          RULES, "snowflake", columns={"sales": {"q", "p"}})
            with self.subTest(formula), duckdb.connect() as con:
                for macro in MACROS:
                    con.execute(macro)
                con.execute("CREATE TABLE sales AS SELECT 23 q, 40 p")
                self.assertEqual(float(con.execute(rounding(made.sql)).fetchone()[0]), 0.58)

    def test_just_below_a_whole_number(self):
        """19,999,999 of 10,000,000 is one whole, not two."""
        part = f"DIVIDE({self.DEFECTS},{self.PARTS})"
        formulas = {"int": f"INT({part})", "int of the sign": f"INT({self.DEFECTS}/{self.PARTS})",
                    "is it whole": f"IF({part}>=2,2,1)"}
        got = ways.translated(formulas, [(f"{name}|{beside}", [name, beside] if beside else name, None, []) for name in formulas for beside in ("", ways.SECOND)], "snowflake")
        with shop.database(duckdb) as con:
            for macro in MACROS:
                con.execute(macro)
            con.execute("DELETE FROM shop.sales.orders")
            con.execute(f"INSERT INTO shop.sales.orders (order_id, {', '.join(COLUMNS)}) VALUES (1, 19999999, 10000000)")
            for title, statement in got.items():
                with self.subTest(title):
                    self.assertIsInstance(statement, list, statement)
                    names, rows = ways.ask(con, rounding(statement[0][1]))
                    self.assertEqual(rows[0][names.index(title.split("|")[0].replace(" ", "_"))], 1)


class RoundedToDigits(unittest.TestCase):
    """Power BI rounds the decimal that a number stands for, and a half goes up: its recorded answers are 1.01 for ROUND(1.005, 2) and 2.68 for
    ROUND(2.675, 2). As floating-point numbers both lie just below the half. SQLite's ROUND goes down there, and DuckDB's now and then."""
    TIES = [(k * per, 200 * per) for k in range(1, 400, 2) for per in (1, 7)]                        # 0.005, 0.015 and so on
    BESIDE = [(k * 1000003 // 200 + step, 1000003) for k in range(1, 400, 14) for step in (0, 1)]     # as close to one as such numbers come
    HELD = {"the tie": "ROUND({0},2)", "less one": "ROUND(1-{0},2)", "in a variable": "VAR r={0} RETURN ROUND(r,2)", "of a measure": "ROUND([part],2)",
            "of rows": "ROUND(AVERAGEX(Orders,DIVIDE(Orders[Quantity],Orders[Amount])),2)", "of customers": "ROUND(AVERAGEX(VALUES(Orders[Order ID]),[part]),2)"}

    def database(self, dialect, orders):
        con = shop.sqlite_file(sqlite3) if dialect == "sqlite" else shop.database(duckdb)
        table = "orders" if dialect == "sqlite" else "shop.sales.orders"
        con.execute(f"DELETE FROM {table}")
        con.executemany(f"INSERT INTO {table} (order_id, {', '.join(COLUMNS)}) VALUES (?, ?, ?)", [(n, *each) for n, each in enumerate(orders)])
        for macro in MACROS if dialect != "sqlite" else ():
            con.execute(macro)
        return con

    def test_a_half_goes_up_and_nothing_else_does(self):
        part = "DIVIDE(SUM(Orders[Quantity]),SUM(Orders[Amount]))"
        formulas = {"part": part, **{name: formula.replace("{0}", part) for name, formula in self.HELD.items()}}
        tiles = [(f"{name}|{beside}", [name, beside] if beside else name, ("Orders", "Order ID"), [], "tableEx") for name in self.HELD for beside in ("", ways.SECOND)]
        orders = self.TIES + self.BESIDE
        exact = lambda name, q, a: (1 - Decimal(q) / a if name == "less one" else Decimal(q) / a).quantize(Decimal("0.01"), ROUND_HALF_UP)  # noqa: E731
        for dialect in ("sqlite", "duckdb", "snowflake"):
            with closing(self.database(dialect, orders)) as con:
                for title, statement in ways.translated(formulas, tiles, dialect).items():
                    name = title.split("|")[0]
                    with self.subTest(title, dialect=dialect):
                        self.assertIsInstance(statement, list, statement)
                        sql = statement[0][1].replace("shop.sales.", "") if dialect == "sqlite" else rounding(statement[0][1]) if dialect == "snowflake" else statement[0][1]
                        names, rows = ways.ask(con, sql)
                        got = {row[0]: float(row[names.index(name.replace(" ", "_"))]) for row in rows}
                        wrong = [(q, a, got.get(n)) for n, (q, a) in enumerate(orders) if abs(got.get(n, 9) - float(exact(name, q, a))) > 1e-9]
                        self.assertEqual(wrong, [])

    def test_a_typed_number(self):
        con = sqlite3.connect(":memory:")
        try:
            for formula, wanted in (("ROUND(1.005,2)", 1.01), ("ROUND(2.675,2)", 2.68), ("ROUND(-2.675,2)", -2.68), ("ROUND(2.67499,2)", 2.67), ("ROUND(12.5,0)", 13), ("ROUND(1234567.005,2)", 1234567.01)):
                with self.subTest(formula):
                    self.assertEqual(con.execute("SELECT " + bicompile.compile_expression(formula, "dax", RULES, "t", "sqlite")[0]).fetchone()[0], wanted)
        finally:
            con.close()

    def test_tens_and_hundreds(self):
        """A negative number of digits rounds to tens and hundreds. SQLite's ROUND takes it for none."""
        orders = [(q, 1) for q in (1, 49, 50, 149, 150, 250, 350, 1234, 99950)]
        formulas = {"hundreds": "ROUND(SUM(Orders[Quantity]),-2)", "of a share": "ROUND(DIVIDE(SUM(Orders[Quantity]),10),-1)", "worked out": "ROUND(SUM(Orders[Quantity]),COUNTROWS(Orders)-3)", "worked out up": "ROUND(SUM(Orders[Quantity])/8,COUNTROWS(Orders)+1)"}
        exact = {"hundreds": lambda q: 100 * (Decimal(q) / 100).quantize(Decimal(1), ROUND_HALF_UP), "of a share": lambda q: 10 * (Decimal(q) / 100).quantize(Decimal(1), ROUND_HALF_UP),
                 "worked out": lambda q: 100 * (Decimal(q) / 100).quantize(Decimal(1), ROUND_HALF_UP), "worked out up": lambda q: (Decimal(q) / 8).quantize(Decimal("0.01"), ROUND_HALF_UP)}
        tiles = [(f"{name}|{beside}", [name, beside] if beside else name, ("Orders", "Order ID"), [], "tableEx") for name in formulas for beside in ("", ways.SECOND)]
        with closing(self.database("sqlite", orders)) as con:
            for title, statement in ways.translated(formulas, tiles, "sqlite").items():
                name = title.split("|")[0]
                with self.subTest(title):
                    names, rows = ways.ask(con, statement[0][1].replace("shop.sales.", ""))
                    self.assertEqual([float(row[names.index(name.replace(" ", "_"))]) for row in sorted(rows)], [float(exact[name](q)) for q, _ in orders])


class PowerQuery(unittest.TestCase):
    def test_a_rounded_division_is_a_decimal_first(self):
        """Snowflake's ROUND takes a rounding mode only for a decimal (docs.snowflake.com/en/sql-reference/functions/round, read 29 December 2026)."""
        for formula, wanted in (("Number.Round([ORDER_ID] / 4, 1)", [0.2, 0.5, 2.5]), ("Number.Round([ORDER_ID] / 4)", [0, 0, 2]), ("Int64.From([ORDER_ID] / 4)", [0, 0, 2]), ("Number.Round([ORDER_ID], 1)", [1, 2, 10])):
            with self.subTest(formula), duckdb.connect() as con:
                read = read_table(m(f'Added = Table.AddColumn(T, "part", each {formula})'), columns=[*COLS, ("part", "double")], dialect="snowflake")
                self.assertEqual(read.kind, "statement", read.reason)
                tree = sqlglot.parse_one(read.sql, read="snowflake")
                even = [each for each in tree.find_all(exp.Round) if "HALF_TO_EVEN" in each.sql("snowflake")]
                self.assertTrue(even, read.sql)
                for each in even:
                    if in_floating_point(each.this):
                        self.assertIsInstance(each.this, exp.Cast)
                        self.assertEqual(each.this.args["to"].this, exp.DataType.Type.DECIMAL)
                    each.replace(sqlglot.parse_one(f"ROUND_EVEN({each.this.sql('duckdb')}, {(each.args.get('decimals') or exp.Literal.number(0)).sql()})", read="duckdb"))
                source = tree.find(exp.Table)
                con.execute("CREATE TABLE source (ORDER_ID BIGINT, CHANNEL VARCHAR, STATUS VARCHAR, AMOUNT DECIMAL(18, 2), ORDER_DATE DATE, CUSTOMER_KEY BIGINT)")
                con.executemany("INSERT INTO source (ORDER_ID) VALUES (?)", [(1,), (2,), (10,)])
                source.replace(exp.to_table("source", alias=source.alias or None))
                rows = con.execute(tree.sql("duckdb")).fetchall()
                self.assertEqual(sorted(float(row[-1]) for row in rows), wanted)


class PaginatedReports(unittest.TestCase):
    """Their `/` divides in floating-point numbers too, and their Avg is an average in floating-point numbers."""

    def statement(self, expression, dialect, table):
        source = (Path(__file__).parent / "fixtures/powerbi/Sales.rdl").read_text(encoding="utf-8")
        self.assertIn("=Sum(Fields!amount.Value)", source)
        with tempfile.TemporaryDirectory() as folder:
            report = Path(folder) / "Sales.rdl"
            report.write_text(source.replace("=Sum(Fields!amount.Value)", expression).replace("shop.sales.orders_flat", table), encoding="utf-8")
            run = Runner(Path(folder) / "run")
            run.stage("s0_inputs.py", "--dialect", dialect, "--bi", str(report), "--bi-vendor", "powerbi-paginated")
            for step in ("a1_parse_bi", "a2_question_units", "a3_translate"):
                run.stage(step)
            made, = run.read("bi_candidates.json")["candidates"]
            return made["sql"]

    def test_the_same_number_on_every_database(self):
        rows = [("Bikes", 3), ("Bikes", 1), ("Bikes", 1), ("Gear", 4), ("Gear", 3)]
        cases = {"=Sum(Fields!amount.Value) / Count(Fields!amount.Value)": [5 / 3, 7 / 2], "=100 * Sum(Fields!amount.Value) / 7": [500 / 7, 100], "=Avg(Fields!amount.Value)": [5 / 3, 7 / 2],
                 "=(Max(Fields!amount.Value) - Min(Fields!amount.Value)) / Max(Fields!amount.Value) * 1000000": [2e6 / 3, 1e6 / 4]}
        for expression, wanted in cases.items():
            for dialect in ("sqlite", "duckdb", "snowflake"):
                con = sqlite3.connect(":memory:") if dialect == "sqlite" else duckdb.connect()
                with self.subTest(expression, dialect=dialect), closing(con):
                    con.execute("CREATE TABLE orders_flat (category VARCHAR, amount BIGINT, status VARCHAR)")
                    con.executemany("INSERT INTO orders_flat VALUES (?, ?, 'Paid')", rows)
                    sql = self.statement(expression, dialect, "main.orders_flat")
                    if dialect == "snowflake":
                        for macro in MACROS:
                            con.execute(macro)
                        sql = rounding(sql)
                    got = [value for _, value in sorted(con.execute(sql).fetchall())]
                    self.assertTrue(all(close(*each) for each in zip(got, wanted, strict=True)), (got, wanted))

    def test_databases_that_cut_or_round(self):
        for dialect in ("tsql", "redshift", "trino", "snowflake", "databricks"):
            with self.subTest(dialect=dialect):
                sql, _ = powerbi_rdl.translate("=Sum(Fields!a.Value) / Sum(Fields!b.Value) + Avg(Fields!a.Value)", {"a": "a", "b": "b"}, dialect)
                for node in sqlglot.parse_one(f"SELECT {sql}", read=dialect).find_all(exp.Div, exp.Avg):
                    self.assertTrue(in_floating_point(node.this), sql)
        self.assertEqual(powerbi_rdl.translate("=Sum(Fields!a.Value) / Sum(Fields!b.Value)", {"a": "a", "b": "b"}, "postgres")[0], "(SUM(a)) * 1.0 / (SUM(b))")


class Tableau(unittest.TestCase):
    def test_small_rates_and_whole_parts(self):
        rows = [("a", 3, 1234567), ("a", 0, 5), ("a", 1, 7), ("b", 1, 99999999), ("b", 1, 3), ("b", 0, 1), ("c", 19999999, 0)]
        of = {g: [r[1] for r in rows if r[0] == g] for g in "abc"}
        q, p, n = sum(r[1] for r in rows), sum(r[2] for r in rows), len(rows)
        means = [sum(each) / len(each) for each in of.values()]
        cases = {"SUM([q]) / SUM([p]) * 1000000": q / p * 1e6, "AVG([q]) * 1000000": q / n * 1e6, "SUM([q] / [p])": sum(r[1] / r[2] for r in rows if r[2]), "FLOOR(SUM([q]) / 10000004)": 1,
                 "INT(SUM([q]) / 20000006.5)": 0, "SUM([q]) / COUNT([q]) * 1000000": q / n * 1e6, "AVG({FIXED [g] : AVG([q])})": sum(means) / 3, "SUM([q]) / SUM({FIXED : SUM([p])})": q / p}
        over = {"SUM([q]) / TOTAL(SUM([q]))": [sum(each) / q for each in of.values()], "TOTAL(AVG([q]))": [q / n] * 3, "WINDOW_AVG(SUM([q]))": [q / 3] * 3,
                "RUNNING_AVG(SUM([q]))": [4, 3, q / 3], "WINDOW_AVG(AVG([q]))": [sum(means) / 3] * 3}
        for kind, decimals in (("BIGINT", 0), ("DECIMAL(18, 2)", 2)):
            with duckdb.connect() as con:
                for macro in MACROS:
                    con.execute(macro)
                con.execute(f"CREATE TABLE sales (g VARCHAR, q {kind}, p {kind})")
                con.executemany("INSERT INTO sales VALUES (?, ?, ?)", rows)
                for formula, wanted in {**cases, **over}.items():
                    with self.subTest(formula, kind=kind):
                        by = ["g"] if formula in over else []
                        measure = {"name": "answer", "formula": formula, "formula_language": "tableau-calc", **({"table_calc": {"addressing": ["g"], "partitioning": []}} if by else {})}
                        made = bicompile.compile_unit({"unit_id": "u", "warehouse_tables": ["sales"], "group_by": by, "measures": [measure], "filters": [], "top_n": None, "join_graph": []},
                                                      RULES, "snowflake", columns={"sales": {"g", "q", "p"}}, types={("sales", "g"): "string", ("sales", "q"): "real", ("sales", "p"): "real"})
                        self.assertTrue(made.sql, made.reason)
                        for row in con.execute(rounding(made.sql, decimals)).fetchall():
                            self.assertTrue(close(row[-1], wanted['abc'.index(row[0])] if by else wanted), (row, wanted))


class AggregatedExtracts(unittest.TestCase):
    def test_an_average_in_an_extract(self):
        """Tableau can keep one row per region with the average in it. SQL Server gives the average of whole numbers as a whole number."""
        for dialect in ("tsql", "redshift", "trino", "snowflake", "databricks", "duckdb"):
            with self.subTest(dialect=dialect), tempfile.TemporaryDirectory() as folder:
                book = Path(folder) / "w.twb"
                book.write_text(forms._workbook(forms._aggregated(forms._ds(), "Avg"), forms._sheet("sum", rows="", insts=forms._inst("amount", "Sum", "sum:amount:qk"), measure="sum:amount:qk")), encoding="utf-8")
                tables = TableauReader().parse(book, dialect=dialect)["tables"]
                sql, = [table["source_lineage"]["statement"] for table in tables if "AVG(" in str(table["source_lineage"].get("statement"))]
                average = sqlglot.parse_one(sql, read=dialect).find(exp.Avg)
                self.assertEqual(in_floating_point(average.this), dialect != "duckdb", sql)


class LevelsOfDetail(unittest.TestCase):
    def test_the_average_of_a_level_of_detail(self):
        """The average number of tickets per order. SQL Server and Redshift average whole numbers to a whole number, Snowflake keeps six decimals."""
        rows = [("a", 1), ("a", 2), ("a", 3), ("b", 4), ("b", 5), ("c", 6), ("c", 7), ("c", 8)]
        for formula, wanted in (("AVG({FIXED [o] : COUNT([t])})", 8 / 3), ("AVG({INCLUDE [o] : SUM([t])})", 12), ("AVG({FIXED [o] : COUNT([t])}) * 3 + SUM([t])", 44)):
            for dialect in ("tsql", "redshift", "trino", "snowflake", "databricks", "duckdb"):
                with self.subTest(formula, dialect=dialect):
                    made = bicompile.compile_unit({"unit_id": "u", "warehouse_tables": ["sales"], "group_by": [], "measures": [{"name": "answer", "formula": formula, "formula_language": "tableau-calc"}], "filters": [], "top_n": None, "join_graph": []},
                                                  RULES, dialect, columns={"sales": {"o", "t"}})
                    if dialect == "trino" and not made.sql:
                        continue        # it has no comparison for blank members
                    self.assertTrue(made.sql, made.reason)
                    for average in sqlglot.parse_one(made.sql, read=dialect).find_all(exp.Avg):
                        self.assertEqual(in_floating_point(average.this), dialect != "duckdb", made.sql)
                    if dialect in ("duckdb", "snowflake"):
                        with duckdb.connect() as con:
                            for macro in MACROS:
                                con.execute(macro)
                            con.execute("CREATE TABLE sales (o VARCHAR, t BIGINT)")
                            con.executemany("INSERT INTO sales VALUES (?, ?)", rows)
                            self.assertTrue(close(con.execute(rounding(made.sql) if dialect == "snowflake" else made.sql).fetchone()[0], wanted))


class Databricks(unittest.TestCase):
    """A decimal divided by a decimal stays a decimal there, and its scale is cut down to six when the digits run out (Databricks' page on `/`, Spark's
    migration guide on decimal operations). AVG keeps four decimals more than the column (Databricks' page on `avg`). All read 29 December 2026."""

    def test_a_rounded_division_is_a_decimal(self):
        """As on Snowflake: 23 / 40 is a tie as a decimal, and just below one as a floating-point number."""
        for formula, language in (("ROUND(DIVIDE(SUM(sales[q]),SUM(sales[p])),2)", "dax"), ("ROUND(AVG([q]) / 40, 2)", "tableau-calc")):
            made = bicompile.compile_unit({"unit_id": "u", "warehouse_tables": ["sales"], "group_by": [], "measures": [{"name": "answer", "formula": formula, "formula_language": language}], "filters": [], "top_n": None, "join_graph": []},
                                          RULES, "databricks", columns={"sales": {"q", "p"}})
            self.assertIn("ROUND(CAST(", made.sql)
            self.assertIn("AS DECIMAL(38, 12)), 2)", made.sql)
        read = read_table(m('Added = Table.AddColumn(T, "part", each Number.Round([ORDER_ID] / 4, 1))'), columns=[*COLS, ("part", "double")], dialect="databricks")
        self.assertRegex(read.sql, r"BROUND\(CAST\(.*AS DECIMAL\(38, 12\)\), 1\)")

    def test_it_divides_in_floating_point(self):
        for formula, language in (("DIVIDE(SUM(sales[q]),SUM(sales[p]))", "dax"), ("AVERAGE(sales[q])", "dax"), ("SUM([q]) / SUM([p])", "tableau-calc"), ("AVG([q])", "tableau-calc")):
            with self.subTest(formula):
                made = bicompile.compile_unit({"unit_id": "u", "warehouse_tables": ["sales"], "group_by": [], "measures": [{"name": "answer", "formula": formula, "formula_language": language}], "filters": [], "top_n": None, "join_graph": []},
                                              RULES, "databricks", columns={"sales": {"q", "p"}})
                for node in sqlglot.parse_one(made.sql, read="databricks").find_all(exp.Div, exp.Avg):
                    self.assertTrue(in_floating_point(node.this), made.sql)


if __name__ == "__main__":
    unittest.main()
