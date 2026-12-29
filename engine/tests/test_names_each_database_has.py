"""A query may only use the functions and types that its database has. HAS lists, from each database's own documentation, those that
the rules and the code beside them write. A new rule that writes another name fails here: look the name up, then add it or its form."""
import datetime as dt
from pathlib import Path
import re
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import plain_pytest  # noqa: F401  the engine's path, or a skip where its packages are missing
import duckdb
import sqlglot

import shop
from engine_steps import READER_DATA, Runner
from metrics_agent.lib import rules
from metrics_agent.plugs.readers import bicompile
from test_databases_without_true_and_false import FORMULAS as ROUTE
from test_dax_by_its_rules import FormulaCompiler, in_context

TABLE = rules.load(READER_DATA / "bi_compiler_rules.yml")
EVERYWHERE = "ABS AVG CAST COALESCE COUNT EXP FLOOR LOWER LTRIM MAX MIN NULLIF REPLACE ROUND RTRIM SIGN SQRT SUM TRIM UPPER"
WINDOWS = "DENSE_RANK FIRST_VALUE LAG LAST_VALUE LEAD PERCENT_RANK RANK ROW_NUMBER"
MOST = "ASCII CEIL CHR GREATEST LEAST LEFT LENGTH LN NTH_VALUE POWER REPEAT RIGHT STDDEV_POP STDDEV_SAMP SUBSTR TRUNC VAR_POP VAR_SAMP"
HAS = {database: set(f"{EVERYWHERE} {WINDOWS} {own}".split()) for database, own in {
    # docs.snowflake.com/en/sql-reference/functions-all
    "snowflake": f"""{MOST} CONVERT_TIMEZONE CURRENT_TIMESTAMP DATEADD DATEDIFF DATE_FROM_PARTS DATE_PART DATE_TRUNC DAY DAYNAME DAYOFWEEKISO
        DAYOFYEAR EXTRACT GENERATOR INITCAP LAST_DAY LISTAGG MEDIAN MOD MONTH PERCENTILE_CONT POSITION QUARTER REGEXP_INSTR REGEXP_REPLACE
        REGEXP_SUBSTR SEQ4 SPLIT_PART SYSDATE TIMESTAMP_NTZ_FROM_PARTS TIME_FROM_PARTS TO_VARCHAR TRY_TO_DATE TRY_TO_TIMESTAMP_NTZ
        WEEKISO YEAR YEAROFWEEKISO""",
    # docs.databricks.com/aws/en/sql/language-manual/sql-ref-functions-builtin-alpha
    "databricks": f"""{MOST} ADD_MONTHS CURRENT_TIMESTAMP CURRENT_TIMEZONE DATEADD DATEDIFF DATE_ADD DATE_FORMAT DATE_PART DATE_SUB DATE_TRUNC
        DAY DAYOFWEEK DAYOFYEAR EXPLODE EXTRACT FROM_UTC_TIMESTAMP HOUR INITCAP LAST_DAY MAKE_DATE MAKE_TIMESTAMP MEDIAN MINUTE MOD MONTH
        PERCENTILE_CONT POSITION QUARTER REGEXP_EXTRACT REGEXP_REPLACE SECOND SEQUENCE SPLIT_PART TIMESTAMPADD TIMESTAMPDIFF TO_UTC_TIMESTAMP
        TRY_CAST TRY_TO_TIMESTAMP WEEKOFYEAR YEAR""",
    # duckdb.org/docs/stable/sql/functions/overview, and `duckdb_functions()`
    "duckdb": f"""{MOST} CURRENT_LOCALTIMESTAMP DATEDIFF DATE_PART DATE_TRUNC DAY DAYOFYEAR EPOCH EXTRACT GENERATE_SERIES ISODOW ISOYEAR LAST_DAY
        MAKE_DATE MAKE_TIME MEDIAN MOD MONTH PERCENTILE_CONT POSITION PRINTF QUARTER RANGE REGEXP_EXTRACT REGEXP_MATCHES REGEXP_REPLACE
        SPLIT_PART STRFTIME TIMEZONE TO_DAYS TO_MONTHS TRY_CAST TRY_STRPTIME UNNEST WEEK YEAR""",
    # www.postgresql.org/docs/16/functions.html
    "postgres": f"""{MOST} DATE_PART DATE_TRUNC DIV EXTRACT GENERATE_SERIES INITCAP MAKE_DATE MAKE_TIME MOD PERCENTILE_CONT PG_INPUT_IS_VALID
        POSITION REGEXP_MATCH REGEXP_REPLACE SPLIT_PART SUBSTRING TO_CHAR""",
    # docs.aws.amazon.com/redshift/latest/dg/c_SQL_functions.html
    "redshift": f"""{MOST.replace(" SUBSTR ", " ")} CONVERT_TIMEZONE DATEADD DATEDIFF DATE_PART DATE_TRUNC EXTRACT GETDATE INITCAP LAST_DAY
        LPAD MEDIAN MOD PERCENTILE_CONT POSITION REGEXP_INSTR REGEXP_REPLACE REGEXP_SUBSTR SPLIT_PART SUBSTRING TO_CHAR TO_DATE""",
    # cloud.google.com/bigquery/docs/reference/standard-sql/functions-all
    "bigquery": f"""{MOST} ARRAY_AGG ARRAY_REVERSE CURRENT_DATE CURRENT_DATETIME DATE DATETIME DATETIME_ADD DATETIME_DIFF DATETIME_TRUNC
        DATE_ADD DATE_SUB DATE_TRUNC DIV EXTRACT FORMAT_DATE FORMAT_DATETIME GENERATE_ARRAY GENERATE_DATE_ARRAY IEEE_DIVIDE INITCAP LAST_DAY
        MOD PARSE_DATETIME PERCENTILE_CONT REGEXP_CONTAINS REGEXP_EXTRACT REGEXP_REPLACE SAFE_CAST SAFE_OFFSET SPLIT STRPOS TIME UNNEST""",
    # learn.microsoft.com/en-us/sql/t-sql/functions/functions
    "tsql": """ASCII CEILING CHARINDEX CONVERT DATEADD DATEDIFF DATEDIFF_BIG DATEFROMPARTS DATENAME DATEPART DATETRUNC DAY EOMONTH FORMAT GENERATE_SERIES
        GETDATE GREATEST LEAST LEFT LEN LOG LOG10 MONTH NCHAR POWER REGEXP_LIKE REGEXP_REPLACE REGEXP_SUBSTR RIGHT SPACE STDEV STDEVP
        STRING_SPLIT SUBSTRING SYSDATETIME SYSDATETIMEOFFSET SYSUTCDATETIME TIMEFROMPARTS TRY_CAST TRY_CONVERT VAR VARP YEAR""",
    # www.sqlite.org/lang_corefunc.html, lang_mathfunc, lang_datefunc, lang_aggfunc
    "sqlite": "CEIL CHAR DATE DATETIME INSTR JULIANDAY LENGTH LN NTH_VALUE POWER PRINTF STRFTIME SUBSTR TIME UNICODE",
}.items()}
for database in HAS.keys() - {"tsql", "sqlite"}:
    HAS[database].add("DATE '...'")          # a date or time written with its type in front, which those two can't read
