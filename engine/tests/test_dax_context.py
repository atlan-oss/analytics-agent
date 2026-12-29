"""DAX filter-context combinations, checked on rows: the compiler's SQL, run on DuckDB over
the synthetic star of `test_dax_semantics`, against the number DAX gives (each rule was seen
live with executeQueries before it was written down).

* time intelligence: a date set inside another date set's CALCULATE (the last year's year to
  date), two date sets in one CALCULATE (intersected), DATESINPERIOD from a literal date, a
  date set inside an ALL, and under a Top N filter;
* ALLSELECTED beside ALL in one CALCULATE, ALLSELECTED and ALL under a Top N filter, "show
  items with no data" beside a Top N filter;
* a comparison with BLANK() by <, >, <=, >=; ERROR() inside IFERROR / ISERROR;
* a never-blank measure whose value on an empty row is a total over ALL, or an ALLEXCEPT
  that removes a dimension's filter;
* a context statement beside a filter on a measure.

Every name and value here is synthetic.
"""
from __future__ import annotations

import plain_pytest as pytest

import datetime as dt


import test_dax_semantics as S
from metrics_agent import sockets
from metrics_agent.plugs.readers import bicompile as B

con = S.con
FACTS, FACT, CUST, DATE = S.FACTS, S.FACT, S.CUST, S.DATE
_compile, _unit, _run, _sum = S._compile, S._unit, S._run, S._sum
_ctx_dates, _sales_between, _shifted = S._ctx_dates, S._sales_between, S._shifted
EXTRA = {"ytd": "CALCULATE ( [Sales], DATESYTD ( dim_date[date_key] ) )",
         "ly": "CALCULATE ( [Sales], SAMEPERIODLASTYEAR ( dim_date[date_key] ) )"}


def _top(col, n, by="[Sales]", table=None):
    """A Power BI Top N filter as the reader writes it: the members a ranking keeps."""
    return {"column": col, **({"table": table} if table else {}), "op": "top_n",
            "stage": "dimension",
            "value": {"n": n, "by": by, "direction": "desc", "ties": True,
                      "population": "filtered", "empty_members": "excluded"}}


def _top_members(rows, col, n):
    tot: dict = {}
    for x in rows:
        if x["amount"] is not None:
            tot[x[col]] = tot.get(x[col], 0) + float(x["amount"])
    ranked = sorted(tot.items(), key=lambda kv: -kv[1])
    cut = ranked[n - 1][1] if len(ranked) >= n else None
    return {k for k, v in ranked if cut is None or v >= cut}


# ------------------------------------------------------------------ time intelligence
def test_a_date_set_inside_another_reads_the_dates_the_outer_one_leaves(con):
    """Seen live: CALCULATE([YTD], SAMEPERIODLASTYEAR(d)) and TOTALYTD([LY], d) of March 2025
    are both January to March 2024; past the fact's last month the shifted year to date
    keeps growing."""
    r = _compile(S._ti_unit([("lyytd", "CALCULATE ( [YTD], SAMEPERIODLASTYEAR ( "
                                       "dim_date[date_key] ) )"),
                             ("ytdly", "TOTALYTD ( [LY], dim_date[date_key] )")]), EXTRA)
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert "engine.dax_date_set_chain" in r.rules_used
    got = _run(con, r, 2)
    for (y, m) in [(2024, 3), (2025, 2), (2025, 6), (2025, 11)]:
        last = max(_shifted(_ctx_dates(y, m), -12))
        want = _sales_between(dt.date(y - 1, 1, 1), last)
        assert got.get((y, m)) == pytest.approx((want, want)), (y, m)


def test_two_date_sets_in_one_calculate_are_intersected(con):
    """Seen live: DATESYTD beside DATESINPERIOD(-2 months) of March is February and March;
    of January it is January."""
    r = _compile(S._ti_unit([("two", "CALCULATE ( [Sales], DATESYTD ( dim_date[date_key] ), "
                                     "DATESINPERIOD ( dim_date[date_key], MAX ( "
                                     "dim_date[date_key] ), -2, MONTH ) )")]))
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert "engine.dax_date_sets_intersected" in r.rules_used
    got = _run(con, r, 2)
    for (y, m) in [(2024, 3), (2025, 1), (2024, 12)]:
        hi = max(_ctx_dates(y, m))
        lo = max(dt.date(y, 1, 1), dt.date(y, m, 1) if m == 1 else
                 dt.date(y, m - 1, 1))
        assert got.get((y, m)) == pytest.approx((_sales_between(lo, hi),)), (y, m)


