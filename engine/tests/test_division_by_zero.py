"""`a / b` in Power BI is Infinity where b is zero or blank, and NaN where both are zero (seen live). DuckDB, Snowflake, Databricks, Postgres and
BigQuery hold both. So do Redshift ("NaN, Infinity, -Infinity": docs.aws.amazon.com/redshift/latest/dg/r_Numeric_types201.html) and Trino
("infinity()", "nan()": trino.io/docs/current/functions/math.html), both read 29 December 2026.

SQL Server's FLOAT has neither. There the measure has no value where a division in it has a zero below, and a note says so. SQLite holds
Infinity and turns NaN into nothing, so the same goes for 0 / 0 there. A blank instead of the quotient alone would be a wrong number: DAX counts
a blank as 0, so 1 - a / b would be 1."""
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
INF, NAN = math.inf, math.nan
BASE = {"V": "SUM(Sales[v])", "W": "SUM(Sales[w])", "Rate": "SUM(Sales[v])/SUM(Sales[w])"}


def over(v, w):
    if v is None or w:
        return None if v is None else v / w
    return math.copysign(INF, v) if v else NAN


def then(value, use, blank=0):
    """What a formula makes of a quotient that can be blank."""
    return use(blank if value is None else value)


def times(value, by):
    return None if value is None else value * by


