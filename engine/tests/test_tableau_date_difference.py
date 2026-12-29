"""One Tableau date minus another is the days between them, with the part of a day as decimals when a date has a time."""
import datetime as dt
import sqlite3
import unittest

import plain_pytest  # noqa: F401  the engine's path, or a skip where its packages are missing
import duckdb

from engine_steps import READER_DATA
from metrics_agent.lib import rules
from metrics_agent.plugs.readers import bicompile
from test_names_each_database_has import HAS, TYPES, names

TABLE = rules.load(READER_DATA / "bi_compiler_rules.yml")
# id, opened and closed with a time, started and due without one
ROWS = [
    (1, "2024-01-01 06:00:00", "2024-01-05 18:00:00", "2024-01-01", "2024-01-05"),
    (2, "2024-03-10 23:59:30", "2024-03-11 00:00:30", "2024-03-10", "2024-03-11"),
    (3, "2024-02-29 12:00:00", "2024-02-28 06:00:00", "2024-02-29", "2024-02-28"),
    (4, None, "2024-02-28 06:00:00", None, "2024-02-28"),
    (5, "2024-02-28 06:00:00", None, "2024-02-28", None),
    # Exactly a day, at a time that no binary fraction holds.
    (6, "2024-05-01 10:20:31", "2024-05-02 10:20:31", "2024-05-01", "2024-05-02"),
    # Four hours, which are less than four when they are off by a hair.
    (7, "2024-01-01 06:00:00", "2024-01-01 10:00:00", "2024-01-01", "2024-01-01"),
]
KINDS = {("tickets", "id"): "integer", ("tickets", "opened"): "datetime", ("tickets", "closed"): "datetime",
         ("tickets", "started"): "date", ("tickets", "due"): "date"}


def compiled(formula, dialect, by_ticket=False):
    unit = {"unit_id": "u", "warehouse_tables": ["tickets"], "group_by": ["id"] if by_ticket else [], "filters": [], "join_graph": [],
            "top_n": None, "measures": [{"name": "answer", "formula": formula, "formula_language": "tableau-calc"}]}
    return bicompile.compile_unit(unit, TABLE, dialect, measures={"end": "IF ISNULL([closed]) THEN #2024-03-01# ELSE [closed] END"}, columns={"tickets": {c for _, c in KINDS}}, types=KINDS, table_of={"tickets": "tickets"})


def days(one, other):
    return None if one is None or other is None else (dt.datetime.fromisoformat(one) - dt.datetime.fromisoformat(other)).total_seconds() / 86400


