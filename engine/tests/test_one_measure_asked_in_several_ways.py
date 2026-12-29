"""One measure, asked in several ways: on a card, in a table, in a matrix, as the total of both, alone and beside a measure that has
nothing to do with it. The page's filters are the same each time, so the number has to be the same each time, or there is a reason
why it isn't given. All of it goes through the reader's own steps, from the report file to the statement, and nothing is replaced."""
import collections
import functools
from decimal import Decimal
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest

import plain_pytest  # noqa: F401  the engine's path, or a skip where its packages are missing
import duckdb

import shop
from engine_steps import Runner
from metrics_agent.lib import rules
from metrics_agent.plugs.readers import bicompile

PLAIN, SECOND = "Rows", "Clock"      # a neighbour that the known shapes write, and one that only DAX's own rules write
NEIGHBOURS = {PLAIN: "COUNTROWS(Orders)", SECOND: "TIME(1,2,3)"}
CATEGORY, REGION, YEAR, STATUS = ("Products", "Category"), ("Customers", "Region"), ("Date", "Year"), ("Orders", "Status")
REFUNDED = ("Orders", "Status", "in", ["Refunded"])
BIKES = ("Products", "Category", "in", ["Bikes"])
TWO_PICKS = [("Products", "Category", "in", ["Bikes", "Gear"]), ("Products", "Product Name", "in", ["Road Bike", "Helmet", "Pump"])]
PAGE_2024 = ("Date", "Year", "in", [2024])
BASE = {"Revenue": "SUM(Orders[Amount])", "Order Count": "COUNTROWS(Orders)"}
MEASURES = {
    "sum": "[Revenue]",
    "count": "[Order Count]",
    "customers of the list": "COUNTROWS(VALUES(Customers[Customer ID]))",
    "customers listed": "COUNTROWS(DISTINCT(Customers[Customer ID]))",
    "customers who bought": "DISTINCTCOUNT(Orders[Customer ID])",
    "quantities": "COUNTROWS(VALUES(Orders[Quantity]))",
    "quantities selected": "COUNTROWS(ALLSELECTED(Orders[Quantity]))",
    "all categories": "CALCULATE([Revenue],REMOVEFILTERS(Products[Category]))",
    "all products": "CALCULATE([Revenue],ALL(Products))",
    "share of all": "DIVIDE([Revenue],CALCULATE([Revenue],ALL(Products)))",
    "share of the selection": "DIVIDE([Revenue],CALCULATE([Revenue],ALLSELECTED(Products)))",
    "bikes only": 'CALCULATE([Revenue],Products[Category]="Bikes")',
    "large orders": "COUNTROWS(FILTER(Orders,Orders[Amount]>50))",
    "best product": "MAXX(VALUES(Products[Product ID]),[Revenue])",
    "mean of customers": "AVERAGEX(VALUES(Customers[Customer ID]),[Revenue])",
    "rank of the products": "RANKX(ALL(Products[Product Name]),[Revenue])",
    "shipped": "CALCULATE([Revenue],USERELATIONSHIP(Orders[Ship Date],'Date'[Date]))",
    "shipped without a day": "CALCULATE([Order Count],USERELATIONSHIP(Orders[Ship Date],'Date'[Date]),ISBLANK('Date'[Date]))",
    "ordered without a day": "CALCULATE([Order Count],ISBLANK('Date'[Date]))",
    "year before": "CALCULATE([Revenue],SAMEPERIODLASTYEAR('Date'[Date]))",
    "year to date": "TOTALYTD([Revenue],'Date'[Date])",
    "product before": "CALCULATE([Revenue],OFFSET(-1,ALLSELECTED(Products[Product Name]),ORDERBY(Products[Product Name],ASC)))",
    "three smallest": "COUNTROWS(TOPN(3,Orders,Orders[Amount],ASC))",
    "one category": 'SELECTEDVALUE(Products[Category],"several")',
    "without a day": "COUNTBLANK(Orders[Order Date])",
    "without a number": "COUNTBLANK(Orders[Order ID])",
    "none or some": 'IF([Revenue]>100,"many","few")',
    "zero instead of blank": "[Revenue]+0",
}
PAGES = {"no pick": (CATEGORY, []), "a status": (REGION, [REFUNDED]), "bikes": (YEAR, [BIKES]), "two on one table": (REGION, TWO_PICKS),
         "a year": (STATUS, [PAGE_2024])}
