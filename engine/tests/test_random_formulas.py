"""Formulas as people write them, made at random with a fixed seed, over orders with blanks, zeros, refunds and members that nobody listed. Each
goes through the reader's own steps, and its answer is worked out in plain Python by `dax_shop_oracle`, which shares nothing with the engine. A
refusal is fine, a wrong number or a wrong text isn't."""
import collections
from contextlib import closing
from datetime import date
import math
import sqlite3
import unittest
from unittest.mock import patch

import plain_pytest  # noqa: F401  the engine's path, or a skip where its packages are missing
import duckdb

import dax_shop_oracle as dax
from dax_shop_oracle import CATEGORY, PRODUCT, REGION, STATUS, YEAR
from metrics_agent.lib import rules
from metrics_agent.plugs.readers import bicompile
import shop
import test_division_by_zero as division
import test_one_measure_asked_in_several_ways as ways
from test_dax_by_its_rules import FormulaCompiler, in_context

RULES = rules.load(bicompile.RULES)

PAGE, LATE = (REGION, "in", ["North", "West"]), (("Date", "Date"), ">=", date(2024, 2, 1))
PICKS = [(CATEGORY, "in", ["Bikes", "Gear"]), (PRODUCT, "in", ["Road Bike", "Helmet", "Pump"])]
TILES = {"whole": ([], []), "category": ([CATEGORY], []), "region": ([REGION], []), "region late": ([REGION], [LATE]), "year picked": ([YEAR], [PAGE]),
         "two": ([CATEGORY, YEAR], []), "status": ([STATUS], []), "two picks": ([REGION], PICKS), "product": ([PRODUCT], [])}
SEED, FORMULAS = 20261229, 60        # each test has a seed of its own. More of them, or other ones: change these two


def same(one, other):
    if isinstance(one, float) and isinstance(other, (int, float)) and not (math.isfinite(one) and math.isfinite(other)):
        return one == other or math.isnan(one) and math.isnan(other)
    return ways.close(one, other)


def differences(nodes, dialect, tiles=TILES):
    """{(formula, tile): (group, what it should be, what it is)}, and how many were right, refused or not certain."""
    formulas = {**{name: node.dax for name, node in dax.MEASURES.items()}, **{f"f{n}": node.dax for n, node in enumerate(nodes)}}
    asked = [(f"f{n}|{tile}", f"f{n}", by or None, [(*column, op, value) for column, op, value in page]) for n in range(len(nodes)) for tile, (by, page) in tiles.items()]
    got, wrong, tally = ways.translated(formulas, asked, dialect), {}, collections.Counter()
    con = shop.sqlite_file(sqlite3) if dialect == "sqlite" else shop.database(duckdb)
    with closing(con), dax.more_orders(con, "orders" if dialect == "sqlite" else "shop.sales.orders"):
        for title, statements in got.items():
            name, tile = title.split("|")
            node, divided = nodes[int(name[1:])], set()
            if isinstance(statements, str):
                tally["refused"] += 1
                continue
            try:
                wanted = dax.visual(node, *tiles[tile], divided)
            except dax.Unsure:
                tally["not certain"] += 1
                continue
            names, rows = ways.ask(con, statements[0][1].replace("shop.sales.", "") if dialect == "sqlite" else statements[0][1])
            at = names.index(name)
            order = [names.index(shop.physical(column[1]).lower() if shop.physical(column[1]).lower() in names else column[1].lower()) for column in tiles[tile][0]]
            have = {tuple(dax.key(row[i]) for i in order): row[at] for row in rows if row[at] is not None}
            if dialect == "sqlite":        # it has no NaN, and leaves such a number out
                wanted = {group: value for group, value in wanted.items() if value == value and (group in have or group not in divided)}
            off = next((group for group in {**wanted, **have} if not (group in wanted and group in have and same(have[group], wanted[group]))), None)
            tally["right" if off is None else "wrong"] += 1
            if off is not None:
                wrong[node.dax, tile] = off, wanted.get(off), have.get(off)
    return wrong, tally


