"""The compiler's per-dialect rule data, for every warehouse dialect the readers write.

A rule row that spells its SQL per dialect either has a form for each dialect, or names in its
`no_form` what the dialect lacks (read into the refusal), or is one of the engine gaps listed
in OPEN below. Each form is compiled through the engine and parsed by sqlglot in its dialect;
the forms DuckDB can run are run there and compared with the formula language's meaning; the
rest are pinned as golden SQL text. Every name here is synthetic.
"""
from __future__ import annotations

import plain_pytest as pytest

import datetime as dt
import re
from decimal import ROUND_HALF_EVEN, Decimal

import duckdb
import sqlglot
import yaml

from engine_steps import READER_DATA
from metrics_agent import sockets
from metrics_agent.lib import rules as R
from metrics_agent.plugs.readers import bicompile as B
from metrics_agent.plugs.readers import daxtables as DT
from metrics_agent.plugs.readers import mquery_steps as MS

RULES = READER_DATA / "bi_compiler_rules.yml"
TABLE = R.load(RULES)
DIALECTS = yaml.safe_load((READER_DATA / "reader_dialects.yml").read_text(encoding="utf-8"))
# The warehouse dialects the built-in readers write SQL for (reader_dialects.yml's connectors
# with a SQL dialect, Snowflake and DuckDB).
TARGETS = ("snowflake", "duckdb", "postgres", "redshift", "databricks", "bigquery", "tsql")
COLS = {"retail.fct_sales": {"a", "b", "d", "e", "txt", "channel"}}

# Engine gaps a row's data cannot close: the dialect needs the engine to write its statement
# another way. Listed here so a new gap is a test failure, not a silent one.
OPEN = {
    ("dax.divide_operator", "redshift"): "whether DOUBLE PRECISION accepts 'Infinity' and "
                                         "'NaN' is not confirmed for Redshift",
}


def _unit(**kw):
    u = {"unit_id": "u", "warehouse_tables": ["retail.fct_sales"], "group_by": [],
         "measures": [], "filters": [], "top_n": None, "join_graph": []}
    u.update(kw)
    return u


def _calc(formula: str, language: str = "tableau-calc", agg=None):
    return {"name": "x", "aggregation": agg, "formula": formula, "formula_language": language}


def _compile(measure: dict, dialect: str, **kw) -> sockets.Compiled:
    return B.compile_unit(_unit(measures=[measure], **kw), TABLE, dialect, columns=COLS)


def _parses(sql: str, dialect: str) -> None:
    sqlglot.parse_one(sql, read=dialect)


# ------------------------------------------------------------------ coverage of the data
def test_every_row_has_a_form_a_reason_or_an_open_gap_for_each_dialect():
    """Each row restricted to some dialects names, for every other target dialect, what the
    dialect lacks (`no_form`), or is an engine gap in OPEN."""
    missing = []
    for row in TABLE.rows:
        allowed = row.get("dialects")
        if not allowed:
            continue
        lacking = {k.lower() for k in row.get("no_form") or {}}
        for d in TARGETS:
            if d not in allowed and d not in lacking and (row["id"], d) not in OPEN:
                missing.append(f"{row['id']}: {d}")
    assert not missing, missing


def test_every_per_dialect_map_covers_the_rows_dialects():
    """A per-dialect map in a row's emit (date arithmetic, a week's start, a part's name,
    `now`) holds every dialect the row lists, where the row has no template to fall back on."""
    per_dialect = ("days_back", "weekday_iso", "date_math", "day_of_year", "year_start",
                   "parts", "date_template", "datetime_template", "shift", "now",
                   "number_type", "text_type", "formats")
    gaps = []
    for row in TABLE.rows:
        emit = row.get("emit") or {}
        for key in per_dialect:
            m = emit.get(key)
            if not isinstance(m, dict):
                continue
            for d in row.get("dialects") or TARGETS:
                if d in TARGETS and d not in m and not (
                        key == "formats" and d in (emit.get("whole_formats") or {})):
                    gaps.append(f"{row['id']}.{key}: {d}")
    assert not gaps, gaps


