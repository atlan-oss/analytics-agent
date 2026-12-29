"""`a / b` in Power BI is Infinity where b is zero or blank, and NaN where both are zero (seen live). DuckDB, Snowflake, Databricks, Postgres and
BigQuery hold both. So do Redshift ("NaN, Infinity, -Infinity": docs.aws.amazon.com/redshift/latest/dg/r_Numeric_types201.html) and Trino
("infinity()", "nan()": trino.io/docs/current/functions/math.html), both read 29 December 2026.

SQLite turns NaN into nothing, and SQL Server's FLOAT has neither. There the measure has no value where a division in it has a zero below, and a
note says so. A blank instead of the quotient alone would be a wrong number: DAX counts a blank as 0, so 1 - a / b would be 1."""
from contextlib import closing
import math
import sqlite3
import unittest

import plain_pytest  # noqa: F401  the engine's path, or a skip where its packages are missing
import duckdb
import sqlglot

import test_one_measure_asked_in_several_ways as ways
from metrics_agent.lib import rules
from metrics_agent.plugs.readers import bicompile

RULES = rules.load(bicompile.RULES)
ROWS = {"a": (10, 4), "b": (6, 0), "c": (3, 1), "d": (-6, 0), "m": (5, None), "n": (None, 0), "z": (0, 0)}
NOTHING = object()      # a division by zero
BASE = {"V": "SUM(Sales[v])", "W": "SUM(Sales[w])", "Rate": "SUM(Sales[v])/SUM(Sales[w])"}


def over(v, w):
    return None if v is None else v / w if w else NOTHING


def then(value, use, blank=None):
    """What a formula makes of a quotient: nothing stays nothing, whatever comes after it."""
    return NOTHING if value is NOTHING else use(blank if value is None else value)