class Everyday(unittest.TestCase):
    def check(self, dialect, seed, writer=dax.Everyday):
        writer = writer(seed)
        nodes = {node.dax: node for node in (writer.formula() for _ in range(FORMULAS)) if len(node.dax) < 500}
        wrong, tally = differences(list(nodes.values()), dialect)
        self.assertEqual(wrong, {})
        self.assertGreater(tally["right"], 6 * len(nodes), tally)

    def test_by_the_known_shapes(self):
        self.check("duckdb", SEED)

    def test_by_the_rules_of_dax(self):
        with patch.object(FormulaCompiler, "compile_unit", in_context):
            self.check("duckdb", SEED + 1)

    def test_on_sqlite(self):
        self.check("sqlite", SEED + 2)

    def test_a_table_as_the_filter(self):
        self.check("duckdb", SEED + 3, dax.AroundATable)


REVENUE, ORDERS, AVERAGE = (dax.measure(name, dax.MEASURES[name]) for name in ("Revenue", "Order Count", "Average Order"))
IN_2024, NORTH = dax.change_test(YEAR, "=", 2024), dax.change_test(REGION, "=", "North")
YTD = dax.calc(REVENUE, dax.change_table(dax.year_so_far()))
BIG = dax.filtered(dax.bare("Orders"), dax.test(">", dax.cell(dax.AMOUNT), dax.fixed(20)))
FOUND = {
    "an outer filter that an inner ALL takes away": [dax.calc(dax.two("/", REVENUE, dax.calc(REVENUE, inner)), outer) for inner, outer in (
        (dax.change_gone("Date"), IN_2024), (dax.change_gone(YEAR), IN_2024), (dax.change_gone("Customers"), NORTH), (dax.change_gone("Orders"), IN_2024), (dax.change_except("Customers", REGION), NORTH),
        (dax.change_table(dax.all_of(YEAR)), IN_2024), (dax.change_gone("Customers"), IN_2024), (dax.change_test(YEAR, "=", 2025), IN_2024))],
    "an outer period that an inner ALL takes away": [dax.calc(dax.two("/", REVENUE, dax.calc(REVENUE, inner)), dax.change_table(dax.shifted("SAMEPERIODLASTYEAR('Date'[Date])", -12)))
                                                    for inner in (dax.change_gone("Date"), dax.change_gone("Orders"), dax.change_gone(YEAR), dax.change_gone("Customers"))],
    "a number of a wider context joined to a text": [dax.beside("n: ", dax.calc(REVENUE, IN_2024)), dax.beside("n: ", dax.calc(REVENUE, dax.change_gone("Products")))],
    "a year picked around year to date": [dax.calc(YTD, IN_2024), dax.calc(dax.two("-", YTD, REVENUE), IN_2024), dax.calc(dax.two("/", YTD, ORDERS), IN_2024)],
    "two blanks are equal where there are no orders": [dax.when(dax.test(op, ORDERS, AVERAGE), dax.fixed("yes"), dax.fixed("no")) for op in ("=", "<>", ">=", "<")],
    "a list's column asked for each of its members": [dax.over("SUM", dax.values_of(REGION), dax.when(dax.has_one(REGION), ORDERS))],
    "a blank counts as 0 behind a function": [dax.when(dax.test("=", dax.if_error(dax.two("/", AVERAGE, dax.of_column("MAX", dax.AMOUNT)), dax.fixed(0)), dax.over("MAX", dax.values_of(REGION), AVERAGE)), dax.fixed(1), dax.fixed(2)),
                                             dax.when(dax.test("<=", dax.switch([(dax.test(">", ORDERS, REVENUE), ORDERS)], None), dax.over("MIN", dax.values_of(CATEGORY), REVENUE)), dax.fixed(1), dax.fixed(2))],
    "the visual's own column under the warehouse's name": [dax.by_sign(REVENUE, dax.when(dax.test("=", dax.selected_value(column), dax.fixed(value)), ORDERS, AVERAGE)) for column, value in ((REGION, "North"), (CATEGORY, "Bikes"))],
    "a table's rows around a measure that replaces a filter": [dax.calc(inner, dax.change_table(rows)) for rows in (BIG, dax.filtered(dax.all_table("Orders"), dax.test(">", dax.cell(dax.QUANTITY), dax.fixed(1)))) for inner in (
        dax.calc(REVENUE, dax.change_test(STATUS, "=", "Paid")), dax.calc(REVENUE, dax.change_test(CATEGORY, "=", "Bikes")), dax.two("/", dax.calc(REVENUE, NORTH), REVENUE))],
    "one value of a column that the CALCULATE around it filters": [dax.calc(inner, dax.change_test(*test)) for inner, test in (
        (dax.when(dax.has_one(YEAR), REVENUE), (YEAR, "=", 2025)), (dax.when(dax.has_one(YEAR), REVENUE, ORDERS), (YEAR, "=", 2025, True)), (dax.when(dax.has_one(CATEGORY), REVENUE, ORDERS), (PRODUCT, "=", "Road Bike")),
        (dax.when(dax.has_one(YEAR), REVENUE, ORDERS), (CATEGORY, "=", "Bikes")), (dax.when(dax.test("=", dax.selected_value(REGION), dax.fixed("North")), REVENUE, ORDERS), (REGION, "=", "North")))],
    "the members that nobody listed are one value": [dax.when(dax.has_one(column), dax.fixed("one"), dax.fixed("more")) for column in (CATEGORY, PRODUCT, REGION, STATUS)]}