def test_a_dialect_without_a_form_is_refused_with_what_it_lacks():
    r = _compile(_calc("PROPER([txt])"), "duckdb")
    assert not r.sql and "capitalises each word" in r.reason
    r = _compile({"name": "a", "aggregation": "median", "formula": None,
                  "formula_language": None}, "tsql")
    assert not r.sql and "PERCENTILE_CONT is a window function only" in r.reason


def test_a_no_form_entry_cannot_also_be_a_listed_dialect():
    row = {"id": "tableau.x", "match": {"language": "tableau-calc", "function": "X"},
           "emit": {"template": "X({0})"}, "dialects": ["duckdb"], "tier": "stable",
           "evidence": "tableau-calc", "no_form": {"duckdb": "none"}}
    with pytest.raises(R.RuleError, match="both in dialects and no_form"):
        R.validate([row])


# ------------------------------------------------------------------ each form parses
# A call per function row, in its own language, over the synthetic columns.
TABLEAU = {
    "tableau.datetrunc": "DATETRUNC('month', [d])",
    "tableau.isoweek": "ISOWEEK([d])", "tableau.isoyear": "ISOYEAR([d])",
    "tableau.isoweekday": "ISOWEEKDAY([d])",
    "tableau.dateadd": "DATEADD('month', 2, [d])",
    "tableau.datepart": "DATEPART('dayofyear', [d])",
    "tableau.datediff": "DATEDIFF('month', [d], [e])",
    "tableau.now": "NOW()", "tableau.today": "TODAY()",
    "tableau.str": "STR([a])",
    "tableau.datename": "DATENAME('month', [d])",
    "tableau.week": "DATEPART('week', [d], 'sunday')",
    "tableau.makedate": "MAKEDATE(2024, 2, 29)",
    "tableau.maketime": "MAKETIME(13, 5, 9)",
    "tableau.makedatetime": "MAKEDATETIME([d], MAKETIME(13, 5, 9))",
    "tableau.isdate": "IIF(ISDATE([txt]), 1, 0)",
    "tableau.dateparse": "DATEPARSE('yyyy-MM-dd', [txt])",
    "tableau.split": "SPLIT([txt], '-', -2)",
    "tableau.regexp_match": "IIF(REGEXP_MATCH([txt], 'a\\d'), 1, 0)",
    "tableau.regexp_extract": "REGEXP_EXTRACT([txt], 'a(\\d)')",
    "tableau.regexp_extract_nth": "REGEXP_EXTRACT_NTH([txt], 'a(\\d)(b)', 2)",
    "tableau.regexp_replace": "REGEXP_REPLACE([txt], 'a', 'b')",
    "tableau.proper": "PROPER([txt])",
    "tableau.attr": "ATTR([txt])",
    "tableau.median": "MEDIAN([a])",
    "tableau.percentile": "PERCENTILE([a], 0.9)",
    "tableau.contains": "IIF(CONTAINS([txt], 'x'), 1, 0)",
    "tableau.startswith": "IIF(STARTSWITH([txt], 'x'), 1, 0)",
    "tableau.username": "USERNAME()",
}
DAX = {
    "dax.median": "MEDIAN(Sales[a])",
    "dax.datediff": "DATEDIFF(MIN(Sales[d]), MAX(Sales[e]), QUARTER)",
    "dax.divide_operator": "SUM(Sales[a]) / SUM(Sales[b])",
    "dax.containsstring": "CALCULATE(SUM(Sales[a]), CONTAINSSTRING(Sales[txt], \"x\"))",
    "dax.minx": "MINX({ SUM(Sales[a]), SUM(Sales[b]) }, [Value])",
    "dax.maxx": "MAXX({ SUM(Sales[a]), SUM(Sales[b]) }, [Value])",
}
_CASES = ([(rid, f, "tableau-calc", d) for rid, f in TABLEAU.items() for d in TARGETS]
          + [(rid, f, "dax", d) for rid, f in DAX.items() for d in TARGETS])