class DateDifference(unittest.TestCase):
    def setUp(self):
        self.lite, self.duck = sqlite3.connect(":memory:"), duckdb.connect()
        self.addCleanup(self.lite.close)
        self.addCleanup(self.duck.close)
        self.lite.execute("CREATE TABLE tickets (id INTEGER, opened TEXT, closed TEXT, started TEXT, due TEXT)")
        self.duck.execute("CREATE TABLE tickets (id INTEGER, opened TIMESTAMP, closed TIMESTAMP, started DATE, due DATE)")
        for db in (self.lite, self.duck):
            db.executemany("INSERT INTO tickets VALUES (?, ?, ?, ?, ?)", ROWS)

    def answers(self, formula):
        for dialect, db in (("sqlite", self.lite), ("duckdb", self.duck)):
            got = compiled(formula, dialect, by_ticket=True)
            self.assertTrue(got.sql, got.reason)
            yield dialect, dict(db.execute(got.sql).fetchall())

    def test_each_ticket(self):
        """A time that isn't midnight, a second around midnight, a negative difference, and a blank on either side."""
        for formula, value in (("MAX([closed] - [opened])", lambda r: days(r[2], r[1])),
                               ("MAX([due] - [started])", lambda r: days(r[4], r[3])),
                               ("MAX([closed] - [started])", lambda r: days(r[2], r[3])),
                               ("MAX([due] - [opened])", lambda r: days(r[4], r[1])),
                               ("MAX([closed]) - MIN([opened])", lambda r: days(r[2], r[1])),
                               ("MAX(#2024-03-01# - [opened])", lambda r: days("2024-03-01", r[1])),
                               ("MAX(DATE([closed]) - [opened])", lambda r: days(r[2] and r[2][:10], r[1])),
                               ("MAX(IF [closed] - [opened] > 4.4 THEN 1 ELSE 0 END)", lambda r: int((days(r[2], r[1]) or 0) > 4.4)),
                               ("MAX(IF [closed] - [opened] >= 1 THEN 1 ELSE 0 END)", lambda r: int((days(r[2], r[1]) or 0) >= 1)),
                               ("MAX(INT([closed] - [opened]))", lambda r: days(r[2], r[1]) and int(days(r[2], r[1]))),
                               ("MAX(IF ISNULL([closed]) THEN #2024-03-01# ELSE [closed] END - [opened])", lambda r: days(r[2] or "2024-03-01", r[1])),
                               ("MAX(IIF(ISNULL([closed]), #2024-03-01#, [closed]) - [opened])", lambda r: days(r[2] or "2024-03-01", r[1])),
                               ("MAX(IFNULL([due], #2024-03-01 12:00:00#) - [started])", lambda r: days(r[4] or "2024-03-01 12:00:00", r[3])),
                               ("MAX(CASE [id] WHEN 1 THEN [closed] ELSE [opened] END - [opened])",
                                lambda r: days(r[2] if r[0] == 1 else r[1], r[1])),
                               ("MAX([End] - [opened])", lambda r: days(r[2] or "2024-03-01", r[1])),
                               ("MAX(IF ([closed] - [opened]) * 24 >= 4 THEN 1 ELSE 0 END)", lambda r: int((days(r[2], r[1]) or 0) * 24 >= 4)),
                               ("MAX(IF 4.4 < [closed] - [opened] THEN 1 ELSE 0 END)", lambda r: int((days(r[2], r[1]) or 0) > 4.4)),
                               ("MAX(([closed] - [opened]) * 24)", lambda r: days(r[2], r[1]) and days(r[2], r[1]) * 24)):
            for dialect, got in self.answers(formula):
                with self.subTest(formula, database=dialect):
                    self.assertEqual(set(got), {r[0] for r in ROWS})
                    for row in ROWS:
                        if value(row) is None:
                            self.assertIsNone(got[row[0]])
                        else:
                            self.assertAlmostEqual(float(got[row[0]]), value(row), places=6)

    def test_average_days_to_close(self):
        expected = [d for d in (days(r[2], r[1]) for r in ROWS) if d is not None]
        for dialect, db in (("sqlite", self.lite), ("duckdb", self.duck)):
            got = db.execute(compiled("AVG([closed] - [opened])", dialect).sql).fetchone()[0]
            self.assertAlmostEqual(float(got), sum(expected) / len(expected), places=6)

    def test_age_until_now(self):
        for formula in ("MAX(NOW() - [opened])", "MAX(TODAY() - [opened])"):
            for dialect, got in self.answers(formula):
                with self.subTest(formula, database=dialect):
                    self.assertAlmostEqual(float(got[1]), (dt.datetime.now() - dt.datetime(2024, 1, 1, 6)).total_seconds() / 86400, delta=1.1)
                    self.assertIsNone(got[4])

    def test_two_dates_without_a_time_keep_their_sql(self):
        for dialect in ("snowflake", "duckdb", "postgres", "redshift"):
            self.assertIn("MAX(t.due - t.started)", compiled("MAX([due] - [started])", dialect).sql)
        # One date minus another is an interval there.
        self.assertIn("TIMESTAMPDIFF(SECOND", compiled("MAX([due] - [started])", "databricks").sql)

    def test_each_database_has_a_form(self):
        for dialect in HAS:
            for formula in ("AVG([closed] - [opened])", "AVG(NOW() - [opened])", "AVG([due] - [opened])"):
                with self.subTest(formula, database=dialect):
                    sql = compiled(formula, dialect).sql
                    self.assertRegex(sql, "86400")
                    calls, types = names(sql)
                    self.assertLessEqual(calls, HAS[dialect], sql)
                    self.assertLessEqual(types, TYPES[dialect], sql)


if __name__ == "__main__":
    unittest.main()
