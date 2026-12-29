"""DAX forms compiled from their documented semantics and checked on rows (each proven live
first with executeQueries on a synthetic model):

* a member test that reads another table's aggregate (the new-customers pattern:
  `COUNTROWS(FILTER(VALUES(Sales[Customer]), CALCULATE(MIN(Sales[Date]), ALL(Date)) >=
  MIN(Date[Date])))`): that aggregate is the other table's in the row's context, and the
  members are only the ones the iterated table holds there;
* DATESBETWEEN(dates, BLANK(), MAX(dates)) (see test_dax_semantics);
* TREATAS(VALUES(Targets[c]), Sales[x]) where no relationship reaches Targets: the sales rows
  whose x is one of the values Targets holds in the row's context (a blank matches a blank),
  the visual's filter on x replaced; a table no relationship links filters nothing;
* calendars whose bounds the warehouse holds: CALENDAR(MIN(col), MAX(col)), CALENDAR of DATE
  parts of them, CALENDARAUTO([fiscal year end month]) over every date column of the model's
  warehouse tables (never a calculated table's);
* two calculation groups on one visual: the lower precedence's item applied to the measure,
  the higher's around it;
* TOPN as an iterator's table: the members ranked in the row's context (ties kept), every
  member of a dimension's column ranked when ascending (one with no rows is a BLANK, first).

Every name and value here is synthetic.
"""
from __future__ import annotations

import plain_pytest as pytest

from collections import defaultdict


import datetime as dt

import sqlglot

from metrics_agent.plugs.readers import bicompile as B
from metrics_agent.plugs.readers import daxtables as D
from test_dax_semantics import COLS, DATE, DEPT_OF_PRODUCT, FACT, FACTS, GRAPH, MEASURES, RULES, TABLE_OF, TYPES, _compile, _run, _unit, con


NEW = ("COUNTROWS ( FILTER ( VALUES ( fact_sales[customer_key] ), CALCULATE ( MIN ( "
       "fact_sales[order_date] ), ALL ( dim_date ) ) >= MIN ( dim_date[date_key] ) ) )")


def _year_starts(con):
    return dict(con.execute("SELECT year, MIN(date_key) FROM syn.dim_date GROUP BY year")
                .fetchall())


@pytest.mark.parametrize("channel", [None, "ONLINE"])
def test_new_customers_a_member_test_reading_the_date_table(con, channel):
    filters = ([{"column": "channel", "table": "syn.fact_sales", "op": "in",
                 "value": [channel]}] if channel else [])
    r = _compile(_unit([("new", NEW)], ["year"], [DATE], filters=filters))
    assert r.sql, r.reason
    # A year with no new customer is BLANK (the visual leaves that row out).
    got = {k: v for k, v in _run(con, r, 1).items() if v != (None,)}
    rows = [x for x in FACTS if channel is None or x["channel"] == channel]
    first: dict = {}
    for x in rows:
        k = x["customer_key"]
        first[k] = min(first.get(k, x["order_date"]), x["order_date"])
    starts = _year_starts(con)
    buyers = defaultdict(set)
    for x in rows:
        buyers[x["order_date"].year].add(x["customer_key"])
    want = {}
    for y, ks in buyers.items():
        n = sum(1 for k in ks if first[k] >= starts[y])
        if n:
            want[(y,)] = (n,)
    assert got == want
    # Customers who bought in a year but first bought earlier are not new there.
    assert any(len(buyers[y]) > want.get((y,), (0,))[0] for y in buyers)


TGT = "syn.channel_targets"
TARGETS = [("ONLINE", 2024, 100), ("STORE", 2024, 200), ("ONLINE", 2025, 150),
           ("KIOSK", 2025, 5), (None, 2025, 1)]
ON_TARGETS = ("CALCULATE ( [Sales], TREATAS ( VALUES ( channel_targets[channel] ), "
              "fact_sales[channel] ) )")
CUSTOMERS = ("CALCULATE ( DISTINCTCOUNT ( fact_sales[customer_key] ), TREATAS ( VALUES ( "
             "channel_targets[channel] ), fact_sales[channel] ) )")


@pytest.fixture(scope="module")
def tcon(con):
    con.execute(f"CREATE TABLE IF NOT EXISTS {TGT} (channel VARCHAR, target_year INT, "
                "target INT)")
    if not con.execute(f"SELECT COUNT(*) FROM {TGT}").fetchone()[0]:
        con.executemany(f"INSERT INTO {TGT} VALUES (?, ?, ?)", TARGETS)
    return con