def _allowed(rid: str, dialect: str) -> bool:
    row = next(r for r in TABLE.rows if r["id"] == rid)
    return not row.get("dialects") or dialect in row["dialects"]


@pytest.mark.parametrize("rid,formula,language,dialect", _CASES,
                         ids=[f"{c[0]}-{c[3]}" for c in _CASES])
def test_each_form_compiles_and_parses_in_its_dialect(rid, formula, language, dialect):
    agg = "sum" if language == "dax" and rid == "dax.datediff" else None
    r = _compile(_calc(formula, language, agg), dialect)
    if not _allowed(rid, dialect):
        assert not r.sql and dialect in r.reason, (rid, dialect, r.sql)
        return
    assert r.sql, (rid, dialect, r.reason)
    # The week number is the engine's, from the WEEK row's data.
    assert {"tableau.week": "engine.tableau_week"}.get(rid, rid) in r.rules_used, (
        rid, r.rules_used)
    _parses(r.sql, dialect)


# ------------------------------------------------------------------ golden SQL text
# The forms no warehouse here runs: pinned, so a change to one is seen.
GOLDEN = [
    ("DATETRUNC('quarter', [d])", "bigquery", "DATETIME_TRUNC(CAST(t.d AS DATETIME), quarter)"),
    ("DATETRUNC('quarter', [d])", "tsql", "DATETRUNC(quarter, t.d)"),
    ("DATEPART('dayofyear', [d])", "postgres", "CAST(DATE_PART('doy', t.d) AS INTEGER)"),
    ("DATEPART('month', [d])", "bigquery", "EXTRACT(month FROM t.d)"),
    ("ISOYEAR([d])", "tsql", "YEAR(DATEADD(day, 26 - DATEPART(iso_week, t.d), t.d))"),
    ("ISOWEEKDAY([d])", "tsql",
     "(((DATEDIFF(day, CAST('1900-01-01' AS DATE), t.d) % 7) + 7) % 7 + 1)"),
    ("DATEDIFF('month', [d], [e])", "postgres",
     "CAST((EXTRACT(YEAR FROM t.e) - EXTRACT(YEAR FROM t.d)) * 12 + EXTRACT(MONTH FROM t.e) "
     "- EXTRACT(MONTH FROM t.d) AS INTEGER)"),
    ("DATEDIFF('hour', [d], [e])", "bigquery",
     "DATETIME_DIFF(CAST(t.e AS DATETIME), CAST(t.d AS DATETIME), hour)"),
    ("DATEDIFF('day', [d], [e])", "tsql", "DATEDIFF(day, t.d, t.e)"),
    ("DATENAME('month', [d])", "postgres", "TO_CHAR(t.d, 'FMMonth')"),
    ("DATENAME('weekday', [d])", "tsql", "LEFT(DATENAME(weekday, t.d), 3)"),
    ("DATEPARSE('dd/MM/yyyy', [txt])", "tsql", "TRY_CONVERT(DATETIME2, t.txt, 103)"),
    ("DATEPARSE('yyyy-MM-dd HH:mm:ss.SSS', [txt])", "bigquery",
     "SAFE.PARSE_DATETIME('%Y-%m-%d %H:%M:%E3S', t.txt)"),
    ("MAKEDATE(2024, 2, 29)", "redshift",
     "TO_DATE(LPAD(CAST(2024 AS VARCHAR), 4, '0') || LPAD(CAST(2 AS VARCHAR), 2, '0') || "
     "LPAD(CAST(29 AS VARCHAR), 2, '0'), 'YYYYMMDD')"),
    ("NOW()", "tsql", "CAST(SYSDATETIME() AS DATETIME2)"),
    ("USERNAME()", "tsql", "@viewer_user_name"),
]