ON_SQLITE = [
    "TIME(1,2,3)", "HOUR(TIME(25,2,3))", "MINUTE(TIME(1,2,3))", "SECOND(TIME(1,2,3))", "YEAR(MAX('Date'[Date]))", "QUARTER(MAX('Date'[Date]))",
    "WEEKDAY(MAX(Orders[Order Date]),2)", "MAX(Orders[Ship Date])", 'LEFT("abc",2)', 'LEFT("abc",9)', 'RIGHT("abc",2)', 'RIGHT("abc",9)', 'RIGHT("abc",0)',
    'MID("abcd",2,2)', 'LEN("abc")', 'UPPER("abc")', 'SUBSTITUTE("abcb","b","x")', '"n: " & [Order Count]', "FLOOR(7.5,2)", "CEILING(7.5,2)",
    "MOD([Order Count],3)", "INT([Revenue]/7)", "LN([Revenue])", "LOG([Revenue],2)", "SQRT([Revenue])", "ROUND([Revenue]/7,2)", "DIVIDE([Revenue],7)",
    "IF(ISBLANK([Revenue]),1,2)", "SWITCH(TRUE(),[Revenue]>1,1,2)", "COALESCE(BLANK(),[Revenue])", "AVERAGE(Orders[Amount])", "DISTINCTCOUNT(Orders[Status])",
    'SELECTEDVALUE(Orders[Status],"several")', "SUMX(Orders,Orders[Amount]*2)", "AVERAGEX(Orders,Orders[Amount]*2)", "MAXX(Orders,Orders[Amount]*2)",
    "MEDIANX(Orders,Orders[Amount])", "PERCENTILEX.INC(Orders,Orders[Amount],0.3)", "COUNTROWS(FILTER(Orders,Orders[Amount]>5))",
    "SUMX(GENERATESERIES(1,5),[Value])", "STDEV.S(Orders[Amount])", "STDEV.P(Orders[Amount])", "VAR.S(Orders[Amount])", "VAR.P(Orders[Amount])",
    "STDEVX.P(Orders,Orders[Amount])", "VARX.S(Orders,Orders[Amount])", "MEDIAN(Orders[Amount])", 'TRIM(" a  b ")', "DATE(2024,2,30)"]
NOT_ON_SQLITE = ON_SQLITE[-9:]


def translated(formulas, tiles, dialect="duckdb", kind="tables"):
    """What the reader's own steps make of a report: {tile: a refusal, or its statement and those of its totals, each with what it leaves out}."""
    with tempfile.TemporaryDirectory() as folder:
        report = shop.write_report(Path(folder) / "report", {**BASE, **NEIGHBOURS, **formulas}, tiles, kind)
        run = Runner(Path(folder) / "run")
        run.stage("s0_inputs.py", "--dialect", dialect, "--bi", str(report), "--bi-vendor", "powerbi")
        for each in ("a1_parse_bi", "a2_question_units", "a3_translate"):
            run.stage(each)
        title = {unit["unit_id"]: unit["title"] for unit in run.read("question_units.json")["units"]}
        made = run.read("a3_compile_report.json")
        partial = {each["candidate_id"]: each["reason"] for each in made["partial_units"]}
        found = {title[each["unit_id"]]: each["reason"] for each in made["refused"]}
        for each in run.read("bi_candidates.json")["candidates"]:
            why = partial.get(each["candidate_id"]) or each["untranslatable"] and each["untranslatable"][0]["why"]
            found[title[each["provenance"]["bi"]["unit_id"]]] = why or [(None, each["sql"])] + [
                (total.get("reason"), total.get("sql")) for total in each.get("totals") or []]
        return found