def _tcompile(unit):
    r = B.compile_unit(unit, RULES, "duckdb", columns={**COLS, TGT: {"channel", "target_year",
                                                                     "target"}},
                       measures={**MEASURES, "target": "SUM ( channel_targets[target] )"},
                       table_of={**TABLE_OF, "channel_targets": TGT}, types=TYPES,
                       model_graph=GRAPH)
    if r.sql:
        sqlglot.parse_one(r.sql, read="duckdb")
    return r


def _sales(rows):
    return float(sum(x["amount"] or 0 for x in rows)) or None


def _channels(year=None):
    return {c for c, y, _t in TARGETS if year is None or y == year}


def test_treatas_of_a_target_table_grouped_by_its_column(tcon):
    r = _tcompile(_unit([("t", "[Target]"), ("s", ON_TARGETS), ("c", CUSTOMERS)],
                        ["target_year"], [TGT], tables=[TGT, FACT]))
    assert "engine.dax_treatas_table" in r.rules_used, r.reason
    got = _run(tcon, r, 1)
    for y in (2024, 2025):
        rows = [x for x in FACTS if x["channel"] in _channels(y)]
        want = (sum(t for _c, yy, t in TARGETS if yy == y), _sales(rows),
                len({x["customer_key"] for x in rows}))
        assert got[(y,)] == pytest.approx(want), y


def test_treatas_filters_by_the_target_table_s_own_filters_only(tcon):
    """A filter on the target table narrows its values; one on the fact's channel is
    replaced by them; one on another fact column applies to the sales, not the target."""
    flt = [{"column": "target_year", "table": TGT, "op": "in", "value": [2024]},
           {"column": "channel", "table": FACT, "op": "in", "value": ["ONLINE"]},
           {"column": "status", "table": FACT, "op": "in", "value": ["Complete"]}]
    r = _tcompile(_unit([("s", ON_TARGETS), ("t", "[Target]")], filters=flt,
                        tables=[FACT, TGT]))
    got = _run(tcon, r, 0)
    rows = [x for x in FACTS if x["channel"] in _channels(2024) and x["status"] == "Complete"]
    assert got[()] == pytest.approx((_sales(rows), 300))


def test_treatas_beside_a_grouping_on_the_replaced_column(tcon):
    """Grouped by the fact's channel: every channel shows the value of the target channels'
    sales (TREATAS replaces the row's channel)."""
    r = _tcompile(_unit([("plain", "[Sales]"), ("s", ON_TARGETS)], ["channel"], [FACT]))
    got = _run(tcon, r, 1)
    every = _sales([x for x in FACTS if x["channel"] in _channels()])
    by = {}
    for x in FACTS:
        by.setdefault(x["channel"], []).append(x)
    assert got == {(ch,): (pytest.approx(_sales(v)), pytest.approx(every))
                   for ch, v in by.items()}


def test_a_blank_target_channel_matches_the_blank_sales_channel(tcon):
    r = _tcompile(_unit([("s", ON_TARGETS)], ["channel"], [TGT], tables=[FACT, TGT]))
    got = _run(tcon, r, 1)
    assert got[(None,)] == pytest.approx((_sales([x for x in FACTS if x["channel"] is None]),))
    assert (("KIOSK",) not in got) or got[("KIOSK",)] == (None,)


def test_two_treatas_of_one_table_are_named():
    r = _tcompile(_unit([("y", "CALCULATE ( [Sales], TREATAS ( VALUES ( channel_targets[channel] "
                               "), fact_sales[channel] ), TREATAS ( VALUES ( channel_targets["
                               "target_year] ), dim_date[year] ) )")], ["target_year"], [TGT],
                        tables=[FACT, TGT]))
    assert not r.sql and "two TREATAS of one table" in r.reason


CAL_TABLES = {
    "fact_sales": {"name": "syn.fact_sales", "logical_name": "fact_sales",
                   "columns": [{"name": "order_date", "data_type": "dateTime"},
                               {"name": "ship_date", "data_type": "dateTime"},
                               {"name": "amount", "data_type": "decimal"}]},
    "dim_date": {"name": "syn.dim_date", "logical_name": "dim_date",
                 "columns": [{"name": "date_key", "data_type": "dateTime"},
                             {"name": "next_day", "data_type": "dateTime",
                              "is_calculated": True}]},
    "othercal": {"name": "calculated.dax.othercal__calculated", "logical_name": "othercal",
                 "columns": [{"name": "Date", "data_type": "dateTime"}]}}