class WhatTheyFound(unittest.TestCase):
    """Each of these was a wrong answer once."""

    def test_an_error_in_one_row(self):
        """The query failed. IFERROR for each row is another thing, and works."""
        self.assertNotEqual(division.made("IFERROR(SUMX(Sales,Sales[v]/Sales[w]),0)", "duckdb").coverage, "translated")
        got = division.made("SUMX(Sales,IFERROR(Sales[v]/Sales[w],100))", "duckdb")
        self.assertEqual(division.run(got.sql, "duckdb"), {"a": 2.5, "b": 100, "c": 3, "d": 100, "m": 100, "z": 100})

    def test_a_number_joined_to_a_text(self):
        """Power BI's recorded answers: 3.0 & "" is 3, and (0.1 + 0.2) & "" is 0.3."""
        for dialect in ("duckdb", "sqlite"):
            con = sqlite3.connect(":memory:") if dialect == "sqlite" else duckdb.connect()
            with closing(con):
                for formula, wanted in (('3.0 & ""', "3"), ('(0.1+0.2) & ""', "0.3"), ('"n: " & 1234567.5', "n: 1234567.5"), ('"x" & BLANK()', "x"), ('-7 & "%"', "-7%")):
                    with self.subTest(formula, dialect=dialect):
                        sql, _ = bicompile.compile_expression(formula, "dax", RULES, "t", dialect)
                        self.assertEqual(con.execute(f"SELECT {sql}").fetchone()[0], wanted)
        for formula in ('"n: " & [Rate]', '"n: " & ROUND([Rate],2)'):
            for dialect in ("duckdb", "sqlite"):
                with self.subTest(formula, dialect=dialect):
                    self.assertEqual(division.run(division.made(formula, dialect).sql, dialect)["a"], "n: 2.5")
        for dialect in ("snowflake", "databricks", "postgres", "redshift", "trino"):
            zeros = "RTRIM(RTRIM(" if dialect == "snowflake" else "TRIM(TRAILING '0'"
            for measure, exact in (('"n: " & SUM(Sales[v])', True), ('"n: " & ROUND(DIVIDE([V],[W])*100,1) & "%"', True), ('"n: " & INT([V]/3)', True), ('"n: " & DIVIDE([V],[W])', False), ('"n: " & [Rate]', False)):
                with self.subTest(measure, dialect=dialect):       # fifteen digits of a third have no form there, and it stays as the database writes it
                    got = division.made(measure, dialect, by=())
                    self.assertEqual((got.coverage, zeros in got.sql), ("translated", exact))

    def test_no_answer_is_given_up_where_nothing_else_takes_over(self):
        """The second route adds the row of the members that nobody listed. Trino has none for a table by a column, and keeps its answer without that row."""
        formulas = {"brand": "SELECTEDVALUE(Products[Category])", "or": 'SELECTEDVALUE(Products[Category],"many")', "is": 'IF(SELECTEDVALUE(Products[Category])="Bikes",1,0)'}
        beside = {"another table": 'CALCULATE(IF(HASONEVALUE(\'Date\'[Year]),SUM(Orders[Amount]),0),Products[Category]="Bikes")',
                  "its own rows": 'CALCULATE(IF(SELECTEDVALUE(Products[Category])="Bikes",SUM(Orders[Amount]),0),Orders[Amount]>10)'}
        asked = [(name, name, CATEGORY, [], "tableEx") for name in formulas] + [(name, name, STATUS, [], "tableEx") for name in beside]
        for dialect in ("trino", "duckdb", "snowflake"):
            for title, got in ways.translated({**formulas, **beside}, asked, dialect).items():
                with self.subTest(title, dialect=dialect):
                    self.assertIsInstance(got, list, got)

    def test_each(self):
        for cause, nodes in FOUND.items():
            for dialect in ("duckdb", "sqlite"):
                with self.subTest(cause, dialect=dialect):
                    wrong, tally = differences(nodes, dialect)
                    self.assertEqual(wrong, {})
                    self.assertGreater(tally["right"], 0 if dialect == "duckdb" else -1)        # SQLite has no year to date yet