def test_datesinperiod_from_a_literal_date_is_the_same_dates_on_every_row(con):
    r = _compile(S._ti_unit([("lit", "CALCULATE ( [Sales], DATESINPERIOD ( dim_date[date_key], "
                                     "DATE ( 2025, 3, 31 ), -3, MONTH ) )"),
                             ("s", "[Sales]")], ("year",)))
    assert r.coverage == sockets.TRANSLATED, r.reason
    got = _run(con, r, 1)
    want = _sales_between(dt.date(2025, 1, 1), dt.date(2025, 3, 31))
    # Every year of the date table, and its blank year (the inactive ship date's empty keys
    # make one; seen live, that row shows the same value).
    assert {k: v[0] for k, v in got.items()} == {
        (y,): pytest.approx(want) for y in (2022, 2023, 2024, 2025, None)}


def test_a_date_set_inside_an_all_of_a_grouped_column(con):
    """Seen live: CALCULATE([YTD], ALL(channel)) by year and channel is the year to date of
    every channel, on each channel's row, the visual's channel filter taken off too."""
    unit = _unit([("a", "CALCULATE ( [YTD], ALL ( fact_sales[channel] ) )"),
                  ("b", "CALCULATE ( [Sales], DATESYTD ( dim_date[date_key] ), ALL ( "
                        "fact_sales[channel] ) )"),
                  ("own", "[YTD]")], ["year", "channel"], [DATE, FACT],
                 filters=[{"column": "channel", "op": "in", "value": ["ONLINE", "STORE"],
                           "stage": "dimension"}])
    r = _compile(unit, EXTRA)
    assert r.coverage == sockets.TRANSLATED, r.reason
    got = _run(con, r, 2)
    for y in (2023, 2024, 2025):
        every = _sales_between(dt.date(y, 1, 1), dt.date(y, 12, 31))
        for ch in ("ONLINE", "STORE"):
            mine = _sales_between(dt.date(y, 1, 1), dt.date(y, 12, 31),
                                  [x for x in FACTS if x["channel"] == ch])
            assert got[(y, ch)] == pytest.approx((every, every, mine)), (y, ch)
    assert {ch for _y, ch in got} == {"ONLINE", "STORE"}


def test_time_intelligence_under_a_top_n_filter(con):
    """The Top N keeps the channels a ranking by [Sales] keeps within the visual's filters;
    the year to date is read for those channels' rows."""
    unit = _unit([("v", "[YTD]")], ["channel"], top_n=2, sort="[Sales] DESC",
                 filters=[_top("channel", 2)])
    r = _compile(unit, EXTRA)
    assert r.coverage == sockets.TRANSLATED, r.reason
    got = _run(con, r, 1)
    keep = _top_members(FACTS, "channel", 2)
    assert {k[0] for k in got} == keep
    for ch in keep:
        want = _sales_between(dt.date(2025, 1, 1), dt.date(2025, 12, 31),
                              [x for x in FACTS if x["channel"] == ch])
        assert got[(ch,)] == pytest.approx((want,))


# ------------------------------------------------------------------ ALLSELECTED, Top N
def test_allselected_beside_all_keeps_its_own_columns_filters(con):
    """Seen live: CALCULATE(m, ALLSELECTED(status), ALL(channel)) on a visual by channel and
    status keeps the status filter and drops the channel one; ALLSELECTED(channel) beside
    REMOVEFILTERS(status) the other way round."""
    flt = [{"column": "channel", "op": "in", "value": ["ONLINE", "STORE"],
            "stage": "dimension"},
           {"column": "status", "op": "in", "value": ["Returned"], "stage": "dimension"}]
    r = _compile(_unit([("a", "CALCULATE ( [Sales], ALLSELECTED ( ), ALL ( "
                              "fact_sales[channel] ) )"),
                        ("b", "CALCULATE ( [Sales], ALLSELECTED ( fact_sales[status] ), ALL ( "
                              "fact_sales[channel] ) )"),
                        ("c", "CALCULATE ( [Sales], ALLSELECTED ( fact_sales[channel] ), "
                              "REMOVEFILTERS ( fact_sales[status] ) )")],
                       ["channel", "status"], filters=flt))
    assert r.coverage == sockets.TRANSLATED, r.reason
    got = _run(con, r, 2)
    returned = _sum([x for x in FACTS if x["status"] == "Returned"])
    two = _sum([x for x in FACTS if x["channel"] in ("ONLINE", "STORE")])
    assert got and all(v == pytest.approx((returned, returned, two)) for v in got.values())