def _days(con, dax):
    sql, cols, reads = D.table_statement(dax, "duckdb", CAL_TABLES)
    assert cols == ["Date"]
    rows = [r[0] for r in con.execute(sql).fetchall()]
    return rows, reads


def _bounds(con):
    lo, hi = con.execute("SELECT LEAST(MIN(f.order_date), MIN(f.ship_date), (SELECT MIN(date_key)"
                         " FROM syn.dim_date)), GREATEST(MAX(f.order_date), MAX(f.ship_date), "
                         "(SELECT MAX(date_key) FROM syn.dim_date)) FROM syn.fact_sales f"
                         ).fetchone()
    return lo, hi


def test_calendar_between_the_first_and_last_date_of_a_column(con):
    rows, reads = _days(con, "CALENDAR ( MIN ( fact_sales[order_date] ), "
                             "MAX ( fact_sales[order_date] ) )")
    lo = min(x["order_date"] for x in FACTS)
    hi = max(x["order_date"] for x in FACTS)
    assert rows == [lo + dt.timedelta(days=i) for i in range((hi - lo).days + 1)]
    assert reads == ["syn.fact_sales"]


def test_calendar_of_whole_years_from_date_parts(con):
    rows, _ = _days(con, "CALENDAR ( DATE ( YEAR ( MIN ( fact_sales[order_date] ) ), 1, 1 ), "
                         "DATE ( YEAR ( MAX ( fact_sales[order_date] ) ), 12, 31 ) )")
    lo = min(x["order_date"] for x in FACTS)
    hi = max(x["order_date"] for x in FACTS)
    assert rows[0] == dt.date(lo.year, 1, 1) and rows[-1] == dt.date(hi.year, 12, 31)
    assert len(rows) == (rows[-1] - rows[0]).days + 1


@pytest.mark.parametrize("arg,start_month", [("", 1), ("6", 7), ("3", 4)])
def test_calendarauto_spans_the_fiscal_years_of_every_date_column(con, arg, start_month):
    rows, reads = _days(con, f"CALENDARAUTO ( {arg} )")
    lo, hi = _bounds(con)
    first = dt.date(lo.year if lo.month >= start_month else lo.year - 1, start_month, 1)
    end_y = hi.year if hi.month >= start_month else hi.year - 1
    last = (dt.date(end_y + 1, start_month, 1) if start_month > 1
            else dt.date(end_y + 1, 1, 1)) - dt.timedelta(days=1)
    assert rows[0] == first and rows[-1] == last
    assert len(rows) == (last - first).days + 1
    # A calculated table's dates and a calculated column's are not read.
    assert sorted(reads) == ["syn.dim_date", "syn.fact_sales"]


@pytest.mark.parametrize("dialect", ["snowflake", "postgres", "bigquery", "databricks", "tsql",
                                     "redshift"])
def test_a_calendar_between_read_bounds_has_a_form_in_every_target_dialect(dialect):
    for dax in ("CALENDAR ( MIN ( fact_sales[order_date] ), MAX ( fact_sales[order_date] ) )",
                "CALENDARAUTO ( 6 )"):
        sql, _c, _r = D.table_statement(dax, dialect, CAL_TABLES)
        sqlglot.parse_one(sql, read=dialect)


TIME = {"column": "time calculation", "precedence": 20, "items": [
    {"name": "Current", "expression": "SELECTEDMEASURE ( )"},
    {"name": "PY", "expression": "CALCULATE ( SELECTEDMEASURE ( ), SAMEPERIODLASTYEAR ( "
                                 "dim_date[date_key] ) )"}]}
SCALE = {"column": "scale calculation", "precedence": 10, "items": [
    {"name": "Plain", "expression": "SELECTEDMEASURE ( )"},
    {"name": "Per Order", "expression": "DIVIDE ( SELECTEDMEASURE ( ), DISTINCTCOUNT ( "
                                        "fact_sales[order_id] ) )", "format_string": '"0.00"'}]}


def _with_groups(unit, groups):
    def again(u):
        r = B._calculation_items(u, groups, again, RULES, "duckdb")
        return r if r is not None else _compile(u)
    return again(unit)