def ask(con, sql):
    cursor = con.execute(sql)
    names = [each[0].lower() for each in cursor.description]
    return names, cursor.fetchall()


def close(one, other):
    numbers = [float(v) if isinstance(v, (int, float, Decimal)) and not isinstance(v, bool) else v for v in (one, other)]
    return numbers[0] == numbers[1] or all(isinstance(v, float) for v in numbers) and abs(numbers[0] - numbers[1]) <= 1e-9 * max(1, abs(numbers[0]))


class OneMeasureInSeveralWays(unittest.TestCase):
    @functools.cached_property
    def asked(self):
        """{(measure, page): {"total" or a member: {way: value}}}, and the refusals {(measure, page, way): why}."""
        tiles, key = [], {}
        for page, (by, picks) in PAGES.items():
            for name in MEASURES:
                for way, kind, group in (("card", "card", None), ("table", "tableEx", by), ("matrix", "pivotTable", by)):
                    for beside in ("", PLAIN, SECOND):
                        title = f"t{len(tiles)}"
                        key[title] = name, page, f"{way} {beside}".strip()
                        tiles.append((title, [name, beside] if beside else name, group, picks, kind))
        totals, members, refused = collections.defaultdict(dict), collections.defaultdict(dict), {}
        with shop.database(duckdb) as con:
            for title, got in translated(MEASURES, tiles).items():
                name, page, way = key[title]
                if isinstance(got, str):
                    refused[name, page, way] = got
                    continue
                for nr, (without, sql) in enumerate(got):
                    names, rows = ask(con, sql) if sql else ([], [])
                    if name.replace(" ", "_") not in names:
                        self.assertTrue(without, (name, page, way))        # left out, and it says why
                        refused[name, page, way + " total"] = without
                        continue
                    at = names.index(name.replace(" ", "_"))
                    if nr or way.startswith("card"):
                        self.assertLessEqual(len(rows), 1, (name, page, way))
                        totals[name, page][way + (" total" if nr else "")] = rows[0][at] if rows else None
                    else:
                        members[name, page][way] = {row[0]: row[at] for row in rows}
        found = {}
        for each in totals.keys() | members.keys():
            shown = set().union(*members[each].values())
            # A row that a visual leaves out is a blank.
            found[each] = {**{member: {way: rows.get(member) for way, rows in members[each].items()} for member in shown}, "total": totals[each]}
        return found, refused

    def test_every_way(self):
        found, refused = self.asked
        for (name, page), spots in found.items():
            for spot, ways in spots.items():
                with self.subTest(name, page=page, at=spot):
                    first = next(iter(ways.values()), None)
                    self.assertTrue(all(close(first, value) for value in ways.values()), (MEASURES[name], ways))
        # Refusals are allowed, a check that compares nothing isn't.
        self.assertGreater(sum(len(ways) for spots in found.values() for ways in spots.values()), 2500)
        self.assertLess(len(refused), 200, collections.Counter(refused.values()).most_common(5))
        # A few of them are worked out here, so that all the ways can't be wrong together.
        listed = {c[0] for c in shop.CUSTOMERS}
        unlisted = any(o.customer not in listed for o in shop.ORDERS)
        picked = {p[0] for p in shop.PRODUCTS if p[2] in ("Bikes", "Gear") and p[1] in ("Road Bike", "Helmet", "Pump")}
        kept = {p[0] for p in shop.PRODUCTS if p[1] in {q[1] for q in shop.PRODUCTS if q[0] in picked}}
        for name, page, wanted in (
                ("customers of the list", "no pick", len(listed) + unlisted), ("customers listed", "no pick", len(listed)),
                # Only a pick on the column itself counts for ALLSELECTED of a column, and there is none.
                ("quantities selected", "a status", len({o.quantity for o in shop.ORDERS})),
                # Two picks on one table are one filter: it keeps the products that both name, so without the category the pump stays out.
                ("all categories", "two on one table", sum(o.amount or 0 for o in shop.ORDERS if o.product in kept)),
                ("shipped without a day", "no pick", sum(o.ship is None or o.ship.year > 2025 for o in shop.ORDERS)),
                # On a card no product is the current one, so none comes before it, and the numbers beside it stay.
                ("sum", "no pick", sum(o.amount or 0 for o in shop.ORDERS))):
            with self.subTest(name, page=page):
                ways = found[name, page]["total"]
                self.assertGreater(len(ways), 5)
                for way, value in ways.items():
                    self.assertEqual(value, wanted, way)

    def test_a_blank_number_leaves_the_others_on_the_card(self):
        formulas = {"before": MEASURES["product before"], "none": 'CALCULATE([Revenue],Products[Category]="Boats")',
                    "in a row": f"IF(ISINSCOPE(Products[Product Name]),{MEASURES['product before']})"}
        tiles = [("all", ["Revenue", "before", "none", PLAIN], None, []), ("two", ["before", "Revenue"], None, []),
                 ("beside both", ["Revenue", "in a row", PLAIN, SECOND], None, []), ("beside", ["Revenue", "in a row", SECOND], None, [])]
        with shop.database(duckdb) as con:
            for title, got in translated(formulas, tiles).items():
                with self.subTest(title):
                    names, rows = ask(con, got[0][1])
                    self.assertEqual(len(rows), 1)
                    self.assertEqual(dict(zip(names, rows[0]))["revenue"], sum(o.amount or 0 for o in shop.ORDERS))