def test_allselected_and_all_under_a_top_n_filter(con):
    """Seen live: under a Top 3 filter, ALLSELECTED is the sum of the three shown; ALL of
    another filtered column reads the same three members' rows without that filter; ALL of
    the Top N's own column takes the Top N off."""
    flt = [{"column": "status", "op": "in", "value": ["Returned"], "stage": "dimension"},
           _top("channel", 2)]
    r = _compile(_unit([("s", "[Sales]"),
                        ("sel", "CALCULATE ( [Sales], ALLSELECTED ( fact_sales[channel] ) )"),
                        ("st", "CALCULATE ( [Sales], ALL ( fact_sales[status] ) )"),
                        ("dc", "CALCULATE ( DISTINCTCOUNT ( fact_sales[order_id] ), ALL ( "
                               "fact_sales[status] ) )"),
                        ("ch", "CALCULATE ( [Sales], ALL ( fact_sales[channel] ) )")],
                       ["channel"], top_n=2, sort="[Sales] DESC", filters=flt))
    assert r.coverage == sockets.TRANSLATED, r.reason
    got = _run(con, r, 1)
    ret = [x for x in FACTS if x["status"] == "Returned"]
    keep = _top_members(ret, "channel", 2)
    assert {k[0] for k in got} == keep
    shown = _sum([x for x in ret if x["channel"] in keep])
    for ch in keep:
        mine = [x for x in FACTS if x["channel"] == ch]
        assert got[(ch,)] == pytest.approx((_sum([x for x in ret if x["channel"] == ch]),
                                            shown, _sum(mine),
                                            len({x["order_id"] for x in mine}), _sum(ret)))


def test_show_items_with_no_data_beside_a_top_n_filter(con):
    """The members of the Top N's column are the ones it keeps; the other grouping
    column's members are every member of its table."""
    r = _compile(_unit([("s", "[Sales]")], ["channel", "region"], [FACT, CUST], top_n=2,
                       blank_rows="shown", filters=[_top("channel", 2)]))
    assert r.coverage == sockets.TRANSLATED, r.reason
    got = _run(con, r, 2)
    keep = _top_members(FACTS, "channel", 2)
    regions = set(S.REGION.values()) | {None}
    assert set(got) == {(ch, reg) for ch in keep for reg in regions}


# ------------------------------------------------------------------ BLANK() and ERROR()
def test_an_ordering_comparison_with_blank_reads_the_blank_as_the_other_side_s_zero(con):
    """Seen live: BLANK() > 0 FALSE, BLANK() >= 0 TRUE, -1 < BLANK() TRUE, BLANK() <= BLANK()
    TRUE, BLANK() < BLANK() FALSE."""
    r = _compile(_unit([("gt", "IF ( [Kept Returns] > BLANK (), 1, 0 )"),
                        ("ge", "IF ( [Kept Returns] >= BLANK (), 1, 0 )"),
                        ("lt", "IF ( 0 - [Sales] < BLANK (), 1, 0 )"),
                        ("bb", "IF ( BLANK () <= BLANK (), 1, 0 )"),
                        ("bl", "IF ( BLANK () < BLANK (), 1, 0 )")], ["status"]))
    assert r.coverage == sockets.TRANSLATED, r.reason
    got = _run(con, r, 1)
    assert got[("Complete",)] == (0, 1, 1, 1, 0)
    assert got[("Returned",)] == (1, 1, 1, 1, 0)


