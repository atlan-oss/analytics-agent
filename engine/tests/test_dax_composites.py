"""DAX forms that compile only as statements of their own, used inside other expressions or
with their optional arguments, checked on rows (each seen live first, executeQueries):

* RANKX / a member iterator inside IF, DIVIDE or another measure: each part its own measure,
  the expression computed over the parts' values per row with DAX's blank rules;
* RANKX over ALL(table): the row's value among every row of the table, each filter and
  grouping on the table removed;
* OFFSET / INDEX / WINDOW with PARTITIONBY (the window moves inside each partition; a row
  grouped by the partition only is the union within it) and the blanks argument;
* ISCROSSFILTERED; a card of a constant (one value, never one per row); a constant variable
  in a CALCULATE filter; a constant measure inside a row iterator.

Every name and value here is synthetic.
"""
from __future__ import annotations

import plain_pytest as pytest

from collections import defaultdict


from test_dax_semantics import (FACTS, REGION, _compile, _key, _run, _sum, _unit,  # noqa: F401
                                con)


def _sales_by(key):
    out = defaultdict(list)
    for x in FACTS:
        out[key(x)].append(x)
    return {k: _sum(v) for k, v in out.items()}


def _rank(value, others):
    return 1 + sum(1 for o in others if (o or 0) > (value or 0))


def test_rankx_inside_if_and_divide(con):
    r = _compile(_unit([("r", "IF ( ISBLANK ( [Sales] ), BLANK (), RANKX ( ALL ( "
                              "fact_sales[channel] ), [Sales] ) )"),
                        ("h", "DIVIDE ( RANKX ( ALL ( fact_sales[channel] ), [Sales] ), 4 )")],
                       ["channel"]))
    assert "engine.dax_composite_measure" in r.rules_used
    got = _run(con, r, 1)
    by = _sales_by(lambda x: x["channel"])
    for ch, s in by.items():
        assert got[(ch,)] == (pytest.approx(_rank(s, by.values())),
                              pytest.approx(_rank(s, by.values()) / 4))


def test_a_measure_naming_a_rank_measure_inside_an_expression(con):
    r = _compile(_unit([("big", "IF ( [Sales] > 0, [Channel Rank] )")], ["channel"]),
                 {"channel rank": "RANKX ( ALL ( fact_sales[channel] ), [Sales] )"})
    got = _run(con, r, 1)
    by = _sales_by(lambda x: x["channel"])
    assert got == {(ch,): (pytest.approx(_rank(s, by.values())),) for ch, s in by.items()}


def test_a_member_iterator_inside_divide(con):
    r = _compile(_unit([("share", "DIVIDE ( SUMX ( VALUES ( fact_sales[status] ), [Sales] ), "
                                  "[Sales] )")], ["channel"]))
    got = _run(con, r, 1)
    assert set(got) == {(c,) for c in ("ONLINE", "STORE", None)}
    assert all(v == (pytest.approx(1.0),) for v in got.values())


def test_rankx_over_a_whole_table_removes_every_filter_on_it(con):
    """RANKX(ALL(dim_customer), [Sales]) by region: the region's sales among every customer's
    (its blank row included), the region filter removed (seen live)."""
    r = _compile(_unit([("rk", "RANKX ( ALL ( dim_customer ), [Sales] )")], ["region"],
                       group_tables=["dim_customer"]))
    got = _run(con, r, 1)
    cust = _sales_by(lambda x: x["customer_key"] if x["customer_key"] in REGION else "blank")
    # This compile is given no text folding: each spelling of a region is its own row.
    region = _sales_by(lambda x: REGION.get(x["customer_key"]))
    want = {k: _rank(v, cust.values()) for k, v in region.items()}
    assert got == {(k,): (pytest.approx(v),) for k, v in want.items()}


def test_offset_moves_inside_each_partition(con):
    f = ("CALCULATE ( [Sales], OFFSET ( -1, ALLSELECTED ( dim_date[year], dim_date[month] ), "
         "ORDERBY ( dim_date[month] ), KEEP, PARTITIONBY ( dim_date[year] ) ) )")
    r = _compile(_unit([("p", f)], ["year", "month"], group_tables=["dim_date", "dim_date"]))
    got = _run(con, r, 2)
    by = _sales_by(lambda x: (x["order_date"].year, x["order_date"].month))
    for (y, m), v in got.items():
        assert v == (pytest.approx(by.get((y, m - 1))) if m > 1 else None,), (y, m)
    assert (2024, 1) not in got or got[(2024, 1)] == (None,)
    # A row grouped by the partition only: the union of the months its months reach.
    r = _compile(_unit([("p", f)], ["year"], group_tables=["dim_date"]))
    got = _run(con, r, 1)
    for (y,), (v,) in got.items():
        want = _sum([x for x in FACTS if x["order_date"].year == y
                     and x["order_date"].month <= 11])
        assert v == pytest.approx(want), y


def test_iscrossfiltered_reads_filters_that_reach_the_table(con):
    f = {"xf_region": "IF ( ISCROSSFILTERED ( dim_customer[region] ), 1, 0 )",
         "xf_fact": "IF ( ISCROSSFILTERED ( fact_sales ), 1, 0 )"}
    by_channel = _run(con, _compile(_unit(list(f.items()), ["channel"])), 1)
    assert set(by_channel.values()) == {(0, 1)}           # the fact's filter: not the customer's
    by_region = _run(con, _compile(_unit(list(f.items()), ["region"],
                                         group_tables=["dim_customer"])), 1)
    assert set(by_region.values()) == {(1, 1)}            # the customer's filter reaches the fact
    card = _run(con, _compile(_unit(list(f.items()))))
    assert card == {(): (0, 0)}