class Totals(unittest.TestCase):
    def test_each_total_is_there_once_and_runs(self):
        """Also where a query that someone typed stands behind a table, and for a number that is put together from parts."""
        formulas = {"share": "DIVIDE(CALCULATE([Revenue],Products[Category]=\"Bikes\"),[Revenue])", "difference": "[Order Count]-DISTINCTCOUNT(Orders[Customer ID])",
                    "large buyers": "COALESCE(COUNTROWS(FILTER(DISTINCT(Orders[Customer ID]),[Revenue]>50)),0)",
                    "above the mean": "[Revenue]-AVERAGEX(VALUES(Products[Category]),[Revenue])"}
        tiles = [(f"{name}|{kind}", name, [REGION, YEAR] if kind == "pivotTable" else REGION, [], kind) for name in formulas for kind in ("card", "tableEx", "pivotTable")]
        tiles = [(title, name, None if kind == "card" else by, picks, kind) for title, name, by, picks, kind in tiles]
        plain, typed = translated(formulas, tiles), translated(formulas, tiles, kind="queries")
        with shop.database(duckdb) as con:
            for name in formulas:
                whole = ask(con, plain[f"{name}|card"][0][1])[1][0][0]
                for kind, wanted in (("tableEx", 1), ("pivotTable", 2)):
                    for got in (plain, typed):
                        with self.subTest(name, kind=kind, typed=got is typed):
                            totals = [sql for _, sql in got[f"{name}|{kind}"][1:]]
                            self.assertEqual(len(totals), wanted)
                            answers = [ask(con, sql) for sql in totals]
                            self.assertTrue(any(len(names) == 1 and close(rows[0][0], whole) for names, rows in answers))