def test_a_comparison_with_blank_of_an_unknown_type_stays_refused_by_name():
    """A column the model declares no type for: a blank is 0, "" or FALSE by that type. A
    date column's blank is the zero date (tests/test_dax_composites.py)."""
    r = _compile(_unit([("x", "IF ( MAX ( fact_sales[qty] ) > BLANK (), 1, 0 )")]))
    assert not r.sql and "other side's type is not known" in r.reason


def test_error_inside_iferror_is_caught_only_where_it_is_reached(con):
    """Seen live: IFERROR(IF(1 > 0, ERROR("e"), 5), -1) is -1, IFERROR(IF(1 < 0, ERROR("e"),
    5), -1) is 5, ISERROR(ERROR("q")) is TRUE."""
    r = _compile(_unit([("x", "IFERROR ( IF ( [Kept Returns] > 0, ERROR ( \"big\" ), 5 ), -1 )"),
                        ("y", "IF ( ISERROR ( ERROR ( \"q\" ) ), 1, 0 )"),
                        ("z", "IFERROR ( IF ( [Sales] < 0, SQRT ( 0 - [Sales] ), 2 ), -3 )")],
                       ["status"]))
    assert r.coverage == sockets.TRANSLATED, r.reason
    got = _run(con, r, 1)
    assert got[("Returned",)] == (-1, 1, 2)
    assert got[("Complete",)] == (5, 1, 2)


def test_error_outside_iferror_is_refused_by_name():
    r = _compile(_unit([("x", "IF ( [Sales] > 0, ERROR ( \"no\" ), 1 )")]))
    assert not r.sql and "outside IFERROR" in r.reason


# ------------------------------------------------------------------ never blank, wider context
def test_a_total_over_all_lists_every_member_with_the_total(con):
    """Seen live: CALCULATE([Sales], ALL(Sales)) by customer under a fact filter lists every
    customer (and the blank one) with the grand total; ALL(Customer) the total under the
    fact's filters."""
    few = [{"column": "order_id", "op": "in", "value": [1, 2, 3], "stage": "dimension"}]
    r = _compile(_unit([("s", "[Sales]"), ("t", "CALCULATE ( [Sales], ALL ( fact_sales ) )"),
                        ("c", "CALCULATE ( [Sales], ALL ( dim_customer ) )")],
                       ["region"], [CUST], filters=few))
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert "engine.value_on_empty_rows_wider" in r.rules_used
    got = _run(con, r, 1)
    rows = [x for x in FACTS if x["order_id"] in (1, 2, 3)]
    assert set(got) == {(reg,) for reg in set(S.REGION.values()) | {None}}
    for (reg,), (s, t, c) in got.items():
        mine = [x for x in rows if S.REGION.get(x["customer_key"]) == reg]
        assert (s, t, c) == (pytest.approx(_sum(mine)) if _sum(mine) is not None else None,
                             pytest.approx(_sum(FACTS)), pytest.approx(_sum(rows)))


def test_an_allexcept_that_removes_a_dimension_filter(con):
    """ALLEXCEPT(fact, channel) under a region filter: each channel's total over every row,
    on every channel and status the visual lists."""
    r = _compile(_unit([("ex", "CALCULATE ( [Sales], ALLEXCEPT ( fact_sales, "
                               "fact_sales[channel] ) )")],
                       ["channel", "status"],
                       filters=[{"column": "region", "table": CUST, "op": "in",
                                 "value": ["South"], "stage": "dimension"}]))
    assert r.coverage == sockets.TRANSLATED, r.reason
    got = _run(con, r, 2)
    south = [x for x in FACTS if S.REGION.get(x["customer_key"]) == "South"]
    assert set(got) == {(x["channel"], x["status"]) for x in south}
    for (ch, _st), (ex,) in got.items():
        assert ex == pytest.approx(_sum([x for x in FACTS if x["channel"] == ch]))