@pytest.mark.parametrize("formula,dialect,want", GOLDEN, ids=[f"{g[1]}:{g[0]}" for g in GOLDEN])
def test_golden_sql_of_forms_no_local_engine_runs(formula, dialect, want):
    r = _compile(_calc(formula), dialect)
    assert r.sql and want in r.sql, (r.reason, r.sql)
    _parses(r.sql, dialect)


def test_a_dateparse_format_t_sql_has_no_style_for_is_refused_by_name():
    r = _compile(_calc("DATEPARSE('MMM yyyy', [txt])"), "tsql")
    assert not r.sql and "is none of the tsql styles" in r.reason


# ------------------------------------------------------------------ statements per dialect
def _sum_a():
    return {"name": "a", "aggregation": "sum", "formula": None, "formula_language": None}


_FILTERS = {
    "relative_date_month": {"period": "month", "first": -2, "last": 0},
    "relative_date_week_to_date": {"period": "week", "first": -1, "last": 0,
                                   "week_start": "sunday", "include_future": False},
    "relative_date_in_a_zone": {"period": "day", "first": -6, "last": 0,
                                "time_zone": "Europe/Rome"},
}


@pytest.mark.parametrize("dialect", TARGETS)
@pytest.mark.parametrize("name", sorted(_FILTERS))
def test_a_relative_date_filter_compiles_in_every_dialect(name, dialect):
    r = B.compile_unit(_unit(measures=[_sum_a()], group_by=["channel"], filters=[{
        "scope": "ws", "stage": "dimension", "column": "d", "op": "relative_date",
        "evidence": "t", "value": _FILTERS[name]}]), TABLE, dialect, columns=COLS)
    assert r.sql, r.reason
    _parses(r.sql, dialect)


def test_a_time_zone_t_sql_has_no_name_for_is_refused_by_name():
    r = B.compile_unit(_unit(measures=[_sum_a()], filters=[{
        "scope": "ws", "stage": "dimension", "column": "d", "op": "relative_date",
        "evidence": "t", "value": {"period": "day", "first": 0, "last": 0,
                                   "time_zone": "Asia/Kathmandu"}}]), TABLE, "tsql",
        columns=COLS)
    assert not r.sql and "names by its own names" in r.reason


@pytest.mark.parametrize("dialect", TARGETS)
def test_a_relative_range_with_a_week_compiles_in_every_dialect(dialect):
    r = B.compile_unit(_unit(measures=[_sum_a()], filters=[{
        "scope": "ws", "stage": "dimension", "column": "d", "op": "relative_range",
        "evidence": "t", "value": {"week_start": "sunday",
                                   "lower": {"steps": [["add", -2, "month"], ["span", "week"]]},
                                   "upper": {"steps": [["span", "month"]]}}}]),
        TABLE, dialect, columns=COLS)
    assert r.sql, r.reason
    _parses(r.sql, dialect)


@pytest.mark.parametrize("dialect", TARGETS)
@pytest.mark.parametrize("op,value", [("period_to_date", "month"), ("contains", "x"),
                                      ("starts_with", "x")])
def test_filter_operators_compile_in_every_dialect(op, value, dialect):
    r = B.compile_unit(_unit(measures=[_sum_a()], filters=[{
        "scope": "ws", "stage": "dimension", "column": "txt" if op != "period_to_date" else "d",
        "op": op, "evidence": "t", "value": value}]), TABLE, dialect, columns=COLS)
    assert r.sql, r.reason
    _parses(r.sql, dialect)
    if dialect == "bigquery" and op != "period_to_date":
        assert "STRPOS(t.txt, 'x')" in r.sql


@pytest.mark.parametrize("dialect", TARGETS)
def test_a_fixed_level_of_detail_joins_null_to_null_in_every_dialect(dialect):
    r = B.compile_unit(_unit(group_by=["channel", "txt"], measures=[_calc(
        "SUM([a]) / MIN({FIXED [channel]: SUM([a])})", agg="custom")]), TABLE, dialect,
        columns=COLS)
    assert r.sql, r.reason
    _parses(r.sql, dialect)
    nse = (next(x for x in TABLE.rows if x["id"] == "op.null_safe_eq")["emit"]
           .get("dialect_templates") or {}).get(dialect, "{0} IS NOT DISTINCT FROM {1}")
    assert nse.format("l1.k0", "t.channel") in r.sql