class CountBlank(unittest.TestCase):
    """learn.microsoft.com/en-us/dax/countblank-function-dax, last updated 2026-11-04: "If there are no rows, or if there are rows but
    none of them is blank, the function returns a blank. COUNTBLANK never returns 0." """

    def test_some_none_all_and_no_rows(self):
        formulas = {"some": "COUNTBLANK(Orders[Amount])", "none": "COUNTBLANK(Orders[Order ID])",
                    "all": "CALCULATE(COUNTBLANK(Orders[Order Date]),ISBLANK(Orders[Order Date]))", "no rows": 'CALCULATE(COUNTBLANK(Orders[Amount]),Orders[Status]="Lost")',
                    "asked": "IF(ISBLANK(COUNTBLANK(Orders[Order ID])),99,COUNTBLANK(Orders[Order ID]))"}
        wanted = {"some": sum(o.amount is None for o in shop.ORDERS), "none": None, "all": sum(o.date is None for o in shop.ORDERS), "no rows": None, "asked": 99}
        tiles = [(f"{name}|{kind}|{beside}", [name, beside] if beside else name, None if kind == "card" else STATUS, [], kind)
                 for name in formulas for kind in ("card", "tableEx", "pivotTable") for beside in ("", PLAIN, SECOND)]
        got = translated(formulas, tiles)
        with shop.database(duckdb) as con:
            for title, each in got.items():
                name, kind, _ = title.split("|")
                with self.subTest(title):
                    names, rows = ask(con, each[-1][1])           # the card, or the total
                    self.assertEqual(rows[0][names.index(name.replace(" ", "_"))], wanted[name])
                    names, rows = ask(con, each[0][1])
                    self.assertNotIn(0, [row[names.index(name.replace(" ", "_"))] for row in rows])


class Orders(unittest.TestCase):
    """The argument that says up or down: 0, FALSE and DESC, or 1, TRUE and ASC, as learn.microsoft.com/en-us/dax/topn-function-dax (last
    updated 2024-04-25) and the page on RANKX list them. A direction that is left out has its own default."""
    AMOUNTS = sorted(o.amount for o in shop.ORDERS if o.amount is not None)

    def run_all(self, formulas):
        with shop.database(duckdb) as con:
            got = translated(formulas, [(name, name, None, []) for name in formulas])
            return {name: ask(con, each[0][1])[1][0][0] if isinstance(each, list) else each for name, each in got.items()}

    def test_every_way_to_say_it(self):
        up = {"ASC", "1", "TRUE()", "TRUE", "asc"}
        ways = [*up, "DESC", "0", "FALSE()", "FALSE", ""]
        formulas = {f"top {i}": f"MAXX(TOPN(2,FILTER(Orders,NOT ISBLANK(Orders[Amount])),Orders[Amount]{',' + way if way else ''}),Orders[Amount])" for i, way in enumerate(ways)}
        formulas |= {f"rank {i}": f"RANKX(FILTER(Orders,NOT ISBLANK(Orders[Amount])),Orders[Amount],140{',' + way if way else ''})" for i, way in enumerate(ways)}
        got = self.run_all(formulas)
        for i, way in enumerate(ways):
            with self.subTest(way):
                self.assertEqual(got[f"top {i}"], self.AMOUNTS[1] if way in up else self.AMOUNTS[-1])
                self.assertEqual(got[f"rank {i}"], len(self.AMOUNTS) if way in up else 1)

    def test_a_direction_that_is_worked_out_is_refused(self):
        got = self.run_all({"top": "COUNTROWS(TOPN(1,Orders,Orders[Amount],IF([Revenue]>5,1,0)))", "rank": "RANKX(Orders,Orders[Amount],140,IF([Revenue]>5,1,0))",
                            "names": 'CONCATENATEX(VALUES(Products[Category]),Products[Category],",",Products[Category],IF([Revenue]>5,1,0))'})
        for name, each in got.items():
            with self.subTest(name):
                self.assertIsInstance(each, str)

    def test_names_go_up_unless_the_formula_says_down(self):
        names = 'CONCATENATEX(VALUES(Products[Category]),Products[Category],",",Products[Category]%s)'
        got = self.run_all({"left out": names % "", "up": names % ",ASC", "down": names % ",DESC"})
        self.assertEqual(got, {"left out": "Bikes,Gear,Tools", "up": "Bikes,Gear,Tools", "down": "Tools,Gear,Bikes"})