FORMULAS = {
    "[V]/[W]": over,
    "[Rate]": over,
    "1-[V]/[W]": lambda v, w: then(over(v, w), lambda r: 1 - r, 0),
    "[Rate]+5": lambda v, w: then(over(v, w), lambda r: r + 5, 0),
    "ROUND([Rate]*100,1)": lambda v, w: then(over(v, w), lambda r: None if r is None else round(r * 100, 1)),
    'IF([Rate]>2.7,"high","low")': lambda v, w: then(over(v, w), lambda r: "high" if r > 2.7 else "low", 0),
    "COALESCE([V]/[W],7)": lambda v, w: then(over(v, w), lambda r: 7 if r is None else r),
    "DIVIDE(12,[Rate],99)": lambda v, w: then(over(v, w), lambda r: 12 / r if r else 99),
    "VAR r=[V]/[W] RETURN 1-r": lambda v, w: then(over(v, w), lambda r: 1 - r, 0),
    "VAR r=[Rate] VAR s=r*2 RETURN s": lambda v, w: then(over(v, w), lambda r: None if r is None else r * 2),
    "CALCULATE([Rate])": over,
    "[V]/DIVIDE([W],2)": lambda v, w: then(over(v, w), lambda r: None if r is None else r * 2),
    "[V]/ROUND([W],-1)": lambda v, w: over(v, w and (w + 5) // 10 * 10),
    "[V]/[W]/2": lambda v, w: then(over(v, w), lambda r: None if r is None else r / 2),
    # What isn't reached doesn't count.
    "IF([W]=0,0,[V]/[W])": lambda v, w: over(v, w) if w else 0,
    "IF([W]<>0,1-[Rate],-1)": lambda v, w: 1 - over(v, w) if w else -1,
    "IF([W]<>0,[Rate])": lambda v, w: over(v, w) if w else None,
    "SWITCH(TRUE(),[W]=0,0,[Rate]>2.7,[Rate],-1)": lambda v, w: 0 if not w else v / w if v / w > 2.7 else -1,
    "SWITCH([W],0,8,4,[Rate],[V]/[W]*10)": lambda v, w: 8 if w == 0 else then(over(v, w), lambda r: r if w == 4 else r * 10),
    "VAR r=[Rate] RETURN IF([W]=0,0,r)": lambda v, w: over(v, w) if w else 0,
    "IFERROR([V]/[W],0)": lambda v, w: 0 if over(v, w) is NOTHING else over(v, w),
    "IFERROR(1-[Rate],-7)": lambda v, w: then(over(v, w), lambda r: 1 - r, 0) if over(v, w) is not NOTHING else -7,
    "COALESCE([V],[V]/[W],3)": lambda v, w: 3 if v is None else v,
}
ELSEWHERE = {       # a missing value would change the other numbers here
    "SUMX(Sales,Sales[v]/Sales[w])", "AVERAGEX(Sales,Sales[v]/Sales[w])", "MAXX(VALUES(Sales[g]),[Rate])", "RANKX(ALL(Sales[g]),[Rate])",
    "COUNTROWS(FILTER(VALUES(Sales[g]),[Rate]>1))"}


def made(formula, dialect, filters=(), beside=(), by=("g",)):
    table = {"name": "sales", "logical_name": "Sales", "source_lineage": {"object": "sales"},
             "columns": [{"name": c, "source_column": c, "data_type": t} for c, t in (("g", "string"), ("v", "int64"), ("w", "int64"))]}
    measures = [{"name": name, "formula": text, "formula_language": "dax", "home_table": "Sales", "aggregation": None} for name, text in {**BASE, "answer": formula}.items()]
    compiler = bicompile.FormulaCompiler()
    model = compiler.prepare({"tables": [table], "relationships": [], "vendor": "powerbi", "measures": measures})
    unit = {"unit_id": "u", "warehouse_tables": ["sales"], "join_graph": [], "group_by": list(by), "group_by_tables": ["sales"] * len(by), "blank_rows": "hidden",
            "measures": [m for m in measures if m["name"] in ("answer", *beside)], "filters": list(filters)}
    return compiler.compile_unit(unit, RULES, dialect, model=model)


def run(sql, dialect):
    con = sqlite3.connect(":memory:") if dialect == "sqlite" else duckdb.connect()
    with closing(con):
        con.execute("CREATE TABLE sales (g VARCHAR, v INTEGER, w INTEGER)")
        con.executemany("INSERT INTO sales VALUES (?, ?, ?)", [(g, *each) for g, each in ROWS.items()])
        if dialect not in ("sqlite", "duckdb"):
            con.execute("CREATE MACRO infinity() AS CAST('Infinity' AS DOUBLE)")
            con.execute("CREATE MACRO nan() AS CAST('NaN' AS DOUBLE)")
            sql = sqlglot.transpile(sql, read=dialect, write="duckdb")[0].replace(" AS REAL)", " AS DOUBLE)")     # SQL Server's FLOAT has 64 bits
        return {row[0]: row[1] for row in con.execute(sql).fetchall()}


class WithoutInfinity(unittest.TestCase):
    def test_nothing_where_it_divides_by_zero_and_the_number_elsewhere(self):
        for dialect in ("sqlite", "tsql"):
            for formula, by_hand in FORMULAS.items():
                with self.subTest(formula, dialect=dialect):
                    got = made(formula, dialect)
                    self.assertTrue(got.sql, got.reason)
                    rows = run(got.sql, dialect)
                    for g, each in ROWS.items():
                        wanted = by_hand(*each)
                        if wanted is NOTHING:
                            self.assertIn(g, rows)              # Power BI lists the row
                            self.assertIsNone(rows[g], (g, rows))
                        else:
                            self.assertTrue(ways.close(rows.get(g), wanted), (g, rows.get(g), wanted))
                    reached = any(by_hand(*each) is NOTHING for each in ROWS.values())
                    self.assertTrue(got.gotchas if reached else True)

    def test_the_note(self):
        for dialect, name in (("sqlite", "SQLite"), ("tsql", "SQL Server")):
            note, = made("1-[Rate]", dialect).gotchas
            self.assertIn("Infinity", note)
            self.assertIn("answer", note)
            self.assertIn(name, note)
            self.assertEqual(made("[V]/2", dialect).gotchas, [])
            self.assertEqual(made("DIVIDE([V],[W])", dialect).gotchas, [])

    def test_refused_where_a_missing_value_changes_other_numbers(self):
        for dialect in ("sqlite", "tsql"):
            for formula in ELSEWHERE:
                with self.subTest(formula, dialect=dialect):
                    got = made(formula, dialect)
                    self.assertNotEqual(got.coverage, "translated", got.sql)
                    self.assertTrue(got.reason)
            over_two = {"stage": "measure", "measure": "Rate", "column": "Rate", "op": "gt", "value": 2}
            for formula, beside in (("[Rate]", ()), ("[V]", ()), ("[V]", ("Rate",))):
                with self.subTest("only the rows with a high rate", formula=formula, beside=beside, dialect=dialect):
                    got = made(formula, dialect, [over_two], beside)
                    self.assertNotEqual(got.coverage, "translated", got.sql)
            got = made("[Rate]", dialect, [{"stage": "measure", "measure": "V", "column": "V", "op": "gt", "value": 5}], ("V",))
            self.assertTrue(got.sql, got.reason)
            self.assertEqual({g for g in run(got.sql, dialect)}, {"a", "b"})

    def test_on_a_card(self):
        for dialect in ("sqlite", "tsql"):
            got = made("1-[Rate]", dialect, by=())
            with closing(sqlite3.connect(":memory:") if dialect == "sqlite" else duckdb.connect()) as con:
                con.execute("CREATE TABLE sales (g VARCHAR, v INTEGER, w INTEGER)")
                con.execute("INSERT INTO sales VALUES ('a', 3, 4), ('b', 5, 0)")
                self.assertEqual(con.execute(got.sql).fetchone()[0], -1)
                con.execute("DELETE FROM sales WHERE g = 'a'")
                self.assertIsNone(con.execute(got.sql).fetchone()[0])


class WithInfinity(unittest.TestCase):
    def test_duckdb_gives_the_number_that_is_worked_out_here(self):
        for formula, by_hand in FORMULAS.items():
            rows = run(made(formula, "duckdb").sql, "duckdb")
            for g, each in ROWS.items():
                wanted = by_hand(*each)
                if wanted is not NOTHING:
                    with self.subTest(formula, g=g):
                        self.assertTrue(ways.close(rows.get(g), wanted), (rows.get(g), wanted))

    def test_redshift_and_trino_give_what_duckdb_gives(self):
        same = lambda one, other: ways.close(one, other) or isinstance(one, float) and isinstance(other, float) and math.isnan(one) and math.isnan(other)  # noqa: E731
        for formula in [*FORMULAS, "SUMX(Sales,Sales[v]/Sales[w])"]:
            wanted = run(made(formula, "duckdb").sql, "duckdb")
            for dialect in ("redshift", "trino"):
                got = made(formula, dialect)
                with self.subTest(formula, dialect=dialect):
                    if dialect == "trino" and not got.sql:
                        self.assertIn("blank keys", got.reason)     # it has no comparison for blank members yet
                        continue
                    self.assertTrue(got.sql, got.reason)
                    self.assertEqual(got.gotchas, [])
                    rows = run(got.sql, dialect)
                    self.assertEqual(rows.keys(), wanted.keys())
                    self.assertTrue(all(same(rows[g], wanted[g]) for g in rows), (rows, wanted))


if __name__ == "__main__":
    unittest.main()