def test_the_written_out_null_safe_join_matches_null_to_null_on_duckdb():
    """Redshift's and T-SQL's form, run: NULL meets NULL, and nothing else meets NULL."""
    nse = next(x for x in TABLE.rows if x["id"] == "op.null_safe_eq")
    form = nse["emit"]["dialect_templates"]["redshift"]
    con = duckdb.connect()
    got = con.execute(f"""
        SELECT a.k, b.k FROM (VALUES (1), (NULL)) a(k)
        JOIN (VALUES (1), (NULL), (2)) b(k) ON {form.format('a.k', 'b.k')}
        ORDER BY 1 NULLS LAST""").fetchall()
    assert got == [(1, 1), (None, None)]


@pytest.mark.parametrize("dialect", ("snowflake", "duckdb", "postgres", "bigquery",
                                     "redshift", "databricks", "tsql"))
def test_previous_value_recursion_compiles_where_the_dialect_has_it(dialect):
    r = B.compile_unit(_unit(group_by=["channel"], measures=[{
        "name": "x", "aggregation": "custom", "formula_language": "tableau-calc",
        "formula": "IIF(SUM([a]) > 0, PREVIOUS_VALUE(1) * 2, PREVIOUS_VALUE(1) + SUM([a]))",
        "table_calc": {"addressing": ["channel"], "partitioning": []}}]), TABLE, dialect,
        columns=COLS)
    assert r.sql, r.reason
    if dialect == "databricks":
        # Databricks' own cap on a recursion's depth (Runtime 17.0+), which sqlglot does not
        # read; the default (100 levels) would stop a longer partition.
        assert "__r MAX RECURSION LEVEL 1000000 AS (" in r.sql
        _parses(r.sql.replace(" MAX RECURSION LEVEL 1000000", ""), dialect)
    else:
        _parses(r.sql, dialect)
    if dialect == "tsql":
        # A WITH only at the top of a T-SQL statement, and no 100-level cap.
        assert r.sql.startswith("WITH __b1 AS (") and "/*__" not in r.sql
        assert r.sql.rstrip().endswith("OPTION (MAXRECURSION 0)")
        assert "JOIN (\n" in r.sql and "RECURSIVE" not in r.sql


@pytest.mark.parametrize("dialect", TARGETS)
def test_time_intelligence_has_date_arithmetic_in_every_dialect(dialect):
    from test_dax_semantics import _compile as dax_compile, _ti_unit  # noqa: PLC0415
    r = dax_compile(_ti_unit([("ytd", "TOTALYTD ( [Sales], dim_date[date_key] )"),
                              ("pm", "CALCULATE ( [Sales], DATEADD ( dim_date[date_key], -1, "
                                     "MONTH ) )")]), dialect=dialect)
    assert r.sql, r.reason


@pytest.mark.parametrize("dialect", TARGETS)
def test_a_calendar_and_a_series_have_rows_in_every_dialect(dialect):
    reader = DT._Reader(TABLE, dialect, {})
    for fn, start, n, step in (("CALENDAR", "CAST('2024-01-30' AS DATE)", 40, "1"),
                               ("GENERATESERIES", "0", 11, "0.5")):
        sql = reader.series(fn, start, n, step, "v")
        _parses(sql, dialect)


def test_the_redshift_series_holds_its_rows_and_refuses_more_than_it_can():
    reader = DT._Reader(TABLE, "redshift", {})
    sql = reader.series("GENERATESERIES", "1", 1234, "2", "v")
    got = duckdb.connect().execute(f"SELECT COUNT(*), MIN(v), MAX(v) FROM ({sql}) s").fetchone()
    assert got == (1234, 1, 1 + 2 * 1233)
    with pytest.raises(DT.NotATable, match="holds at most 1000000"):
        reader.series("GENERATESERIES", "1", 1_000_001, "1", "v")