# ------------------------------------------------------------------ beside a measure filter
def test_a_wider_context_beside_a_filter_on_a_measure(con):
    """Seen live (the visual's value filter is a filter table on its grouping columns):
    ALLSELECTED() is the sum of the rows kept; ALL(channel) reads every channel's rows of the
    row's status, the ones the filter leaves out too."""
    flt = [{"column": "Sales", "measure": "Sales", "op": "gt", "value": 4600,
            "stage": "measure"}]
    r = _compile(_unit([("s", "[Sales]"),
                        ("sel", "CALCULATE ( [Sales], ALLSELECTED ( ) )"),
                        ("allch", "CALCULATE ( [Sales], ALL ( fact_sales[channel] ) )"),
                        ("dc", "CALCULATE ( DISTINCTCOUNT ( fact_sales[order_id] ), ALL ( "
                               "fact_sales[channel] ) )"),
                        ("dcsel", "CALCULATE ( DISTINCTCOUNT ( fact_sales[order_id] ), "
                                  "ALLSELECTED ( ) )")],
                       ["channel", "status"], filters=flt))
    assert r.coverage == sockets.TRANSLATED, r.reason
    got = _run(con, r, 2)
    cells = {}
    for x in FACTS:
        cells.setdefault((x["channel"], x["status"]), []).append(x)
    kept = {k for k, rows in cells.items() if (_sum(rows) or 0) > 4600}
    assert 0 < len(kept) < len(cells)
    assert set(got) == kept
    kept_rows = [x for k in kept for x in cells[k]]
    for (ch, st), vals in got.items():
        status = [x for x in FACTS if x["status"] == st]
        assert vals == pytest.approx((_sum(cells[(ch, st)]), _sum(kept_rows), _sum(status),
                                      len({x["order_id"] for x in status}),
                                      len({x["order_id"] for x in kept_rows}))), (ch, st)


# ------------------------------------------------------------------ columns of one table
def test_a_table_s_blank_member_from_another_many_side_a_chain_or_an_inactive_key():
    """Seen live: a table of one table's columns lists its blank member when a SECOND table on
    its many side has an unknown key, through a chain (every product's category exists, a
    sale's product does not: the categories list a blank), and from an inactive
    relationship's empty keys; not when every key into it is known."""
    import duckdb  # noqa: PLC0415

    c = duckdb.connect()
    c.execute("CREATE SCHEMA ch")
    for ddl, rows in (
            ("ch.cat (cat_key INT, cat_name VARCHAR)", [(1, "Alpha"), (2, "Beta"), (3, "Gamma")]),
            ("ch.prod (prod_key INT, cat_key INT)", [(10, 1), (11, 1), (12, 2)]),
            ("ch.reg (reg_key INT, reg_name VARCHAR)", [(1, "Upper"), (2, "Lower")]),
            ("ch.sale (sale_id INT, prod_key INT, reg_key INT, ship INT)",
             [(1, 10, 1, 1), (2, 12, 2, None), (3, 99, 1, 2)]),
            ("ch.ret (ret_id INT, reg_key INT)", [(1, 1), (2, 7)]),
            ("ch.day (day_key INT, label VARCHAR)", [(1, "one"), (2, "two"), (3, "three")])):
        c.execute(f"CREATE TABLE {ddl}")
        c.executemany(f"INSERT INTO {ddl.split(' ')[0]} VALUES "
                      f"({', '.join('?' * len(rows[0]))})", rows)
    e = S._edge
    graph = [e("ch.sale", "prod_key", "ch.prod", "prod_key"),
             e("ch.prod", "cat_key", "ch.cat", "cat_key"),
             e("ch.sale", "reg_key", "ch.reg", "reg_key"),
             e("ch.ret", "reg_key", "ch.reg", "reg_key"),
             e("ch.sale", "sale_id", "ch.day", "day_key"),
             e("ch.sale", "ship", "ch.day", "day_key", is_active=False)]
    cols = {"ch.cat": {"cat_key", "cat_name"}, "ch.reg": {"reg_key", "reg_name"},
            "ch.day": {"day_key", "label"}}

    def rows(table, group_by):
        u = {"unit_id": "u", "group_by": group_by, "measures": [], "filters": [],
             "top_n": None, "join_graph": [], "warehouse_tables": [table],
             "distinct_rows": True}
        r = B.compile_unit(u, S.RULES, "duckdb", columns=cols, model_graph=graph)
        assert r.coverage == sockets.TRANSLATED, r.reason
        return set(c.execute(r.sql).fetchall())
    assert rows("ch.cat", ["cat_name"]) == {("Alpha",), ("Beta",), ("Gamma",), (None,)}
    assert rows("ch.reg", ["reg_name"]) == {("Upper",), ("Lower",), (None,)}
    assert rows("ch.day", ["label"]) == {("one",), ("two",), ("three",), (None,)}
    graph[:] = graph[:2] + graph[4:5]           # every key into the regions known now
    assert rows("ch.reg", ["reg_name"]) == {("Upper",), ("Lower",)}