TYPES = {database: set(own.split()) for database, own in {
    "snowflake": "BIGINT DATE DECIMAL DOUBLE INTEGER TIME TIMESTAMP TIMESTAMP_NTZ VARCHAR",
    "databricks": "BIGINT DATE DECIMAL DOUBLE INT INTEGER STRING TIMESTAMP TIMESTAMP_NTZ",
    "duckdb": "BIGINT DATE DECIMAL DOUBLE INTEGER TIME TIMESTAMP VARCHAR",
    "postgres": "BIGINT DATE DECIMAL INTEGER NUMERIC TIME TIMESTAMP VARCHAR",
    "redshift": "BIGINT DATE DECIMAL INTEGER TIME TIMESTAMP TIMESTAMPTZ VARCHAR",
    "bigquery": "BIGINT BIGNUMERIC DATE DATETIME FLOAT64 INTEGER STRING TIME TIMESTAMP",
    # TIMESTAMP is the version of a row there, not a time.
    "tsql": "BIGINT DATE DATETIME DATETIME2 DECIMAL FLOAT INTEGER NVARCHAR TIME VARCHAR",
    # DATE and TIMESTAMP make a number of a date: CAST('2024-01-05' AS DATE) is 2024.
    "sqlite": "BIGINT DOUBLE INTEGER REAL VARCHAR",
}.items()}
TYPES["postgres"].add("DOUBLE PRECISION")
TYPES["redshift"].add("DOUBLE PRECISION")
FORMULAS = {
    "dax": [
        'Orders[txt] & "x"',
        'SUMX(Orders, Orders[a]^2)',
        'SUM(Orders[a])^0.5',
        'WEEKDAY(MAX(Orders[d]), 2)',
        'MAX(Orders[d])+1',
        'MAX(Orders[d])-MIN(Orders[d])',
        'MIN(SUM(Orders[a]), 3)',
        '"n: " & SUM(Orders[a])',
        'CALCULATE(SUM(Orders[a]),Orders[txt]="x")',
        'INT(SUM(Orders[a]))',
        'SUMX(Orders, IF(Orders[d]>TODAY(), 1, 0))',
        'ROUNDUP(3.21, 1)',
        'CALCULATE(SUM(Orders[a]),CONTAINSSTRING(Orders[txt],"x"))',
        'DATEDIFF(MIN(Orders[d]), MAX(Orders[d]), MONTH)',
        'IF(MAX(Orders[d])=BLANK(), 1, 2)',
        'SUMX(Orders, Orders[d]-Orders[e])',
        'DISTINCTCOUNT(Orders[txt])',
        'SELECTEDVALUE(Orders[txt],"none")',
        'YEAR(MAX(Orders[d]))',
        'MONTH(MAX(Orders[d]))',
        'DAY(MAX(Orders[d]))',
        'QUARTER(MAX(Orders[d]))',
        'LN(MAX(Orders[a]))',
        'LOG(MAX(Orders[a]), 2)',
        'LOG10(MAX(Orders[a]))',
        'STDEV.P(Orders[a])',
        'VAR.P(Orders[a])',
    ],
    "tableau-calc": [
        "[txt] + 'x'",
        "STR([a]) + 'x'",
        'SUM([a])^2',
        'IF [d] > #2024-01-05# THEN [a] END',
        'SUM(IF [d] > #2024-01-05 10:00:00# THEN [a] END)',
        "SUM(IF [d] >= DATE('2024-01-05') THEN [a] END)",
        "COUNTD(DATENAME('week',[d]))",
        "DATETRUNC('month',MAX([d]))",
        "DATETRUNC('week',MAX([d]),'monday')",
        "DATEPART('week',MAX([d]),'monday')",
        'SUM(INT([a]))',
        'SUM(INT([a] * -0.5))',
        'SUM(DIV([a] * -1, 2))',
        'MAX(CHAR(65) + [txt])',
        'MAX(SPACE(2) + [txt] + CHAR(66))',
        'MAX(STR([a]) + STR([a]))',
        'SUM(IF DATE([iso]) > #2023-06-01# THEN [a] END)',
        'SUM(IF DATETIME([d]) >= DATE([iso]) THEN [a] END)',
        'SUM(DATE([iso]) - DATE([d]))',
        'MAX([d] + 1)',
        'MAX(DATE([d]) - 2)',
        'SUM(DIV([a], 3))',
        'SUM(FLOAT([a]))',
        'MAX(DATETIME([iso]))',
        'MAX(LEFT([txt], 2))',
        'MAX(MID([txt], 2))',
        'MAX(MID([txt], 2, 3))',
        "SUM(FIND([txt],'x'))",
        'SUM(LEN([txt]))',
        "SUM(IIF(ENDSWITH([txt],'x'),1,0))",
        'MAX(SPACE(3))',
        'MAX(CHAR(65))',
        'SUM(ASCII([txt]))',
        'SUM(CEILING([a]))',
        'SUM(LN([a]))',
        'SUM(LOG([a], 2))',
        'STDEV([a])',
        'VARP([a])',
        'SUM(SQUARE([a]))',
        'SUM(POWER([a], 0.5))',
        'SUM(QUARTER([d]))',
        'SUM(DAY([d]))',
        'MAX(TODAY())',
        'MAX(NOW())',
        "SUM(DATEDIFF('day',[d],[e]))",
        "MAX(DATEADD('month',1,[d]))",
        'MAX(PROPER([txt]))',
        'SUM(ZN([a]))',
        'MAX(DATE([iso]))',
        'YEAR(MAX([d]))',
        'MONTH(MAX([d]))',
        'MAX(RIGHT([txt], 2))',
        'MAX(RIGHT([txt], 99))',
        "SUM(IIF(CONTAINS([txt], 'x'), 1, 0))",
        "SUM(IIF(STARTSWITH([txt], 'x'), 1, 0))",
        "SUM(IIF(ENDSWITH([txt], ''), 1, 0))",
        'MAX(DATETIME([d]))',
    ],
}
SECOND_ROUTE = ["TIME(1,2,3)", "HOUR(TIME(1,2,3))", "SECOND(TIME(1,2,3))", 'LEFT("abc", 2)', 'RIGHT("abc", 2)', 'MID("abc", 2, 1)', 'LEN("abc")', "FLOOR(7.5, 2)",
                "MEDIANX(Orders, Orders[Amount])", "STDEVX.P(Orders, Orders[Amount])", "VAR.S(Orders[Amount])", "SUMX(GENERATESERIES(1, 5), [Value])"]