class OtherFindings(unittest.TestCase):
    def test_a_calculate_that_changes_nothing_keeps_its_sorted_visual(self):
        """Two slicers on one table that count apart matter only to a formula that takes one of them off."""
        table = {"name": "sales", "source_lineage": {"object": "sales"}, "columns": [
            {"name": name, "source_column": name, "data_type": kind} for name, kind in (("x", "int64"), ("tag", "string"))]}
        base = {"name": "base", "formula": "SUM(sales[x])", "formula_language": "dax", "home_table": "sales", "aggregation": None}
        compiler = bicompile.FormulaCompiler()
        table_rules = rules.load(bicompile.RULES)
        model = compiler.prepare({"tables": [table], "measures": [base], "relationships": [], "vendor": "powerbi", "value_filter_behavior": "independent"})
        picks = [{"table": "sales", "column": column, "op": "in", "stage": "dimension", "value": [value]} for column, value in (("tag", "b"), ("x", 7))]
        for formula in ("CALCULATE([base])", "[base]"):
            with self.subTest(formula):
                got = compiler.compile_unit({"unit_id": "u", "measures": [dict(base, name="answer", formula=formula)], "warehouse_tables": ["sales"], "join_graph": [],
                                             "group_by": ["tag"], "group_by_tables": ["sales"], "filters": picks, "sort": "tag ASC"}, table_rules, "duckdb", model=model)
                with duckdb.connect() as con:
                    con.execute("CREATE TABLE sales AS SELECT * FROM (VALUES (1,'a'),(7,'b'),(3,'b')) t(x, tag)")
                    self.assertEqual(con.execute(got.sql).fetchall(), [("b", 7)])

    def test_a_row_is_not_ahead_of_itself(self):
        """A rank works its measure out twice, for the row and in the list. A database may add decimals up in another order each time, and
        then the last digit differs. Here the row's value loses it on the way through a division and back."""
        ways = {"down": "", "up": ",ASC", "dense": ",DESC,DENSE"}
        parts = (19, 25, 38, 111)
        formulas = {f"{name} {n}": f"RANKX(ALL(Products[Category]),[Revenue],DIVIDE([Revenue],{part})*{part}{more})" for name, more in ways.items() for n, part in enumerate(parts)}
        tiles = [(f"{name}|{beside}", [name, beside] if beside else name, CATEGORY, [], "tableEx") for name in formulas for beside in ("", SECOND)]
        got = translated(formulas, tiles)
        sums = {category: sum(o.amount or 0 for o in shop.ORDERS if shop.LISTED["Products"][o.product][2] == category) for category in ("Bikes", "Gear", "Tools")}
        again = [(value, value / part * part) for value in sums.values() for part in parts]
        self.assertTrue(any(one < other for one, other in again) and any(one > other for one, other in again))
        with shop.database(duckdb) as con:
            for title, each in got.items():
                name = title.split("|")[0]
                names, rows = ask(con, each[0][1])
                ranks = {next(value for value in row if value in sums): row[names.index(name.replace(" ", "_"))] for row in rows}
                with self.subTest(formulas[name], beside=title.split("|")[1]):
                    self.assertEqual([ranks[category] for category in sorted(sums, key=sums.get)], [1, 2, 3] if name.startswith("up") else [3, 2, 1])

    def test_functions_on_sqlite(self):
        """SQLite runs what it is given, or the function is refused by its name."""
        rows = {"orders": shop.ORDERS, "products": shop.PRODUCTS, "customers": shop.CUSTOMERS, "dates": shop.CALENDAR}
        tables = {name: table for table, name in shop.WAREHOUSE.items()}
        formulas = {f"f{n}": formula for n, formula in enumerate(ON_SQLITE)}
        tiles = [(name, name, None, []) for name in formulas]
        lite, duck = sqlite3.connect(":memory:"), shop.database(duckdb)
        try:
            for name, table in tables.items():
                columns = [shop.physical(column) for column, _ in shop.TABLES[table]]
                lite.execute(f"CREATE TABLE {name} (" + ", ".join(f'"{column}"' for column in columns) + ")")
                lite.executemany(f"INSERT INTO {name} VALUES ({', '.join('?' * len(columns))})",
                                 [[str(value) if hasattr(value, "isoformat") else value for value in row] for row in rows[name]])
            one, other = translated(formulas, tiles, "sqlite"), translated(formulas, tiles)
            ran = 0
            for name, formula in formulas.items():
                with self.subTest(formula):
                    if isinstance(one[name], str):
                        self.assertIn(formula, NOT_ON_SQLITE, one[name])
                        continue
                    got, wanted = lite.execute(one[name][0][1].replace("shop.sales.", "")).fetchone()[0], ask(duck, other[name][0][1])[1][0][0]
                    if hasattr(wanted, "isoformat"):
                        got, wanted = (str(value).removesuffix(" 00:00:00") for value in (got, wanted))
                    self.assertTrue(close(got, wanted), (got, wanted))
                    ran += 1
            self.assertEqual(ran, len(ON_SQLITE) - len(NOT_ON_SQLITE))
        finally:
            lite.close()
            duck.close()

    def test_measures_that_name_each_other_twice(self):
        """Each doubles the one before, so the whole of it is longer than any database takes. That is said, and quickly."""
        formulas = {"m0": "SUM(Orders[Amount])", **{f"m{i}": f"[m{i-1}]+[m{i-1}]" for i in range(1, 41)}}
        began = time.monotonic()
        got = translated(formulas, [("shallow", "m3", None, []), ("deep", "m40", CATEGORY, [BIKES])])
        self.assertLess(time.monotonic() - began, 20)
        with shop.database(duckdb) as con:
            self.assertEqual(ask(con, got["shallow"][0][1])[1][0][0], 8 * sum(o.amount or 0 for o in shop.ORDERS))
        self.assertIn("too large to run", got["deep"])
        self.assertIn("doesn't change that", got["deep"])

    def test_a_formula_with_many_steps_inside_one_another(self):
        """It is left out with a reason that says so, and the measure beside it still has its number."""
        formulas = {"forty": "ABS(" * 40 + "SUM(Orders[Amount])" + ")" * 40, "many": "ABS(" * 250 + "SUM(Orders[Amount])" + ")" * 250,
                    "s0": "SUM(Orders[Amount])", **{f"s{i}": f"[s{i-1}]+1" for i in range(1, 301)}, "ten": "ABS(" * 10 + "SUM(Orders[Amount])" + ")" * 10}
        got = translated(formulas, [(name, name, None, []) for name in ("forty", "many", "s300", "ten")] + [("beside", [SECOND, "many"], None, [])])
        with shop.database(duckdb) as con:
            self.assertEqual(ask(con, got["ten"][0][1])[1][0][0], sum(o.amount or 0 for o in shop.ORDERS))
        for name in ("forty", "many", "s300", "beside"):
            with self.subTest(name):
                self.assertIn("more steps inside one another", got[name])
                self.assertNotIn("Error", got[name])

    def test_tableau_compares_constants_exactly(self):
        for formula, wanted in (("CASE \"O'\" WHEN \"O\" THEN 7 ELSE 2 END", 2), ("CASE \"O'\" WHEN \"O'\" THEN 7 ELSE 2 END", 7), ("CASE 'x' WHEN \"x\" THEN 7 ELSE 2 END", 7),
                                ("CASE 9007199254740993 WHEN 9007199254740992 THEN 7 ELSE 2 END", 2), ("CASE 1.0 WHEN 1 THEN 7 ELSE 2 END", 7)):
            with self.subTest(formula), duckdb.connect() as con:
                got = bicompile.compile_unit({"unit_id": "u", "warehouse_tables": ["orders"], "group_by": [], "filters": [], "join_graph": [], "top_n": None,
                                              "measures": [{"name": "answer", "formula": f"MAX({formula})", "formula_language": "tableau-calc"}]},
                                             rules.load(bicompile.RULES), "duckdb", columns={"orders": {"a"}})
                con.execute("CREATE TABLE orders AS SELECT 1 AS a")
                self.assertEqual(con.execute(got.sql).fetchone()[0], wanted)


if __name__ == "__main__":
    unittest.main()
