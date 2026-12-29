"""The everyday Tableau date formulas, for a date and for a date with a time: run in DuckDB and SQLite against plain Python, and
written for the other databases with the functions and argument types that their documentation names."""
import calendar
import datetime as dt
import re
import sqlite3
import unittest

import plain_pytest  # noqa: F401  the engine's path, or a skip where its packages are missing
import duckdb

from engine_steps import READER_DATA
from metrics_agent.lib import rules
from metrics_agent.plugs.readers import bicompile
from test_names_each_database_has import HAS, TYPES, names

TABLE = rules.load(READER_DATA / "bi_compiler_rules.yml")
DATABASES = ("snowflake", "databricks", "bigquery", "postgres", "redshift", "tsql", "duckdb", "sqlite")
# id, day, due, opened, closed, txt: month ends, leap days, the turn of a year, an ISO week 53, and blanks
ROWS = [
    (1, "2024-01-31", "2024-02-29", "2024-01-31 06:15:20", "2024-02-29 18:45:50", "2024-01-31"),
    (2, "2024-02-29", "2025-02-28", "2024-02-29 23:59:59", "2025-03-01 00:00:01", "2024-02-29"),
    (3, "2023-12-31", "2024-01-01", "2023-12-31 23:30:00", "2024-01-01 00:10:00", "2023-12-31"),
    (4, "2021-01-03", "2020-12-28", "2021-01-03 12:00:00", "2020-12-28 09:00:00", "not a date"),
    (5, "2024-05-15", "2024-05-15", "2024-05-15 08:05:09", "2024-05-15 09:04:08", "2024-05-15"),
    (6, None, "2024-05-15", None, "2024-05-15 09:04:08", None),
]
KINDS = {("t1", "id"): "integer", ("t1", "day"): "date", ("t1", "due"): "date", ("t1", "opened"): "datetime",
         ("t1", "closed"): "datetime", ("t1", "txt"): "string"}
PARTS = ("year", "quarter", "month", "week", "day", "hour", "minute")


def add(part, n, d):
    if part in ("year", "quarter", "month"):
        month = d.year * 12 + d.month - 1 + n * {"year": 12, "quarter": 3, "month": 1}[part]
        year, month = divmod(month, 12)
        return d.replace(year=year, month=month + 1, day=min(d.day, calendar.monthrange(year, month + 1)[1]))
    return d + dt.timedelta(**{part + "s": n})