LAST_YEAR, YEAR_TO_DATE = dax.change_table(dax.shifted("DATEADD('Date'[Date],-1,YEAR)", -12)), dax.change_table(dax.year_so_far())
BUYER, OPEN, PAID = dax.ORDER_CUSTOMER, (STATUS, "in", ["Open"]), dax.change_test(STATUS, "=", "Paid")


class SeveralFilters(unittest.TestCase):
    """Every filter argument of a CALCULATE is worked out in the outer context, then they apply together, and a filter on a column replaces the outer
    one on that column. learn.microsoft.com/en-us/dax/calculate-function-dax, dated 2026-06-29, has the last part: "the existing filters are
    overwritten by the new filters". Power BI's recorded answers have the first: beside REMOVEFILTERS('Date') and the year before, VALUES still gives
    the outer week."""

    def test_a_period_beside_a_filter_on_a_picked_column(self):
        picked = {**{tile: TILES[tile] for tile in ("two picks", "region late", "category")}, "2024": ([], [(YEAR, "in", [2024])]), "2025": ([], [(YEAR, "in", [2025])]),
                  "by region in 2025": ([REGION], [(YEAR, "in", [2025])]), "by year, two of them": ([YEAR], [(YEAR, "in", [2024, 2025])])}
        tests = (YEAR, "=", 2024), (YEAR, "=", 2025), (CATEGORY, "=", "Bikes"), (CATEGORY, "=", "Boats"), (REGION, "=", "South"), (STATUS, "=", "Paid")
        nodes = [dax.calc(REVENUE, dax.change_test(*test), period) for test in tests for period in (LAST_YEAR, YEAR_TO_DATE)]
        nodes += [dax.calc(dax.calc(REVENUE, dax.change_test(*test)), period) for test in tests for period in (LAST_YEAR, YEAR_TO_DATE)]
        wrong, tally = differences(nodes, "duckdb", picked)
        self.assertEqual((wrong, tally), ({}, {"right": len(nodes) * len(picked)}))

    def test_another_year_than_the_picked_one(self):
        """The days up to the end of 2025 are days of 2025, so none is left beside the year 2024."""
        formulas = {"both": "CALCULATE(SUM(Orders[Amount]),'Date'[Year]=2024,DATESYTD('Date'[Date]))", "year": "CALCULATE(SUM(Orders[Amount]),'Date'[Year]=2024)"}
        got = ways.translated(formulas, [(f"{name}|{year}", name, None, [(*YEAR, "in", [year])]) for name in formulas for year in (2024, 2025)], "duckdb")
        with closing(shop.database(duckdb)) as con:
            found = {title: con.execute(statements[0][1]).fetchone()[0] for title, statements in got.items()}
        self.assertIsNotNone(found["year|2024"])
        self.assertEqual(found, {"year|2024": found["year|2024"], "year|2025": found["year|2024"], "both|2024": found["year|2024"], "both|2025": None})

    def test_a_value_that_the_page_has_picked_already(self):
        """All the rows that the measure asks for are among the picked ones, so nothing is lost with the replaced filter."""
        paid, north, everything = dax.calc(REVENUE, PAID), dax.calc(REVENUE, dax.change_test(REGION, "=", "north")), dax.filtered(dax.all_table("Orders"), dax.test(">", dax.cell(dax.QUANTITY), dax.fixed(1)))
        nodes = [dax.calc(paid, dax.change_table(BIG)), dax.calc(dax.two("/", north, REVENUE), dax.change_table(BIG)), dax.calc(paid, dax.change_table(everything))]
        picked = [(STATUS, "in", ["Open", "Paid"]), PAGE]
        self.assertEqual(differences(nodes, "duckdb", {"by year": ([YEAR], picked), "card": ([], picked)}), ({}, {"right": 6}))

    def test_a_table_that_holds_the_replaced_column(self):
        """The open orders, and a measure that asks for the paid ones: what is left of the table without its status isn't known. Only their buyers is another matter."""
        asked = dax.calc(dax.calc(REVENUE, PAID), dax.change_table(dax.values_of(BUYER)))
        self.assertEqual(differences([asked], "duckdb", {"open": ([], [OPEN]), "open by region": ([REGION], [OPEN])}), ({}, {"right": 2}))
        formulas = {"Paid": 'CALCULATE(SUM(Orders[Amount]),Orders[Status]="Paid")', "rows": "CALCULATE([Paid],FILTER(Orders,Orders[Quantity]>0))",
                    "beside": 'CALCULATE(SUM(Orders[Amount]),FILTER(Orders,Orders[Quantity]>0),Orders[Status]="Paid")'}
        for dialect in ("duckdb", "snowflake"):
            with patch.object(FormulaCompiler, "compile_unit", in_context):
                got = ways.translated(formulas, [(name, name, None, [(*STATUS, "in", ["Open", "Refunded"])]) for name in ("rows", "beside")], dialect)
            for title, reason in got.items():
                with self.subTest(title, dialect=dialect):
                    self.assertIn("A table selection depends on a filter replaced by another argument", reason)