@pytest.mark.parametrize("swap", [False, True])
def test_two_calculation_groups_apply_by_precedence(con, swap):
    groups = {"time calc": TIME, "scale": SCALE}
    if swap:
        # The other way round: Per Order (now of higher precedence) is applied around PY.
        groups = {"time calc": {**TIME, "precedence": 10}, "scale": {**SCALE, "precedence": 20}}
    u = _unit([("s", "[Sales]")], ["year", "time calculation", "scale calculation"],
              [DATE, "time calc", "scale"])
    r = _with_groups(u, groups)
    assert r.sql, r.reason
    got = _run(con, r, 3)
    by = defaultdict(list)
    for x in FACTS:
        by[x["order_date"].year].append(x)

    def sales(y):
        return _sales(by.get(y, []))

    def orders(y):
        return len({x["order_id"] for x in by.get(y, [])}) or None
    for y in sorted(by):
        if y - 1 not in by:
            continue
        want = (sales(y - 1) / orders(y - 1)) if not swap else (sales(y - 1) / orders(y))
        assert got[(y, "PY", "Per Order")] == (pytest.approx(want),), y
        assert got[(y, "Current", "Plain")] == (pytest.approx(sales(y)),)
    assert any("format strings are not applied" in g and "Per Order" in g for g in r.gotchas)


def test_two_calculation_groups_of_one_precedence_are_named(con):
    groups = {"time calc": {**TIME, "precedence": 5}, "scale": {**SCALE, "precedence": 5}}
    u = _unit([("s", "[Sales]")], ["year", "time calculation", "scale calculation"],
              [DATE, "time calc", "scale"])
    r = _with_groups(u, groups)
    assert not r.sql and "same precedence" in r.reason


def _ranked(values: dict, n: int, desc: bool = True) -> list:
    """TOPN's members: every member whose rank (ties sharing it, a BLANK as zero) is n or
    better."""
    key = {k: (v or 0) for k, v in values.items()}
    out = []
    for k, v in key.items():
        better = sum(1 for w in key.values() if (w > v if desc else w < v))
        if better < n:
            out.append(k)
    return out


def test_topn_as_an_iterator_s_table(con):
    r = _compile(_unit([("top", "SUMX ( TOPN ( 2, VALUES ( fact_sales[customer_key] ), "
                                "[Sales] ), [Sales] )"),
                        ("low", "SUMX ( TOPN ( 1, VALUES ( dim_category[department] ), "
                                "[Sales], ASC ), [Sales] )")], ["channel"], [FACT]))
    assert r.sql, r.reason
    got = _run(con, r, 1)
    depts = [d for (d,) in con.execute("SELECT DISTINCT department FROM syn.dim_category")
             .fetchall()]
    for ch in {x["channel"] for x in FACTS}:
        rows = [x for x in FACTS if x["channel"] == ch]
        by = defaultdict(list)
        for x in rows:
            by[x["customer_key"]].append(x)
        sales = {k: _sales(v) for k, v in by.items()}
        top = sum(sales[k] or 0 for k in _ranked(sales, 2)) or None
        dsales = {d: _sales([x for x in rows if DEPT_OF_PRODUCT.get(x["product_key"]) == d])
                  for d in depts}
        if any(DEPT_OF_PRODUCT.get(x["product_key"]) is None for x in rows):
            dsales[None] = _sales([x for x in rows
                                   if DEPT_OF_PRODUCT.get(x["product_key"]) is None])
        low = sum(dsales[k] or 0 for k in _ranked(dsales, 1, desc=False)) or None
        assert got[(ch,)] == (pytest.approx(top), pytest.approx(low)), ch


def test_a_non_additive_expression_over_the_members_that_pass(con):
    test = "FILTER ( VALUES ( fact_sales[customer_key] ), [Sales] > 300 )"
    r = _compile(_unit([("n", f"CALCULATE ( DISTINCTCOUNT ( fact_sales[customer_key] ), {test} )"),
                        ("hi", f"CALCULATE ( MAX ( fact_sales[amount] ), {test} )"),
                        ("lo", f"CALCULATE ( MIN ( fact_sales[amount] ), {test} )")],
                       ["channel"], [FACT]))
    assert r.sql, r.reason
    got = _run(con, r, 1)
    for ch in {x["channel"] for x in FACTS}:
        by = defaultdict(list)
        for x in FACTS:
            if x["channel"] == ch:
                by[x["customer_key"]].append(x)
        keep = [k for k, v in by.items() if (_sales(v) or 0) > 300]
        amounts = [float(x["amount"]) for k in keep for x in by[k] if x["amount"] is not None]
        want = (len(keep) or None, max(amounts) if amounts else None,
                min(amounts) if amounts else None)
        assert got.get((ch,), (None, None, None)) == pytest.approx(want), ch


Tests = pytest.cases(globals())