# ------------------------------------------------------------------ Power Query (M)
@pytest.mark.parametrize("dialect", ("postgres", "redshift", "tsql", "snowflake", "duckdb",
                                     "databricks", "bigquery"))
def test_rounding_half_to_even_is_written_in_every_dialect(dialect):
    sql = MS.round_even("t.x", 2, dialect)
    _parses(f"SELECT {sql} FROM s AS t", dialect)


@pytest.mark.parametrize("dialect", ("postgres", "redshift", "tsql"))
def test_the_written_out_half_even_rounding_is_banker_s_rounding(dialect):
    """The closed form, run on DuckDB in exact decimals (Postgres's NUMERIC read as DuckDB's
    DECIMAL(38, 10); T-SQL's truncating ROUND(v, 0, 1) as TRUNC), against Python's."""
    values = [Decimal(v) for v in ("0.125", "0.135", "-0.125", "2.5", "3.5", "-2.5", "1.005",
                                   "1.015", "12.3449", "99.995", "-7.385", "0")]
    con = duckdb.connect()
    for digits in (2, 0, -1):
        sql = MS.round_even("v", digits, dialect).replace("AS NUMERIC)", "AS DECIMAL(38, 10))")
        if dialect == "tsql":
            sql = re.sub(r"ROUND\(([^()]*\([^()]*\([^()]*\)\) \* [^,]+), 0, 1\)",
                         r"TRUNC(\1)", sql).replace(" / 2, 0) / ", " / 2) / ")
        for v in values:
            got = con.execute(f"SELECT {sql} FROM (SELECT CAST('{v}' AS DECIMAL(38, 10)) AS v)"
                              ).fetchone()[0]
            want = v.quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_EVEN)
            assert Decimal(str(got)) == want, (dialect, v, digits, sql)


@pytest.mark.parametrize("dialect", ("redshift", "bigquery", "tsql"))
def test_a_date_relative_to_the_refresh_has_a_clock_in_every_dialect(dialect):
    clock = MS._Clock(dialect)
    for sql in (clock.today(), clock.shift("month", -3, clock.today()),
                clock.trunc("year", clock.now()), clock.week_start(clock.today())):
        _parses(f"SELECT {sql}", dialect)


def test_t_sql_division_by_zero_in_m_is_refused_with_what_it_lacks():
    assert "FLOAT holds no infinity" in (DIALECTS["no_form"]["float_specials"]["tsql"])


# ------------------------------------------------------------------ forms run on DuckDB
DATES = [dt.date(2019, 12, 25) + dt.timedelta(days=i) for i in range(0, 2300, 3)]
_ISO_DAY = {"monday": 1, "tuesday": 2, "wednesday": 3, "thursday": 4, "friday": 5,
            "saturday": 6, "sunday": 7}


@pytest.fixture(scope="module")
def dates():
    con = duckdb.connect()
    con.execute("CREATE TABLE f (d DATE, e DATE)")
    con.executemany("INSERT INTO f VALUES (?, ?)",
                    [(d, DATES[(i * 7 + 11) % len(DATES)]) for i, d in enumerate(DATES)])
    return con


def _run_expr(con, sql: str) -> list:
    return [r[0] for r in con.execute(f"SELECT {sql} FROM f t ORDER BY t.d").fetchall()]


def _week_number(d: dt.date, start: str) -> int:
    jan1 = dt.date(d.year, 1, 1)
    off = (jan1.isoweekday() - _ISO_DAY[start] + 7) % 7
    return (d.timetuple().tm_yday - 1 + off) // 7 + 1