COLUMNS = {"orders": {"a", "d", "e", "txt", "iso"}}
KINDS = {("orders", "a"): "int64", ("orders", "d"): "dateTime", ("orders", "e"): "dateTime", ("orders", "txt"): "string",
         ("orders", "iso"): "string"}
# A word before a bracket that is part of the language, and the engine's own marks.
SYNTAX = set("""ALL AND AS BY CASE COLUMN COMPUTE DISTINCT ELSE END EXISTS FILTER FROM GROUP IN INTERVAL IS JOIN LIKE NOT ON OPTION OR OVER
    PARTITION SELECT THEN UNION USING VALUES WHEN WHERE WITHIN EXTENSION GROUPS ISMEMBEROF TABLE USERDOMAIN VIEWER G R""".split())


def names(sql):
    bare = re.sub(r"'(?:''|[^'])*'", "''", sql)
    types = {re.sub(r"\s*\(.*", "", t).strip().upper() for t in re.findall(r"\bAS ([A-Z][A-Z0-9_]*(?: PRECISION)?)(?=\s*[()\]]|$)", bare)}
    calls = {f.upper() for f in re.findall(r"(?<!\bAS )\b([A-Za-z_][A-Za-z_0-9]*)\s*\(", bare)}
    if re.search(r"\b(DATE|TIME|TIMESTAMP|DATETIME)\s+''", bare):
        calls.add("DATE '...'")
    # CONVERT(VARCHAR(10), x), and the type of a column.
    sized = {t.upper() for t in re.findall(r"\b([A-Za-z0-9_]+)\(\d+(?:, ?\d+)?\)", bare)} & set().union(*TYPES.values())
    return calls - SYNTAX - sized, types | sized