def cut(part, d, start=0):
    """The start of the part that `d` is in; a week starts `start` days after Monday."""
    day = d.replace(hour=0, minute=0, second=0)
    if part == "week":
        return day - dt.timedelta(days=(d.weekday() - start) % 7)
    if part == "quarter":
        return day.replace(month=(d.month - 1) // 3 * 3 + 1, day=1)
    return {"year": day.replace(month=1, day=1), "month": day.replace(day=1), "day": day,
            "hour": d.replace(minute=0, second=0), "minute": d.replace(second=0)}[part]


def between(part, a, b, start=0):
    """How many starts of the part lie between two moments."""
    if part in ("year", "quarter", "month"):
        a, b = cut(part, a), cut(part, b)
        return ((b.year - a.year) * 12 + b.month - a.month) // {"year": 12, "quarter": 3, "month": 1}[part]
    return round((cut(part, b, start) - cut(part, a, start)).total_seconds() / {"week": 604800, "day": 86400, "hour": 3600, "minute": 60}[part])


def week(d, start=6):
    """Tableau's week of the year: week 1 holds 1 January."""
    first = d.replace(month=1, day=1)
    return (d.timetuple().tm_yday - 1 + (first.weekday() - start) % 7) // 7 + 1


def value(part, d):
    return {"quarter": (d.month - 1) // 3 + 1, "week": week(d)}[part] if part in ("quarter", "week") else getattr(d, part)


def name(part, d):
    return {"month": d.strftime("%B"), "day": d.strftime("%d")}.get(part) or str(value(part, d))


NOW = dt.datetime.now().replace(microsecond=0)
# name -> (formula, what Python says for the row's X and Y); X is [day] or [opened], Y is [due] or [closed].
CASES = {
    **{f"DATEADD('{p}', {n}, X)": (f"DATEADD('{p}', {n}, X)", lambda x, y, p=p, n=n: add(p, n, x)) for p in PARTS for n in (1, -13)},
    **{f"DATEDIFF('{p}', X, Y)": (f"DATEDIFF('{p}', X, Y)", lambda x, y, p=p: between(p, x, y)) for p in PARTS if p != "week"},
    "DATEDIFF('week', X, Y), from Monday": ("DATEDIFF('week', X, Y, 'monday')", lambda x, y: between("week", x, y)),
    **{f"DATETRUNC('{p}', X)": (f"DATETRUNC('{p}', X)", lambda x, y, p=p: cut(p, x)) for p in PARTS if p != "week"},
    "DATETRUNC('week', X), from Sunday": ("DATETRUNC('week', X, 'sunday')", lambda x, y: cut("week", x, 6)),
    **{f"DATEPART('{p}', X)": (f"DATEPART('{p}', X)", lambda x, y, p=p: value(p, x)) for p in PARTS if p != "week"},
    "DATEPART('week', X), from Sunday": ("DATEPART('week', X, 'sunday')", lambda x, y: week(x)),
    "DATEPART('weekday', X), from Sunday": ("DATEPART('weekday', X, 'sunday')", lambda x, y: (x.weekday() + 1) % 7 + 1),
    **{f"DATENAME('{p}', X)": (f"DATENAME('{p}', X)", lambda x, y, p=p: name(p, x)) for p in PARTS if p != "week"},
    "DATENAME('week', X), from Sunday": ("DATENAME('week', X, 'sunday')", lambda x, y: str(week(x))),
    "X + 7": ("X + 7", lambda x, y: add("day", 7, x)),
    "7 + X": ("7 + X", lambda x, y: add("day", 7, x)),
    "X - 30": ("X - 30", lambda x, y: add("day", -30, x)),
    "X + [Number]": ("X + [id]", None),
    "Y - X": ("Y - X", lambda x, y: (y - x).total_seconds() / 86400),
    "MAKEDATE(2024, 2, 29)": ("MAKEDATE(2024, 2, 29)", lambda x, y: dt.datetime(2024, 2, 29)),
    "MAKEDATE(YEAR(X), MONTH(X), 1)": ("MAKEDATE(YEAR(X), MONTH(X), 1)", lambda x, y: cut("month", x)),
    "MAKEDATETIME(X, MAKETIME(13, 5, 9))": ("MAKEDATETIME(X, MAKETIME(13, 5, 9))", lambda x, y: cut("day", x).replace(hour=13, minute=5, second=9)),
    "DATE(X)": ("DATE(X)", lambda x, y: cut("day", x)),
    "DATETIME(X)": ("DATETIME(X)", lambda x, y: x),
    "DATE(text)": ("DATE('2024-02-29')", lambda x, y: dt.datetime(2024, 2, 29)),
    "DATETIME(text)": ("DATETIME('2024-02-29 10:20:30')", lambda x, y: dt.datetime(2024, 2, 29, 10, 20, 30)),
    "DATEPARSE('yyyy-MM-dd', text)": ("DATEPARSE('yyyy-MM-dd', [txt])", "parse"),
    "TODAY()": ("TODAY()", lambda x, y: cut("day", NOW)),
    "NOW()": ("DATETRUNC('day', NOW())", lambda x, y: cut("day", NOW)),
    "ISDATE(text)": ("IF ISDATE([txt]) THEN 1 ELSE 0 END", "isdate"),
    "WEEK(X), from Sunday": ("WEEK(X, 'sunday')", lambda x, y: week(x)),
    "ISOWEEK(X)": ("ISOWEEK(X)", lambda x, y: x.isocalendar()[1]),
    "ISOYEAR(X)": ("ISOYEAR(X)", lambda x, y: x.isocalendar()[0]),
    "YEAR(X), QUARTER(X), MONTH(X), DAY(X)": ("YEAR(X) * 100000 + QUARTER(X) * 10000 + MONTH(X) * 100 + DAY(X)",
                                              lambda x, y: x.year * 100000 + value("quarter", x) * 10000 + x.month * 100 + x.day),
}


def compiled(formula, dialect, timed):
    text = re.sub(r"\bX\b", "[opened]" if timed else "[day]", re.sub(r"\bY\b", "[closed]" if timed else "[due]", formula))
    unit = {"unit_id": "u", "warehouse_tables": ["t1"], "group_by": ["id"], "filters": [], "join_graph": [], "top_n": None,
            "measures": [{"name": "answer", "formula": f"MAX({text})", "formula_language": "tableau-calc"}]}
    return bicompile.compile_unit(unit, TABLE, dialect, columns={"t1": {c for _, c in KINDS}}, types=KINDS, table_of={"t1": "t1"})


def databases():
    lite, duck = sqlite3.connect(":memory:"), duckdb.connect()
    lite.execute("CREATE TABLE t1 (id INTEGER, day TEXT, due TEXT, opened TEXT, closed TEXT, txt TEXT)")
    duck.execute("CREATE TABLE t1 (id INTEGER, day DATE, due DATE, opened TIMESTAMP, closed TIMESTAMP, txt VARCHAR)")
    for db in (lite, duck):
        db.executemany("INSERT INTO t1 VALUES (?, ?, ?, ?, ?, ?)", ROWS)
    return {"sqlite": lite, "duckdb": duck}


def expected(answer, timed):
    out = {}
    for row in ROWS:
        x, y = (None if v is None else dt.datetime.fromisoformat(v) for v in ((row[3], row[4]) if timed else (row[1], row[2])))
        text = row[5]
        valid = bool(text and re.fullmatch(r"\d{4}-\d\d-\d\d", text))
        if answer == "parse":
            out[row[0]] = dt.datetime.fromisoformat(text) if valid else None
        elif answer == "isdate":
            out[row[0]] = int(valid)
        elif answer is None:
            out[row[0]] = None if x is None else add("day", row[0], x)
        else:
            try:
                out[row[0]] = answer(x, y)
            except (TypeError, AttributeError):       # a blank gives a blank
                out[row[0]] = None
    return out


def plain(v):
    if isinstance(v, dt.datetime):
        return v
    if isinstance(v, dt.date):
        return dt.datetime(v.year, v.month, v.day)
    if isinstance(v, str) and re.fullmatch(r"\d{4}-\d\d-\d\d( \d\d:\d\d:\d\d)?", v):
        return dt.datetime.fromisoformat(v)
    if isinstance(v, dt.timedelta):
        raise TypeError("an interval, not a number")
    return v if v is None or isinstance(v, str) else float(v)


def verdict(formula, answer, dialect, timed, dbs):
    """'works', 'wrong', 'fails' or 'refused', and what was seen."""
    got = compiled(formula, dialect, timed)
    if not got.sql:
        return "refused", got.reason
    if dialect in dbs:
        try:
            rows = {k: plain(v) for k, v in dbs[dialect].execute(got.sql).fetchall()}
        except Exception as e:
            return "fails", f"{str(e)[:120]} | {got.sql}"
        want = {k: plain(v) for k, v in expected(answer, timed).items()}
        same = all(rows[k] == v or isinstance(v, float) and isinstance(rows[k], float) and abs(rows[k] - v) < 1e-6 for k, v in want.items())
        return ("works", got.sql) if same else ("wrong", f"{rows} not {want} | {got.sql}")
    return documented(got.sql, dialect), got.sql

# What each database's documentation says about these functions that a parser doesn't check: SQL -> how it goes.
DAY, TIME = r"(?:t\.day|t\.due)", r"(?:t\.opened|t\.closed)"
CLOCK = r"(?i:hour|minute|second)"
AGAINST = {
    "databricks": [(r"DATEDIFF\('", "fails", "the unit of DATEDIFF is a bare word"),
                   (r"DATEDIFF\([A-Z]+, ", "wrong", "DATEDIFF with a unit counts the units that have passed, not the starts between"),
                   (r"ADD_MONTHS\(" + TIME, "wrong", "ADD_MONTHS gives a date, so the time is lost"),
                   (r"t\.\w+ [+-] (?:\d|t\.id)|\d \+ t\.", "fails", "a number added to a date is no documented form")],
    "snowflake": [(TIME + r" [+-] (?:\d|t\.id)|\d \+ " + TIME, "fails", "a number can be added to a DATE only")],
    "postgres": [(TIME + r" [+-] (?:\d|t\.id)|\d \+ " + TIME, "fails", "a number can be added to a date only"),
                 (r"INTERVAL '1 quarter'", "fails", "no quarter in an interval")],
    "redshift": [(TIME + r" [+-] (?:\d|t\.id)|\d \+ " + TIME, "fails", "a number can be added to a DATE only"),
                 (r"DATEDIFF\('", "fails", "the date part of DATEDIFF is a bare word")],
    "bigquery": [(TIME + r" [+-] (?:\d|t\.id)|\d \+ " + TIME, "fails", "a number can be added to a DATE only"),
                 (r"EXTRACT\(" + CLOCK + r" FROM " + DAY, "fails", "a DATE has no hour")],
    "tsql": [(r"(?:DATEPART|DATETRUNC|DATENAME)\(" + CLOCK + ", " + DAY, "fails", "a date has no hour"),
             (r"DATEADD\(" + CLOCK + r", -?\d+, " + DAY, "fails", "a date has no hour"),
             (DAY + r" [+-] (?:\d|t\.id)|\d \+ " + DAY, "fails", "a number can't be added to a date")],
}


def documented(sql, dialect):
    for pattern, how, _why in AGAINST[dialect]:
        if re.search(pattern, sql):
            return how
    return "works"


# The only refusals: what the database lacks, or what Tableau doesn't say.
REFUSED = {
    **{(f"DATENAME('{p}', X)", d): "doesn't say whether it writes 3 or 03" for p in ("hour", "minute") for d in DATABASES},
    ("DATENAME('month', X)", "sqlite"): "no names of months",
    **{("DATEPARSE('yyyy-MM-dd', text)", d): "no parse of text by a format" for d in ("postgres", "redshift", "sqlite")},
    ("ISDATE(text)", "redshift"): "gives NULL rather than an error", ("ISDATE(text)", "sqlite"): "no check of a text as a date",
}
NESTED = {
    "the last day of the month": ("DATEADD('day', -1, DATEADD('month', 1, DATETRUNC('month', X)))", lambda x, y: add("day", -1, add("month", 1, cut("month", x)))),
    "hours, then a month": ("DATEADD('month', 1, DATEADD('hour', 3, X))", lambda x, y: add("month", 1, add("hour", 3, x))),
    "hours, then a difference": ("DATEADD('hour', 3, X) - Y", lambda x, y: (add("hour", 3, x) - y).total_seconds() / 86400),
    "a day of a cut hour": ("DATEADD('day', 1, DATETRUNC('hour', X))", lambda x, y: add("day", 1, cut("hour", x))),
    "a week later than the later one": ("IIF(X > Y, X, Y) + 7", lambda x, y: add("day", 7, max(x, y))),
    "the week of a date": ("WEEK(DATE(X), 'monday')", lambda x, y: week(x, 0)),
}


class EverydayDates(unittest.TestCase):
    maxDiff = None

    def test_every_formula(self):
        dbs = databases()
        self.addCleanup(dbs["sqlite"].close)
        self.addCleanup(dbs["duckdb"].close)
        for cases in (CASES, NESTED):
            for case, (formula, answer) in cases.items():
                for dialect in DATABASES:
                    for timed in (False, True):
                        with self.subTest(case, database=dialect, time=timed):
                            how, why = verdict(formula, answer, dialect, timed, dbs)
                            reason = REFUSED.get((case, dialect))
                            self.assertEqual(how, "refused" if reason else "works", why)
                            self.assertIn(reason or "", why)
                            if how == "works":
                                calls, types = names(why)
                                self.assertLessEqual(calls - {"T1"}, HAS[dialect], why)
                                self.assertLessEqual(types, TYPES[dialect], why)

    def test_a_date_without_a_time_stays_one_in_sqlite(self):
        """Its dates are texts: 2024-02-07 and 2024-02-07 00:00:00 are two of them."""
        dbs = databases()
        self.addCleanup(dbs["sqlite"].close)
        for formula in ("DATEADD('day', 1, X)", "DATEADD('month', 1, X)", "X + 7", "DATETRUNC('week', X, 'sunday')", "MAKEDATE(2024, 2, 29)"):
            for timed, size in ((False, 10), (True, 10 if "TRUNC" in formula or "MAKE" in formula else 19)):
                rows = dbs["sqlite"].execute(compiled(formula, "sqlite", timed).sql).fetchall()
                self.assertEqual({len(v) for _, v in rows if v}, {size}, formula)

    def test_a_part_of_a_day_added_to_a_date(self):
        for dialect in DATABASES:
            for timed in (False, True):
                got = compiled("X + 0.5", dialect, timed)
                if dialect == "tsql" and timed:       # its DATETIME takes one
                    continue
                with self.subTest(database=dialect, time=timed):
                    self.assertFalse(got.sql, got.sql)
                    self.assertIn("whole number of days", got.reason)

    def test_a_week_needs_its_first_day(self):
        for formula in ("WEEK(X)", "DATETRUNC('week', X)", "DATEPART('week', X)", "DATEDIFF('week', X, Y)", "DATENAME('week', X)"):
            for dialect in DATABASES:
                with self.subTest(formula, database=dialect):
                    got = compiled(formula, dialect, True)
                    self.assertFalse(got.sql, got.sql)
                    self.assertIn("start of week" if "TRUNC" not in formula else "the file does not state", got.reason.replace("which the file", "the file"))

    def test_the_workbook_gives_the_first_day(self):
        from metrics_agent.plugs.readers.tableau import _with_week_start
        for formula, expected in (
                ("WEEK([d])", "DATEPART('week', [d], 'monday')"),
                ("WEEK(DATE([d]))", "DATEPART('week', DATE([d]), 'monday')"),
                ("DATETRUNC('week', DATEADD('day', 1, [d]))", "DATETRUNC('week', DATEADD('day', 1, [d]), 'monday')"),
                ('datepart("weekday", [d])', "datepart(\"weekday\", [d], 'monday')"),
                ("DATEDIFF('week', [a], DATE([b]))", "DATEDIFF('week', [a], DATE([b]), 'monday')"),
                ("DATENAME('week', #2024-01-01#)", "DATENAME('week', #2024-01-01#, 'monday')"),
                ("DATEPART('week', DATETRUNC('week', [d]))", "DATEPART('week', DATETRUNC('week', [d], 'monday'), 'monday')"),
                ("DATETRUNC('week', [d], 'sunday')", "DATETRUNC('week', [d], 'sunday')"),
                ("DATETRUNC('month', [d]) // WEEK([d])", "DATETRUNC('month', [d]) // WEEK([d])"),
                ("IF [Week (a, b)] = 'WEEK(' THEN ISOWEEK([d]) END", "IF [Week (a, b)] = 'WEEK(' THEN ISOWEEK([d]) END"),
                ("WEEK([d]", "WEEK([d]")):
            with self.subTest(formula):
                self.assertEqual(_with_week_start(formula, "monday"), expected)

    def test_power_bi_counts_the_same_on_databricks(self):
        """A month from 31 January to 1 February: DATEDIFF with a unit gives 0 there, and Power BI 1."""
        unit = {"unit_id": "u", "warehouse_tables": ["t1"], "group_by": [], "filters": [], "join_graph": [], "top_n": None,
                "measures": [{"name": "answer", "formula": "DATEDIFF(MIN(T1[day]), MAX(T1[due]), MONTH)", "formula_language": "dax"}]}
        sql = bicompile.compile_unit(unit, TABLE, "databricks", columns={"t1": {"day", "due"}}, types=KINDS, table_of={"t1": "t1"}).sql
        self.assertIn("((YEAR(MAX(t.due)) - YEAR(MIN(t.day))) * 12 + MONTH(MAX(t.due)) - MONTH(MIN(t.day)))", sql)


if __name__ == "__main__":
    unittest.main()