@pytest.mark.parametrize("start", ["sunday", "monday", "wednesday"])
def test_the_postgres_week_number_and_weekday_are_tableau_s_on_duckdb(dates, start):
    """Postgres's forms (EXTRACT, DATE_TRUNC, MOD) are DuckDB's too: run there."""
    week, _p = B.compile_expression(f"DATEPART('week', [d], '{start}')", "tableau-calc",
                                    TABLE, "t", "postgres")
    day, _p = B.compile_expression(f"DATEPART('weekday', [d], '{start}')", "tableau-calc",
                                   TABLE, "t", "postgres")
    trunc, _p = B.compile_expression(f"DATETRUNC('week', [d], '{start}')", "tableau-calc",
                                     TABLE, "t", "postgres")
    assert _run_expr(dates, week) == [_week_number(d, start) for d in DATES]
    assert _run_expr(dates, day) == [(d.isoweekday() - _ISO_DAY[start] + 7) % 7 + 1
                                     for d in DATES]
    got = [x.date() if isinstance(x, dt.datetime) else x for x in _run_expr(dates, trunc)]
    assert got == [d - dt.timedelta(days=(d.isoweekday() - _ISO_DAY[start] + 7) % 7)
                   for d in DATES]


def _boundaries(a: dt.date, b: dt.date, part: str) -> int:
    if part == "year":
        return b.year - a.year
    if part == "quarter":
        return (b.year - a.year) * 4 + (b.month - 1) // 3 - (a.month - 1) // 3
    if part == "month":
        return (b.year - a.year) * 12 + b.month - a.month
    return (b - a).days


@pytest.mark.parametrize("part", ["year", "quarter", "month", "day"])
def test_the_postgres_datediff_counts_part_boundaries_on_duckdb(dates, part):
    sql, _p = B.compile_expression(f"DATEDIFF('{part}', [d], [e])", "tableau-calc", TABLE,
                                   "t", "postgres")
    pairs = dates.execute("SELECT d, e FROM f ORDER BY d").fetchall()
    assert _run_expr(dates, sql) == [_boundaries(a, b, part) for a, b in pairs]


def test_the_postgres_week_datediff_counts_week_starts_on_duckdb(dates):
    sql, _p = B.compile_expression("DATEDIFF('week', [d], [e], 'monday')", "tableau-calc",
                                   TABLE, "t", "postgres")
    pairs = dates.execute("SELECT d, e FROM f ORDER BY d").fetchall()

    def ws(x):
        return x - dt.timedelta(days=x.isoweekday() - 1)
    assert [int(x) for x in _run_expr(dates, sql)] == [(ws(b) - ws(a)).days // 7
                                                       for a, b in pairs]


# The ISO weekday arithmetic of the forms DuckDB cannot run as written, with the one call
# that differs replaced by DuckDB's same-meaning call: BigQuery's DAYOFWEEK is Sunday = 1
# (DuckDB's DOW + 1); T-SQL's DATEDIFF takes its part as a keyword.
_SHIMS = {
    "bigquery": lambda s: s.replace("EXTRACT(DAYOFWEEK FROM t.d)", "(EXTRACT(DOW FROM t.d) + 1)"),
    "tsql": lambda s: s.replace("DATEDIFF(day,", "DATEDIFF('day',"),
    "redshift": lambda s: s,
    "databricks": lambda s: s.replace("DAYOFWEEK(t.d)", "(EXTRACT(DOW FROM t.d) + 1)"),
}


@pytest.mark.parametrize("dialect", sorted(_SHIMS))
def test_each_dialect_s_iso_weekday_arithmetic_is_monday_one_on_duckdb(dates, dialect):
    row = next(r for r in TABLE.rows if r["id"] == "tableau.datepart")
    sql = _SHIMS[dialect](row["emit"]["weekday_iso"][dialect].format("t.d"))
    assert _run_expr(dates, sql) == [d.isoweekday() for d in DATES], sql


def test_the_redshift_iso_year_is_the_year_of_the_week_s_thursday_on_duckdb(dates):
    row = next(r for r in TABLE.rows if r["id"] == "tableau.isoyear")
    sql = row["emit"]["dialect_templates"]["redshift"].format("t.d")
    sql = re.sub(r"DATEADD\(day, (.+), t\.d\)\)", r"(t.d + CAST(\1 AS INTEGER)))", sql)
    assert _run_expr(dates, sql) == [d.isocalendar()[0] for d in DATES], sql