FORMULAS = {
    "[V]/[W]": over,
    "[Rate]": over,
    "1-[V]/[W]": lambda v, w: then(over(v, w), lambda r: 1 - r),
    "[Rate]+5": lambda v, w: then(over(v, w), lambda r: r + 5),
    "ROUND([Rate]*100,1)": lambda v, w: times(over(v, w), 100),
    "ROUND([Rate]*20,-1)": lambda v, w: times(over(v, w), 20),
    'IF([Rate]>2.7,"high","low")': lambda v, w: NAN if v == w == 0 else then(over(v, w), lambda r: "high" if r > 2.7 else "low"),
    "COALESCE([V]/[W],7)": lambda v, w: 7 if v is None else over(v, w),
    "VAR r=[V]/[W] RETURN 1-r": lambda v, w: then(over(v, w), lambda r: 1 - r),
    "VAR r=[Rate] VAR s=r*2 RETURN s": lambda v, w: times(over(v, w), 2),
    "CALCULATE([Rate])": over,
    "[V]/DIVIDE([W],2)": lambda v, w: times(over(v, w), 2),
    "[V]/ROUND([W],-1)": lambda v, w: over(v, w and (w + 5) // 10 * 10),
    # A blank is no division by zero, whatever stands around it.
    "1-INT([V]/[W])": lambda v, w: then(over(v, w), lambda r: 1 - (r if not math.isfinite(r) else math.floor(r))),
    "1-ABS([V]/[W])": lambda v, w: then(over(v, w), lambda r: 1 - abs(r)),
    "1-ROUND([V]/[W],0)": lambda v, w: then(over(v, w), lambda r: 1 - (r if not math.isfinite(r) else math.floor(r + 0.5))),
    "[V]/[W]/2": lambda v, w: times(over(v, w), 0.5),
    # What isn't reached doesn't count.
    "IF([W]=0,0,[V]/[W])": lambda v, w: over(v, w) if w else 0,
    "IF([W]<>0,1-[Rate],-1)": lambda v, w: 1 - over(v, w) if w else -1,
    "IF([W]<>0,[Rate])": lambda v, w: over(v, w) if w else None,
    "SWITCH(TRUE(),[W]=0,0,[Rate]>2.7,[Rate],-1)": lambda v, w: 0 if not w else v / w if v / w > 2.7 else -1,
    "SWITCH([W],0,8,4,[Rate],[V]/[W]*10)": lambda v, w: 8 if w == 0 else over(v, w) if w == 4 else times(over(v, w), 10),
    "VAR r=[Rate] RETURN IF([W]=0,0,r)": lambda v, w: over(v, w) if w else 0,
    "IFERROR([V]/[W],0)": lambda v, w: over(v, w) if w or v is None else 0,
    "IFERROR(1-[Rate],-7)": lambda v, w: then(over(v, w), lambda r: 1 - r) if w or v is None else -7,
    "COALESCE([V],[V]/[W],3)": lambda v, w: 3 if v is None else v,
    # Infinity minus Infinity is NaN, and so is Infinity times nothing.
    "1-([Rate]-[Rate])": lambda v, w: 1 if v is None else 1 - (over(v, w) - over(v, w)),
    "2-[Rate]/[Rate]": lambda v, w: 2 if v is None else 2 - over(v, w) / over(v, w) if v and w else NAN,
    # One row is one group here, so each row's quotient is the group's.
    "SUMX(Sales,Sales[v]/Sales[w])": over,
    "1-SUMX(Sales,Sales[v]/Sales[w])": lambda v, w: then(over(v, w), lambda r: 1 - r),
    "AVERAGEX(Sales,Sales[v]/Sales[w])": over,
    "MAXX(VALUES(Sales[g]),[Rate])": over,
}
MAY_BE_NOTHING = {      # finite, although Infinity is on the way
    "1-[V]/[W]*[W]": lambda v, w: then(None if v is None or w is None else over(v, w) * w, lambda r: 1 - r),
    "COALESCE(DIVIDE([V]/[W],[W]),-3)": lambda v, w: -3 if v is None or not w else over(v, w) / w,
    "DIVIDE(12,[Rate],99)": lambda v, w: 0 if v and not w else NAN if v == 0 and not w else then(over(v, w), lambda r: 12 / r if r else 99),
    "5+[Rate]*([W]*0)": lambda v, w: 5 if v is None or w is None else 5 + over(v, w) * w * 0}


def made(formula, dialect, filters=(), beside=(), by=("g",)):
    table = {"name": "sales", "logical_name": "Sales", "source_lineage": {"object": "sales"},
             "columns": [{"name": c, "source_column": c, "data_type": t} for c, t in (("g", "string"), ("v", "int64"), ("w", "int64"))]}
    measures = [{"name": name, "formula": text, "formula_language": "dax", "home_table": "Sales", "aggregation": None} for name, text in {**BASE, "answer": formula}.items()]
    compiler = bicompile.FormulaCompiler()
    model = compiler.prepare({"tables": [table], "relationships": [], "vendor": "powerbi", "measures": measures})
    unit = {"unit_id": "u", "warehouse_tables": ["sales"], "join_graph": [], "group_by": list(by), "group_by_tables": ["sales"] * len(by), "blank_rows": "hidden",
            "measures": [m for m in measures if m["name"] in ("answer", *beside)], "filters": list(filters)}
    return compiler.compile_unit(unit, RULES, dialect, model=model)


def asked(sql, dialect):
    con = sqlite3.connect(":memory:") if dialect == "sqlite" else duckdb.connect()
    with closing(con):
        con.execute("CREATE TABLE sales (g VARCHAR, v INTEGER, w INTEGER)")
        con.executemany("INSERT INTO sales VALUES (?, ?, ?)", [(g, *each) for g, each in ROWS.items()])
        if dialect not in ("sqlite", "duckdb"):
            con.execute("CREATE MACRO infinity() AS CAST('Infinity' AS DOUBLE)")
            con.execute("CREATE MACRO nan() AS CAST('NaN' AS DOUBLE)")
            sql = sqlglot.transpile(sql, read=dialect, write="duckdb")[0].replace(" AS REAL)", " AS DOUBLE)")     # SQL Server's FLOAT has 64 bits
        return con.execute(sql).fetchall()


def run(sql, dialect):
    return {row[0]: row[1] for row in asked(sql, dialect)}


def card(sql, dialect):
    (value,), = asked(sql, dialect)
    return value


class WithoutInfinityOrNaN(unittest.TestCase):
    def test_every_formula(self):
        """SQL Server: nothing for Infinity and NaN. SQLite: nothing for NaN. The number everywhere else."""
        for dialect in ("sqlite", "tsql"):
            for formula, by_hand in {**FORMULAS, **MAY_BE_NOTHING}.items():
                with self.subTest(formula, dialect=dialect):
                    got = made(formula, dialect)
                    self.assertTrue(got.sql, got.reason)
                    rows = run(got.sql, dialect)
                    for g, (v, w) in ROWS.items():
                        wanted = by_hand(v, w)
                        gone = isinstance(wanted, float) and (math.isnan(wanted) or dialect == "tsql" and math.isinf(wanted)) or dialect == "tsql" and v and not w and wanted in ("high", "low")
                        if gone:
                            self.assertIn(g, rows)              # Power BI lists the row
                            self.assertIsNone(rows[g], (g, rows))
                        elif formula not in MAY_BE_NOTHING or rows.get(g) is not None or v is None or w:       # nothing only where something was divided by zero
                            self.assertTrue(ways.close(rows.get(g), wanted), (g, rows.get(g), wanted))

    def test_the_note(self):
        for dialect, name in (("sqlite", "SQLite"), ("tsql", "SQL Server")):
            note, = made("1-[Rate]", dialect).gotchas
            self.assertIn("NaN", note)
            self.assertEqual("Infinity" in note, dialect == "tsql")
            self.assertIn("answer", note)
            self.assertIn(name, note)
            self.assertEqual(made("[V]/2", dialect).gotchas, [])
            self.assertEqual(made("DIVIDE([V],[W])", dialect).gotchas, [])

    def test_a_sum_over_rows_of_which_one_divides_by_zero(self):
        """The rows b, m and d are Infinity, Infinity and minus Infinity, and z is NaN: without them the sum would be 5.5."""
        for dialect in ("sqlite", "tsql"):
            for keep, wanted in ((["a", "c"], 5.5), (["a", "b", "c", "m"], INF), (["a", "d"], -INF), (["a", "b", "d"], NAN), (["a", "z"], NAN), (["n"], None)):
                for formula in ("SUMX(Sales,Sales[v]/Sales[w])", "SUMX(VALUES(Sales[g]),[Rate])", "2*SUMX(FILTER(Sales,Sales[v]>-99||ISBLANK(Sales[v])),Sales[v]/Sales[w])/2"):
                    with self.subTest(formula, dialect=dialect, keep=keep):
                        got = made(formula, dialect, [{"column": "g", "table": "sales", "op": "in", "value": keep, "stage": "dimension"}], by=())
                        self.assertTrue(got.sql, got.reason)
                        value = card(got.sql, dialect)
                        if wanted is None or math.isnan(wanted) or dialect == "tsql" and math.isinf(wanted):
                            self.assertIsNone(value)
                        else:
                            self.assertEqual(value, wanted)

    def test_a_rank(self):
        """Infinity comes first. Where one of them is NaN nobody knows the others' places."""
        for dialect in ("sqlite", "tsql"):
            for keep, wanted in ((["a", "c", "n"], {"a": 2, "c": 1, "n": 3}), (["a", "b", "c", "d"], {"b": 1, "c": 2, "a": 3, "d": 4}), (["a", "c", "z"], None)):
                with self.subTest(dialect=dialect, keep=keep):
                    got = made("RANKX(ALLSELECTED(Sales[g]),[Rate])", dialect, [{"column": "g", "table": "sales", "op": "in", "value": keep, "stage": "dimension"}])
                    self.assertTrue(got.sql, got.reason)
                    rows = run(got.sql, dialect)
                    self.assertEqual(rows, dict.fromkeys(keep) if wanted is None or dialect == "tsql" and "b" in keep else wanted)

    def test_refused_where_a_missing_value_changes_other_numbers(self):
        for dialect in ("sqlite", "tsql"):
            for formula in ("COUNTROWS(FILTER(VALUES(Sales[g]),[Rate]>1))", "SUMX(TOPN(2,VALUES(Sales[g]),[Rate]),[V])", "VAR r=[Rate] RETURN CALCULATE([V],Sales[v]>r)"):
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


class WithInfinity(unittest.TestCase):
    def test_every_formula(self):
        for dialect in ("duckdb", "redshift", "trino"):
            for formula, by_hand in {**FORMULAS, **MAY_BE_NOTHING}.items():
                got = made(formula, dialect)
                with self.subTest(formula, dialect=dialect):
                    if dialect == "trino" and got.coverage != "translated":
                        self.assertIn("blank", got.reason.lower())     # it has no comparison for blank members yet
                        continue
                    self.assertTrue(got.sql, got.reason)
                    self.assertFalse(any("NaN" in note for note in got.gotchas))
                    rows = run(got.sql, dialect)
                    for g, each in ROWS.items():
                        wanted = by_hand(*each)
                        if isinstance(wanted, float) and math.isnan(wanted):
                            self.assertTrue(isinstance(rows[g], str) or math.isnan(rows[g]), (g, rows[g]))      # what it compares as isn't known
                        else:
                            self.assertTrue(ways.close(rows.get(g), wanted), (g, rows.get(g), wanted))


if __name__ == "__main__":
    unittest.main()