def unit(measure):
    return {"unit_id": "u", "warehouse_tables": ["orders"], "group_by": [], "filters": [], "join_graph": [], "top_n": None,
            "measures": [{"name": "answer", **measure}]}


def compiled(formula, language, dialect):
    got = bicompile.compile_unit(unit({"formula": formula, "formula_language": language}), TABLE, dialect,
                                 columns=COLUMNS, types=KINDS, table_of={"orders": "orders"})
    return got.sql


def texts(value, dialect, at=()):
    """The SQL of a row that holds for a database: its own form where the row has one."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from texts(item, dialect, at)
    elif isinstance(value, dict):
        if at and set(value) & {*HAS, "trino", "mysql", "oracle"}:
            yield from texts(value.get(dialect, ""), dialect, at)
            return
        own = {"template": "dialect_templates", "by_arity": "dialect_by_arity"}
        for key, item in value.items():
            if key in ("raises", "untranslatable", "zone_names") or dialect in (value.get(own.get(key)) or {}):
                continue
            parts = (value.get("part_templates") or {}).get(dialect)
            if key == "template" and parts and {p.split(" of a ")[0] for p in parts} >= {p for each in (value.get("literal_values") or value["keyword_values"]).values() for p in each}:
                continue
            yield from texts(item, dialect, (*at, key))


class NamesEachDatabaseHas(unittest.TestCase):
    def test_every_rule(self):
        for dialect in HAS:
            for row in TABLE.rows:
                emit = row.get("emit") or {}
                if not rules._has_form(row, dialect) or emit.get("viewer_bind"):
                    continue
                for sql in texts(emit, dialect):
                    calls, types = names(sql)
                    with self.subTest(rule=row["id"], database=dialect):
                        self.assertLessEqual(calls, HAS[dialect], sql)
                        self.assertLessEqual(types, TYPES[dialect], sql)

    def test_every_formula(self):
        """What the code writes beside the rules: joined text, powers, dates, and the blank of each type."""
        for dialect in HAS:
            for language, formulas in FORMULAS.items():
                for formula in formulas:
                    with self.subTest(formula, database=dialect):
                        sql = compiled(formula, language, dialect)
                        if not sql:
                            continue
                        calls, types = names(sql)
                        self.assertLessEqual(calls, HAS[dialect], sql)
                        self.assertLessEqual(types, TYPES[dialect], sql)
                        if dialect == "tsql":
                            self.assertNotIn("||", sql)
                        sqlglot.parse_one(sql, read=dialect)

    def test_the_second_route(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(FormulaCompiler, "compile_unit", in_context):
            root, forms = Path(tmp), {f"m{i}": f for i, f in enumerate([*ROUTE.values(), *FORMULAS["dax"][:3], *SECOND_ROUTE])}
            forms = {m: f.replace("Orders[txt]", "MAX(Orders[Status])").replace("Orders[a]", "Orders[Amount]") for m, f in forms.items()}
            report = shop.write_report(root / "report", forms, [(m, m, ("Date", "Year"), []) for m in forms])
            for dialect in HAS:
                run = Runner(root / dialect)
                run.stage("s0_inputs.py", "--dialect", dialect, "--bi", str(report), "--bi-vendor", "powerbi")
                for step in ("a1_parse_bi", "a2_question_units", "a3_translate"):
                    run.stage(step)
                for c in run.read("bi_candidates.json")["candidates"]:
                    calls, types = names(c["sql"])
                    calls = {f for f in calls if not re.fullmatch(r"(CTX|SRC)\d+", f)}
                    with self.subTest(forms[c["title"]] if c["title"] in forms else c["title"], database=dialect):
                        self.assertLessEqual(calls, HAS[dialect] | {"STRING_AGG", "LISTAGG", "SUBSTRING"}, c["sql"])
                        self.assertLessEqual(types, TYPES[dialect], c["sql"])

    def test_sqlite_gives_what_duckdb_gives(self):
        """The forms that SQLite needs, run on the same rows."""
        rows = [(7, "2024-01-05", "2023-11-30", "abc x", "2024-02-29"), (3, "2023-06-01", "2023-06-01", "x", "2023-01-31"),
                (10, "2024-12-31", "2024-02-29", "Zürich", "2022-12-31")]
        lite, duck = sqlite3.connect(":memory:"), duckdb.connect()
        lite.execute("CREATE TABLE orders (a INTEGER, d TEXT, e TEXT, txt TEXT, iso TEXT)")
        duck.execute("CREATE TABLE orders (a INTEGER, d TIMESTAMP, e TIMESTAMP, txt VARCHAR, iso VARCHAR)")
        for db in (lite, duck):
            db.executemany("INSERT INTO orders VALUES (?, ?, ?, ?, ?)", rows)
        compared = 0
        for language, formulas in FORMULAS.items():
            for formula in formulas:
                one, other = (compiled(formula, language, d) for d in ("sqlite", "duckdb"))
                if not one or not other or "NOW()" in formula:
                    continue
                with self.subTest(formula):
                    got, expected = ([r[0] for r in db.execute(sql).fetchall()] for db, sql in ((lite, one), (duck, other)))
                    for x, y in zip(got, expected):
                        if isinstance(y, (dt.date, dt.datetime)):
                            self.assertEqual(str(x)[:10], str(y)[:10])
                        elif isinstance(y, str) or y is None:
                            self.assertEqual(x, y)
                        else:
                            self.assertAlmostEqual(float(x), float(y))
                    self.assertEqual(len(got), len(expected))
                    compared += 1
        self.assertGreater(compared, 35)
        lite.close()

    def test_forms_with_a_reason(self):
        for formula, language, dialect, expected in (
                ("YEAR(MAX(Orders[d]))", "dax", "postgres", "CAST(EXTRACT(YEAR FROM MAX(t.d)) AS INTEGER)"),
                ("QUARTER(MAX([d]))", "tableau-calc", "tsql", "DATEPART(quarter, MAX(t.d))"),
                # TRUNC takes a date there, and a VARCHAR needs a length.
                ("SUM(INT([a]))", "tableau-calc", "databricks", "SUM(CAST(t.a AS BIGINT))"),
                ('Orders[txt] & "x"', "dax", "databricks", "COALESCE(CAST(t.txt AS STRING), '') || 'x'"),
                # The type of a power is its first argument's there: 2 to the power 0.5 would be 1.
                ("SUM(Orders[a])^0.5", "dax", "tsql", "POWER(CAST(SUM(t.a) AS FLOAT), 0.5)"),
                # LEN leaves out the spaces at the end.
                ("SUM(LEN([txt]))", "tableau-calc", "tsql", "(LEN(t.txt + '.') - 1)"),
                ("MAX(MID([txt], 2))", "tableau-calc", "tsql", "SUBSTRING(t.txt, 2, LEN(t.txt + '.'))"),
                ("MAX([d] - 2)", "tableau-calc", "tsql", "DATEADD(DAY, -(2), t.d)"),
                ("SUM([d] - [e])", "tableau-calc", "sqlite", "((CAST(STRFTIME('%s', t.d) AS REAL) - CAST(STRFTIME('%s', t.e) AS REAL)) / 86400)"),
                ("SUM(IF [d] > #2024-01-05# THEN [a] END)", "tableau-calc", "sqlite", "t.d > DATE('2024-01-05')")):
            with self.subTest(formula, database=dialect):
                self.assertIn(expected, compiled(formula, language, dialect))

    def test_no_form_is_refused_by_name(self):
        for measure in ({"formula": "STDEV([a])", "formula_language": "tableau-calc"},
                        {"aggregation": "stdev", "column": "a", "formula": None, "formula_language": None}):
            got = bicompile.compile_unit(unit(measure), TABLE, "sqlite", columns=COLUMNS)
            self.assertFalse(got.sql)
            self.assertIn("no function for a standard deviation", got.reason)


if __name__ == "__main__":
    unittest.main()