def test_a_comparison_of_a_column_s_min_with_blank_reads_its_declared_type(con):
    """MIN of a text column against BLANK() compares with "" ("a" > BLANK() is TRUE live)."""
    r = _compile(_unit([("x", "IF ( MIN ( fact_sales[channel] ) > BLANK (), 1, 0 )")],
                       ["status"]))
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert all(v == (1,) for v in _run(con, r, 1).values())


def test_datesinperiod_back_from_the_last_date_of_the_measure_s_table(con):
    """Seen live: DATESINPERIOD(d, MAX(Sales[OrderDate]), -1, MONTH) by year and channel is
    the month up to the row's last sale (of that channel, in that year), dates before the
    year included."""
    r = _compile(_unit([("fa", "CALCULATE ( [Sales], DATESINPERIOD ( dim_date[date_key], MAX ( "
                               "fact_sales[order_date] ), -1, MONTH ) )")],
                       ["year", "channel"], [DATE, FACT]))
    assert r.coverage == sockets.TRANSLATED, r.reason
    got = _run(con, r, 2)
    for y in (2023, 2024, 2025):
        for ch in ("ONLINE", "STORE", None):
            mine = [x for x in FACTS if x["channel"] == ch]
            last = max(x["order_date"] for x in mine if x["order_date"].year == y)
            edge = S._month_end(S._add_months(last, -1)) if last == S._month_end(last) \
                else S._add_months(last, -1)
            want = _sales_between(edge + dt.timedelta(days=1), last, mine)
            assert got[(y, ch)] == pytest.approx((want,)), (y, ch)


def test_a_calculate_removing_grouping_inside_another_one(con):
    """CALCULATE(CALCULATE([Sales], ALL(status)), ALL(channel)) on a channel x status table
    removes both: the grand total on every row; with a channel filter ALL takes it off."""
    flt = [{"column": "channel", "op": "in", "value": ["ONLINE"], "stage": "dimension"}]
    r = _compile(_unit([("both", "CALCULATE ( [No Status], ALL ( fact_sales[channel] ) )"),
                        ("dc", "CALCULATE ( CALCULATE ( DISTINCTCOUNT ( fact_sales[order_id] ), "
                               "ALL ( fact_sales[status] ) ), ALL ( fact_sales[channel] ) )")],
                       ["channel", "status"], filters=flt),
                 {"no status": "CALCULATE ( [Sales], ALL ( fact_sales[status] ) )"})
    assert r.coverage == sockets.TRANSLATED, r.reason
    got = _run(con, r, 2)
    assert got and all(v == pytest.approx((_sum(FACTS), len({x["order_id"] for x in FACTS})))
                       for v in got.values())


def test_time_intelligence_under_a_top_n_filter_on_a_date_table_column(con):
    """A Top 3 months by [Sales]: the rows are those months; each row's year to date is read
    from the start of its year (the date set replaces the date table's filters, the Top N
    one too)."""
    r = _compile(_unit([("s", "[Sales]"), ("y", "[YTD]")], ["year", "month"], [DATE, DATE],
                       top_n=3, sort="[Sales] DESC", filters=[_top("month", 3, table=DATE)]),
                 EXTRA)
    assert r.coverage == sockets.TRANSLATED, r.reason
    got = _run(con, r, 2)
    by_month: dict = {}
    for x in FACTS:
        if x["amount"] is not None:
            by_month[x["order_date"].month] = by_month.get(x["order_date"].month, 0) + float(
                x["amount"])
    ranked = sorted(by_month.items(), key=lambda kv: -kv[1])
    keep = {m for m, v in ranked if v >= ranked[2][1]}
    assert {m for _y, m in got} == keep
    for (y, m), (s, ytd) in got.items():
        hi = max(_ctx_dates(y, m))
        assert ytd == pytest.approx(_sales_between(dt.date(y, 1, 1), hi)), (y, m)