def test_a_card_of_a_constant_is_one_value(con):
    r = _compile(_unit([("c", "0.5 + 0.25")]))
    assert "FROM" not in r.sql and _run(con, r) == {(): (pytest.approx(0.75),)}


def test_a_constant_variable_in_a_calculate_filter(con):
    r = _compile(_unit([("big", "VAR t = 5 RETURN CALCULATE ( [Sales], fact_sales[amount] > t )")],
                       ["channel"]))
    got = _run(con, r, 1)
    for ch in ("ONLINE", "STORE", None):
        assert got[(ch,)] == (pytest.approx(_sum([x for x in FACTS if x["channel"] == ch
                                                  and (x["amount"] or 0) > 5])),)


def test_a_constant_measure_inside_a_row_iterator(con):
    r = _compile(_unit([("net", "SUMX ( fact_sales, fact_sales[amount] * ( 1 - [Rate] ) )")],
                       ["channel"]), {"rate": "0.25"})
    got = _run(con, r, 1)
    for ch in ("ONLINE", "STORE", None):
        assert got[(ch,)] == (pytest.approx(_sum([x for x in FACTS if x["channel"] == ch])
                                            * 0.75),)


def _month_end(d):
    import datetime as dt
    nxt = (d.replace(day=28) + dt.timedelta(days=4))
    return nxt - dt.timedelta(days=nxt.day)


def _add_months(d, n):
    y, m = divmod(d.month - 1 + n, 12)
    first = d.replace(year=d.year + y, month=m + 1, day=1)
    return min(d.replace(year=first.year, month=first.month, day=1).replace(
        day=min(d.day, _month_end(first).day)), _month_end(first))


def test_a_period_back_from_the_last_sale_beside_the_year_to_date(con):
    """Seen live: DATESYTD and DATESINPERIOD(d, MAX(fact date), -3, MONTH) in one CALCULATE
    both read the row's own dates, so the number is their intersection."""
    import datetime as dt
    f = ("CALCULATE ( [Sales], DATESYTD ( dim_date[date_key] ), DATESINPERIOD ( "
         "dim_date[date_key], MAX ( fact_sales[order_date] ), -3, MONTH ) )")
    r = _compile(_unit([("m", f)], ["year", "month"], group_tables=["dim_date", "dim_date"]))
    assert "engine.dax_date_set_fact_anchor" in r.rules_used
    got = _run(con, r, 2)
    for (y, m), (v,) in got.items():
        if y is None:
            continue
        days = [x for x in FACTS if x["order_date"].year == y and x["order_date"].month == m]
        if not days:
            assert v is None, (y, m)
            continue
        anchor = max(x["order_date"] for x in days)
        edge = (_month_end(_add_months(anchor, -3)) if anchor == _month_end(anchor)
                else _add_months(anchor, -3))
        lo = max(edge + dt.timedelta(days=1), dt.date(y, 1, 1))
        assert v == pytest.approx(_sum([x for x in FACTS if lo <= x["order_date"] <= anchor])), \
            (y, m)


def test_blank_compared_with_a_date_is_the_zero_date(con):
    r = _compile(_unit([("has", "IF ( MAX ( fact_sales[ship_date] ) > BLANK (), 1, 0 )"),
                        ("none", "IF ( MIN ( fact_sales[ship_date] ) <= BLANK (), 1, 0 )")],
                       ["status"]))
    got = _run(con, r, 1)
    for st in ("Complete", "Returned"):
        ships = [x["ship_date"] for x in FACTS if x["status"] == st and x["ship_date"]]
        assert got[(st,)] == (1 if ships else 0, 0 if ships else 1)


@pytest.mark.parametrize("keys,one", [(["4"], True), (["1", "4"], False)])
def test_hasonevalue_under_a_filter_on_another_column_of_its_table(con, keys, one):
    r = _compile(_unit([("s", "IF ( HASONEVALUE ( dim_customer[region] ), [Sales] )")],
                       filters=[{"table": "syn.dim_customer", "column": "customer_key",
                                 "op": "in", "value": keys}]))
    got = _run(con, r)
    want = _sum([x for x in FACTS if str(x["customer_key"]) in keys]) if one else None
    assert got == {(): (pytest.approx(want) if want is not None else None,)}


def test_time_intelligence_under_a_top_n_kept_by_limit(con):
    """A KPI's latest point beside a year to date: every row computed, then the last kept."""
    r = _compile(_unit([("ytd", "CALCULATE ( [Sales], DATESYTD ( dim_date[date_key] ) )")],
                       ["year"], group_tables=["dim_date"], top_n=1, sort="[year] DESC"))
    assert "engine.top_n_limit_after" in r.rules_used
    got = _run(con, r, 1)
    last = max(x["order_date"].year for x in FACTS)
    assert list(got) == [(last,)]
    assert got[(last,)] == (pytest.approx(_sum([x for x in FACTS
                                                if x["order_date"].year == last])),)


@pytest.mark.parametrize("f,kept", [
    ({"op": "not_contains", "value": "x"}, True), ({"op": "contains", "value": "x"}, False),
    ({"op": "is_null"}, True), ({"op": "not_null"}, False),
    ({"op": "lt", "value": "5", "null_as": {"number": 0}}, True),
    ({"op": "gt", "value": "5", "null_as": {"number": 0}}, False),
    ({"op": "top_n", "value": {"n": 3}}, None)])
def test_which_filters_keep_a_table_s_blank_member(f, kept):
    from metrics_agent.plugs.readers import bicompile as B
    assert B._blank_in(f) is kept


Tests = pytest.cases(globals())