def test_the_postgres_date_arithmetic_clamps_to_the_month_s_last_day_on_duckdb():
    math = next(r for r in TABLE.rows if r["id"] == "dax.datesytd")["emit"]["date_math"][
        "postgres"]
    con = duckdb.connect()
    d = "DATE '2024-01-31'"
    assert con.execute("SELECT " + math["add_months"].format(d, 1)).fetchone()[0] == \
        dt.date(2024, 2, 29)
    assert con.execute("SELECT " + math["month_end"].format("DATE '2023-02-10'")
                       ).fetchone()[0] == dt.date(2023, 2, 28)
    assert con.execute("SELECT " + math["trunc"].replace("{1}", "quarter").format(
        "DATE '2024-05-17'")).fetchone()[0] == dt.date(2024, 4, 1)


# ------------------------------------------------------------------ T-SQL window order
_CALCS = ["RUNNING_SUM(SUM([a]))", "INDEX()", "LOOKUP(SUM([a]), -1)", "FIRST()",
          "WINDOW_AVG(SUM([a]), -1, 1)", "RANK(SUM([a]))", "RUNNING_COUNT(SUM([a]))"]


@pytest.mark.parametrize("formula", _CALCS)
def test_a_table_calculation_orders_empty_members_first_without_nulls_first(formula):
    """T-SQL has no NULLS FIRST: its statement sorts on a key for the empty member. Its
    statement is plain SQL, so DuckDB runs it: the same rows as DuckDB's own statement, the
    empty member first."""
    def compiled(dialect):
        r = B.compile_unit(_unit(group_by=["channel"], measures=[{
            "name": "x", "aggregation": "custom", "formula_language": "tableau-calc",
            "formula": formula, "table_calc": {"addressing": ["channel"], "partitioning": []}}]),
            TABLE, dialect, columns=COLS)
        assert r.sql, r.reason
        return r.sql
    tsql = compiled("tsql")
    assert "NULLS" not in tsql.replace("IGNORE NULLS", "")
    _parses(tsql, "tsql")
    con = duckdb.connect()
    con.execute("CREATE SCHEMA retail")
    con.execute("CREATE TABLE retail.fct_sales AS SELECT * FROM (VALUES "
                "('b', 2.0), (NULL, 5.0), ('a', 1.0), ('c', 4.0), ('a', 3.0)) v(channel, a)")
    q = "SELECT * FROM ({}) s ORDER BY channel NULLS FIRST"
    assert con.execute(q.format(tsql)).fetchall() == con.execute(
        q.format(compiled("duckdb"))).fetchall()


@pytest.mark.parametrize("dialect,cut", [("tsql", "OFFSET 0 ROWS FETCH NEXT 2 ROWS ONLY"),
                                         ("postgres", "LIMIT 2")])
def test_a_top_n_keeps_its_rows_in_the_dialect_s_own_form(dialect, cut):
    r = B.compile_unit(_unit(group_by=["channel"], measures=[_sum_a()], top_n=2), TABLE,
                       dialect, columns=COLS)
    assert r.sql and cut in r.sql, (r.reason, r.sql)
    assert "LIMIT" not in r.sql if dialect == "tsql" else True
    _parses(r.sql, dialect)


def test_a_top_n_set_member_keeps_empty_values_last_without_nulls_last():
    r = _compile(_calc("SUM(IIF(TOPN_SET_MEMBER([channel], 2, 'desc', SUM([a])), [b], 0))",
                       agg="custom"), "tsql")
    assert r.sql, r.reason
    assert "NULLS" not in r.sql and "OFFSET 0 ROWS FETCH NEXT 2 ROWS ONLY" in r.sql
    _parses(r.sql, "tsql")


Tests = pytest.cases(globals())