class ErrorsInsideCalculate(unittest.TestCase):
    def test_a_share_of_the_total(self):
        """IFERROR sees the division by zero, or by nothing, on either side of the CALCULATE."""
        total, bikes, units = dax.calc(REVENUE, dax.change_gone("Products")), dax.calc(REVENUE, dax.change_test(CATEGORY, "=", "Bikes")), dax.measure("Units", dax.MEASURES["Units"])
        zero, buyers = dax.fixed(0), dax.measure("Buyers", dax.MEASURES["Buyers"])
        nodes = [dax.if_error(dax.by_sign(REVENUE, total), zero), dax.if_error(dax.by_sign(bikes, REVENUE), zero), dax.if_error(dax.by_sign(REVENUE, dax.calc(REVENUE, dax.change_gone(CATEGORY))), zero),
                 dax.if_error(dax.calc(dax.by_sign(REVENUE, units), dax.change_test(REGION, "=", "West")), zero), dax.if_error(dax.by_sign(dax.calc(ORDERS, LAST_YEAR), buyers), ORDERS),
                 dax.if_error(dax.by_sign(dax.two("-", REVENUE, dax.calc(REVENUE, LAST_YEAR)), dax.calc(REVENUE, LAST_YEAR)), zero)]
        for name, way in (("as shipped", FormulaCompiler.compile_unit), ("by the rules of DAX", in_context)):
            with self.subTest(name), patch.object(FormulaCompiler, "compile_unit", way):
                self.assertEqual(differences(nodes, "duckdb"), ({}, {"right": len(nodes) * len(TILES)}))

    def test_a_division_in_the_filter_is_not_looked_at(self):
        formulas = {"Price": "SUM(Orders[Amount])/SUM(Orders[Quantity])", "rows": "IFERROR(CALCULATE(SUM(Orders[Amount]),FILTER(Orders,Orders[Amount]/Orders[Quantity]>5)),0)",
                    "a measure": "IFERROR(CALCULATE(SUM(Orders[Amount]),FILTER(VALUES(Orders[Status]),[Price]>5)),0)"}
        with patch.object(FormulaCompiler, "compile_unit", in_context):
            for title, reason in ways.translated(formulas, [(name, name, None, []) for name in ("rows", "a measure")], "duckdb").items():
                with self.subTest(title):
                    self.assertIn("cannot be checked", reason)


if __name__ == "__main__":
    unittest.main()