def test_an_all_of_a_date_table_column_beside_time_intelligence(con):
    """CALCULATE([YTD], ALL(month)) on a year x month table: the year to date of the year's
    last date on each month's row; a month filter taken off too."""
    flt = [{"column": "month", "table": DATE, "op": "in", "value": [3], "stage": "dimension"}]
    r = _compile(_unit([("y", "CALCULATE ( [YTD], ALL ( dim_date[month] ) )"), ("s", "[Sales]")],
                       ["year", "month"], [DATE, DATE], filters=flt), EXTRA)
    assert r.coverage == sockets.TRANSLATED, r.reason
    got = _run(con, r, 2)
    assert {m for _y, m in got} == {3}
    for (y, _m), (ytd, s) in got.items():
        assert ytd == pytest.approx(_sales_between(dt.date(y, 1, 1), max(_ctx_dates(y)))), y
        assert s == pytest.approx(_sales_between(dt.date(y, 3, 1), dt.date(y, 3, 31)))


def test_calculate_over_the_members_a_measure_test_keeps(con):
    """CALCULATE([Sales], FILTER(VALUES(region), [Sales] > x)) per status: the sales of the
    regions (folded text, the blank one too) whose sales in that status pass."""
    r = _compile(_unit([("x", "CALCULATE ( [Sales], FILTER ( VALUES ( dim_customer[region] ), "
                              "[Sales] > 1000 ) )")], ["status"]))
    assert r.coverage == sockets.TRANSLATED, r.reason
    got = _run(con, r, 1)
    for st in ("Complete", "Returned"):
        per: dict = {}
        for x in FACTS:
            if x["status"] == st and x["amount"] is not None:
                k = S._key(S.REGION.get(x["customer_key"]))
                per[k] = per.get(k, 0) + float(x["amount"])
        want = sum(v for v in per.values() if v > 1000) or None
        assert got[(st,)] == pytest.approx((want,)), st


def test_datesinperiod_and_datesbetween_from_today_read_the_current_utc_date(con):
    """Seen live: TODAY() is UTCTODAY() in the service; DATESINPERIOD(d, TODAY(), -12, MONTH)
    is the year back from it."""
    r = _compile(_unit([("r", "CALCULATE ( [Sales], DATESINPERIOD ( dim_date[date_key], "
                              "TODAY (), -12, MONTH ) )"),
                        ("b", "CALCULATE ( [Sales], DATESBETWEEN ( dim_date[date_key], "
                              "DATE ( 2024, 1, 1 ), UTCTODAY () ) )")], ["channel"]))
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert "engine.dax_today" in r.rules_used and "current_timestamp" in r.sql
    today = con.execute("SELECT CAST(CAST(timezone('UTC', current_timestamp) AS TIMESTAMP) "
                        "AS DATE)").fetchone()[0]
    edge = (S._month_end(S._add_months(today, -12)) if today == S._month_end(today)
            else S._add_months(today, -12))
    lo = edge + dt.timedelta(days=1)
    for (ch,), (r12, b) in _run(con, r, 1).items():
        mine = [x for x in FACTS if x["channel"] == ch]
        assert r12 == pytest.approx(_sales_between(lo, today, mine)), ch
        assert b == pytest.approx(_sales_between(dt.date(2024, 1, 1), today, mine)), ch


def test_a_date_table_filter_beside_a_date_set_is_intersected_with_it(con):
    """Seen live: CALCULATE([Sales], DATESYTD(d), d[month] <= 6) is, from July on, the first
    half's sales."""
    r = _compile(S._ti_unit([("h1", "CALCULATE ( [Sales], DATESYTD ( dim_date[date_key] ), "
                                    "dim_date[month] <= 6 )")]))
    assert r.coverage == sockets.TRANSLATED, r.reason
    got = _run(con, r, 2)
    for (y, m) in [(2024, 3), (2024, 9), (2025, 6)]:
        hi = min(max(_ctx_dates(y, m)), dt.date(y, 6, 30))
        assert got[(y, m)] == pytest.approx((_sales_between(dt.date(y, 1, 1), hi),)), (y, m)


Tests = pytest.cases(globals())
