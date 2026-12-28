"""What a DAX measure MEANS, checked on rows: the compiler's SQL, run on DuckDB over a small
synthetic star, against the number DAX gives (each rule below was seen live on a real model
before it was written down).

* DISTINCTCOUNT counts a blank as one value, DISTINCTCOUNTNOBLANK does not; COUNTBLANK and
  every count are BLANK, not 0, where nothing is counted; text is compared and counted as the
  model holds it (case-insensitive, a column's trailing spaces dropped);
* a CALCULATE filter on a dimension's column is carried to the fact through the relationship;
  KEEPFILTERS intersects; `||` is OR; a filter on the column the visual groups by replaces
  the row's own;
* ALL / REMOVEFILTERS / ALLEXCEPT / ALLSELECTED: each aggregate summed across the visual's
  rows that differ only in the removed columns, a table standing for its expanded table;
* SUMX and the other row iterators over the measure's own table, with RELATED;
* IF.EAGER, SWITCH on a BLANK, COALESCE and the `/` operator's IEEE results;
* a measure not blank on a row with no fact rows lists every member of a dimension the
  visual groups by, with its value on an empty row there;
* USERELATIONSHIP switches the statement's join;
* time intelligence: year / quarter / month to date (a fiscal year end too), the same period
  last year and DATEADD with the tool's month-end rule, PARALLELPERIOD, PREVIOUSMONTH,
  DATESINPERIOD and DATESBETWEEN, per row of a visual grouped by the date table.

Every name and value here is synthetic.
"""
from __future__ import annotations

import plain_pytest as pytest

import datetime as dt
import math
import random
from decimal import Decimal

import duckdb
import sqlglot

from engine_steps import READER_DATA
from metrics_agent import sockets
from metrics_agent.lib import rules as R
from metrics_agent.plugs.readers import bicompile as B

RULES = R.load(READER_DATA / "bi_compiler_rules.yml")

FACT, CUST, PROD, CAT, DATE = ("syn.fact_sales", "syn.dim_customer", "syn.dim_product",
                               "syn.dim_category", "syn.dim_date")
TABLE_OF = {"fact_sales": FACT, "dim_customer": CUST, "dim_product": PROD,
            "dim_category": CAT, "dim_date": DATE}
COLS = {FACT: {"order_id", "order_date", "ship_date", "customer_key", "product_key",
               "channel", "status", "qty", "unit_price", "amount", "cost"},
        CUST: {"customer_key", "region"},
        PROD: {"product_key", "category_key", "list_price"},
        CAT: {"category_key", "department"},
        DATE: {"date_key", "year", "month"}}
TYPES = {("fact_sales", "channel"): "string", ("fact_sales", "status"): "string",
         ("fact_sales", "order_date"): "dateTime", ("fact_sales", "ship_date"): "dateTime",
         ("fact_sales", "customer_key"): "int64", ("dim_customer", "region"): "string",
         ("dim_date", "date_key"): "dateTime", ("dim_category", "department"): "string"}


def _edge(frm, fcol, to, tcol, **kw):
    return {"from_table": frm, "from_column": fcol, "to_table": to, "to_column": tcol,
            "cardinality": "M:1", "kind": "relationship", "is_active": True, **kw}


GRAPH = [_edge(FACT, "customer_key", CUST, "customer_key", name="fact_customer"),
         _edge(FACT, "product_key", PROD, "product_key", name="fact_product"),
         _edge(PROD, "category_key", CAT, "category_key", name="product_category"),
         _edge(FACT, "order_date", DATE, "date_key", name="order_date"),
         _edge(FACT, "ship_date", DATE, "date_key", name="ship_date", is_active=False)]

FIRST, LAST = dt.date(2023, 1, 1), dt.date(2025, 6, 30)        # the fact's dates
DATE_END = dt.date(2025, 12, 31)                               # the date table runs past them


def _rows():
    rnd = random.Random(20261103)
    regions = {1: "North", 2: "north", 3: "North ", 4: "South", 5: None}
    cust = [(k, r) for k, r in regions.items()]
    cats = [(1, "Sport"), (2, "Home")]
    prods = [(1, 1, Decimal("10.00")), (2, 2, Decimal("20.00")), (3, None, Decimal("5.00"))]
    fact, d, oid = [], FIRST, 0
    while d <= LAST:
        for _ in range(2):
            oid += 1
            ck = rnd.choice([1, 2, 3, 4, 5, None, 99])           # 99: no such customer
            pk = rnd.choice([1, 2, 3, 77])                       # 77: no such product
            ch = rnd.choice(["ONLINE", "STORE", None])
            st = rnd.choice(["Complete", "Returned"])
            qty = rnd.randint(1, 5)
            price = Decimal(rnd.randint(100, 999)) / 100
            amount = None if oid % 17 == 0 else qty * price
            cost = None if oid % 11 == 0 else (qty * price) / 2
            ship = None if oid % 5 == 0 else d + dt.timedelta(days=rnd.randint(0, 40))
            fact.append((oid, d, ship, ck, pk, ch, st, qty, price, amount, cost))
        d += dt.timedelta(days=1)
    dates, d = [], dt.date(2022, 7, 1)
    while d <= DATE_END:
        dates.append((d, d.year, d.month))
        d += dt.timedelta(days=1)
    return {"fact": fact, "cust": cust, "cats": cats, "prods": prods, "dates": dates}


ROWS = _rows()


@pytest.fixture(scope="module")
def con():
    c = duckdb.connect()
    c.execute("CREATE SCHEMA syn")
    c.execute("CREATE TABLE syn.dim_customer (customer_key INT, region VARCHAR)")
    c.executemany("INSERT INTO syn.dim_customer VALUES (?, ?)", ROWS["cust"])
    c.execute("CREATE TABLE syn.dim_category (category_key INT, department VARCHAR)")
    c.executemany("INSERT INTO syn.dim_category VALUES (?, ?)", ROWS["cats"])
    c.execute("CREATE TABLE syn.dim_product (product_key INT, category_key INT, "
              "list_price DECIMAL(10,2))")
    c.executemany("INSERT INTO syn.dim_product VALUES (?, ?, ?)", ROWS["prods"])
    c.execute("CREATE TABLE syn.dim_date (date_key DATE, year INT, month INT)")
    c.executemany("INSERT INTO syn.dim_date VALUES (?, ?, ?)", ROWS["dates"])
    c.execute("CREATE TABLE syn.fact_sales (order_id INT, order_date DATE, ship_date DATE, "
              "customer_key INT, product_key INT, channel VARCHAR, status VARCHAR, qty INT, "
              "unit_price DECIMAL(10,2), amount DECIMAL(12,2), cost DECIMAL(12,4))")
    c.executemany("INSERT INTO syn.fact_sales VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                  ROWS["fact"])
    return c


MEASURES = {"sales": "SUM ( fact_sales[amount] )",
            "lines": "COUNTROWS ( fact_sales )",
            "returns": "CALCULATE ( [Sales], fact_sales[status] = \"Returned\" )",
            # Blank on a row of another status: KEEPFILTERS intersects with the row's own.
            "kept returns": "CALCULATE ( [Sales], KEEPFILTERS ( fact_sales[status] = "
                            "\"Returned\" ) )"}


def _unit(measures, group_by=(), group_tables=(), filters=(), tables=None, **kw):
    gbt = list(group_tables)
    u = {"unit_id": "u", "group_by": list(group_by),
         "measures": [{"name": n, "formula": f, "formula_language": "dax"}
                      for n, f in measures],
         "filters": list(filters), "top_n": None, "join_graph": [],
         "warehouse_tables": tables or [FACT] + sorted({t for t in gbt if t != FACT}
                                                       | {f["table"] for f in filters
                                                          if f.get("table")
                                                          and f["table"] != FACT})}
    if gbt:
        u["group_by_tables"] = gbt
    u.update(kw)
    return u


def _compile(unit, extra_measures=None, dialect="duckdb"):
    r = B.compile_unit(unit, RULES, dialect, columns=COLS,
                       measures={**MEASURES, **(extra_measures or {})}, table_of=TABLE_OF,
                       types=TYPES, model_graph=GRAPH)
    if r.sql:
        sqlglot.parse_one(r.sql, read=dialect)
    return r


def _run(con, r, keys=0) -> dict:
    assert r.sql, r.reason
    rows = con.execute(r.sql).fetchall()
    return {tuple(x[:keys]): tuple(_num(v) for v in x[keys:]) for x in rows}


def _num(v):
    return float(v) if isinstance(v, Decimal) else v


def _f(name):
    return [dict(zip(("order_id", "order_date", "ship_date", "customer_key", "product_key",
                      "channel", "status", "qty", "unit_price", "amount", "cost"), r))
            for r in ROWS["fact"]]


FACTS = _f("fact")
REGION = dict(ROWS["cust"])
DEPT_OF_PRODUCT = {p: dict(ROWS["cats"]).get(c) for p, c, _l in ROWS["prods"]}
LIST_PRICE = {p: lp for p, _c, lp in ROWS["prods"]}


def _sum(rows, col="amount"):
    vals = [r[col] for r in rows if r[col] is not None]
    return float(sum(vals)) if vals else None


def _key(text):
    return None if text is None else text.rstrip().upper()


# ------------------------------------------------------------------ counts and blanks
def test_distinctcount_counts_a_blank_and_noblank_does_not(con):
    r = _compile(_unit([("c", "DISTINCTCOUNT ( fact_sales[customer_key] )"),
                        ("n", "DISTINCTCOUNTNOBLANK ( fact_sales[customer_key] )")],
                       ["channel"]))
    got = _run(con, r, 1)
    for ch in ("ONLINE", "STORE", None):
        keys = {x["customer_key"] for x in FACTS if x["channel"] == ch}
        assert got[(ch,)] == (len(keys), len(keys - {None}))


def test_distinctcount_under_calculate_counts_the_blank_only_on_admitted_rows(con):
    r = _compile(_unit([("c", "CALCULATE ( DISTINCTCOUNT ( fact_sales[ship_date] ), "
                              "fact_sales[channel] = \"ONLINE\" )")], ["status"]))
    got = _run(con, r, 1)
    for st in ("Complete", "Returned"):
        keys = {x["ship_date"] for x in FACTS if x["status"] == st and x["channel"] == "ONLINE"}
        assert got[(st,)] == (len(keys),)


def test_distinctcount_of_text_is_case_insensitive_and_drops_trailing_spaces(con):
    r = _compile(_unit([("r", "DISTINCTCOUNT ( dim_customer[region] )")], tables=[CUST]))
    assert "COUNT(DISTINCT UPPER(RTRIM(t.region)))" in r.sql
    # North / north / 'North ' are one value, South another, and the blank a third.
    assert _run(con, r)[()] == (3,)


def test_countblank_and_counts_are_blank_where_nothing_is_counted(con):
    r = _compile(_unit([("b", "COUNTBLANK ( fact_sales[amount] )"),
                        ("cb", "CALCULATE ( COUNTBLANK ( fact_sales[ship_date] ), "
                               "fact_sales[channel] = \"ONLINE\" )"),
                        ("n", "COUNT ( fact_sales[amount] )")], ["status"]))
    got = _run(con, r, 1)
    for st in ("Complete", "Returned"):
        rows = [x for x in FACTS if x["status"] == st]
        b = sum(1 for x in rows if x["amount"] is None)
        cb = sum(1 for x in rows if x["channel"] == "ONLINE" and x["ship_date"] is None)
        assert got[(st,)] == (b or None, cb or None, len(rows) - b)
    card = _compile(_unit([("n", "COUNTROWS ( fact_sales )")],
                          filters=[{"column": "channel", "op": "in", "value": ["NONE"],
                                    "stage": "dimension"}]))
    assert _run(con, card)[()] == (None,)


def test_a_visual_filter_on_text_compares_as_the_model_holds_it(con):
    """A model whose formulas are DAX (`text_key`): the filter `region = North` keeps
    'North', 'north' and 'North '; a model that does not say so compares as written."""
    unit = _unit([("s", "[Sales]")], filters=[{"column": "region", "table": CUST, "op": "in",
                                               "value": ["North"], "stage": "dimension"}])
    r = B.compile_unit(unit, RULES, "duckdb", columns=COLS, measures=MEASURES,
                       table_of=TABLE_OF, types=TYPES, model_graph=GRAPH, text_key=True)
    assert "UPPER(RTRIM(j1.region)) = 'NORTH'" in r.sql
    want = _sum([x for x in FACTS if _key(REGION.get(x["customer_key"])) == "NORTH"])
    assert _run(con, r)[()] == pytest.approx((want,))
    plain = B.compile_unit(unit, RULES, "duckdb", columns=COLS, measures=MEASURES,
                           table_of=TABLE_OF, types=TYPES, model_graph=GRAPH)
    assert "j1.region IN ('North')" in plain.sql


def test_a_filter_on_numbers_or_dates_is_not_folded_as_text(con):
    """The model folds TEXT (case, trailing spaces); a key column's numbers and a date are
    compared as they are. Before, `order_id IN ("1", "2")` became UPPER(RTRIM(order_id)),
    text against numbers (DuckDB refuses it; Snowflake cast it back)."""
    unit = _unit([("s", "[Sales]")],
                 filters=[{"column": "order_id", "op": "in", "value": ["1", "2", "3"],
                           "stage": "dimension"},
                          {"column": "order_date", "op": "in", "value": ["2024-01-15"],
                           "stage": "dimension"}])
    r = B.compile_unit(unit, RULES, "duckdb", columns=COLS, measures=MEASURES,
                       table_of=TABLE_OF, types=TYPES, model_graph=GRAPH, text_key=True)
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert "RTRIM(t.order_id)" not in r.sql and "RTRIM(t.order_date)" not in r.sql, r.sql
    want = _sum([x for x in FACTS if x["order_id"] in (1, 2, 3)
                 and str(x["order_date"]) == "2024-01-15"])
    assert _run(con, r)[()] == ((pytest.approx(want),) if want else (None,))


def test_countrows_of_another_table_is_compiled_over_that_table(con):
    """A measure whose formula reads only another table is evaluated over that table's rows
    (the fact filters nothing towards it): a statement of its own over the dimension."""
    r = _compile(_unit([("n", "COUNTROWS ( dim_customer )")]))
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert "FROM   syn.dim_customer t" in r.sql
    assert _run(con, r)[()] == (len(ROWS["cust"]),)


# ------------------------------------------------------------------ CALCULATE filters
def test_a_filter_on_a_dimension_column_is_carried_through_the_relationship(con):
    r = _compile(_unit([("north", "CALCULATE ( [Sales], dim_customer[region] = \"NORTH\" )"),
                        ("not_north", "CALCULATE ( [Sales], dim_customer[region] <> "
                                      "\"North\" )"),
                        ("sport", "CALCULATE ( [Sales], dim_category[department] = "
                                  "\"Sport\" )")], ["channel"]))
    assert "LEFT JOIN syn.dim_customer" in r.sql and "LEFT JOIN syn.dim_category" in r.sql
    got = _run(con, r, 1)
    for ch in ("ONLINE", "STORE", None):
        rows = [x for x in FACTS if x["channel"] == ch]
        north = [x for x in rows if _key(REGION.get(x["customer_key"])) == "NORTH"]
        # A blank region (a NULL or unknown customer) is not "North": `<>` admits it.
        other = [x for x in rows if _key(REGION.get(x["customer_key"])) != "NORTH"]
        sport = [x for x in rows if DEPT_OF_PRODUCT.get(x["product_key"]) == "Sport"]
        assert got[(ch,)] == pytest.approx((_sum(north), _sum(other), _sum(sport)))


def test_keepfilters_intersects_and_a_plain_filter_replaces_the_row_s_own(con):
    r = _compile(_unit([("kept", "CALCULATE ( [Sales], KEEPFILTERS ( fact_sales[channel] = "
                                 "\"ONLINE\" ) )"),
                        ("over", "CALCULATE ( [Sales], fact_sales[channel] = \"ONLINE\" )")],
                       ["channel"]))
    got = _run(con, r, 1)
    online = _sum([x for x in FACTS if x["channel"] == "ONLINE"])
    assert got[("ONLINE",)] == pytest.approx((online, online))
    assert got[("STORE",)] == (None, pytest.approx(online))


def test_or_in_one_filter_argument(con):
    r = _compile(_unit([("x", "CALCULATE ( [Sales], fact_sales[status] = \"Returned\" || "
                              "fact_sales[qty] > 4 )")]))
    want = _sum([x for x in FACTS if x["status"] == "Returned" or x["qty"] > 4])
    assert _run(con, r)[()] == pytest.approx((want,))


def test_a_filter_on_the_grouped_column_shows_its_total_on_every_row(con):
    """DAX: [Returns] on the Complete row is the Returned total (the filter replaces the
    row's own status)."""
    r = _compile(_unit([("x", "[Returns]")], ["status"]))
    returned = _sum([x for x in FACTS if x["status"] == "Returned"])
    assert _run(con, r, 1) == {("Complete",): pytest.approx((returned,)),
                               ("Returned",): pytest.approx((returned,))}


def test_a_filter_on_a_column_the_visual_filters_replaces_the_visual_s_filter(con):
    """CALCULATE(Sales, channel = "ONLINE") on a visual filtered to STORE: DAX replaces the
    visual's channel filter, so the value is the ONLINE sales."""
    r = _compile(_unit([("x", "CALCULATE ( [Sales], fact_sales[channel] = \"ONLINE\" )")],
                       filters=[{"column": "channel", "op": "in", "value": ["STORE"],
                                 "stage": "dimension"}]))
    online = _sum([x for x in FACTS if x["channel"] == "ONLINE"])
    assert _run(con, r, 0) == {(): pytest.approx((online,))}


def test_a_dimension_filter_every_value_replaces_is_not_applied(con):
    """CALCULATE(Sales, region = "North") on a visual whose page keeps South: DAX replaces the
    region filter in the only value the visual shows, so the filter chooses no row; the
    statement is the visual without it (every status, North's sales)."""
    r = _compile(_unit([("x", "CALCULATE ( [Sales], dim_customer[region] = \"North\" )")],
                       ["status"], filters=[{"column": "region", "table": CUST, "op": "in",
                                             "value": ["South"], "stage": "dimension"}]))
    assert "South" not in r.sql
    north = {k for k, reg in {1: "North", 2: "north", 3: "North ", 4: "South"}.items()
             if reg.strip().upper() == "NORTH"}
    for (st,), (x,) in _run(con, r, 1).items():
        want = _sum([f for f in FACTS if f["status"] == st and f["customer_key"] in north])
        assert x == pytest.approx(want) if want is not None else x is None


# ------------------------------------------------------------------ ALL and friends
def test_all_of_a_column_the_visual_groups_by_is_a_window_over_its_rows(con):
    r = _compile(_unit([("pct", "DIVIDE ( [Sales], CALCULATE ( [Sales], REMOVEFILTERS ( "
                                "fact_sales[channel] ) ) )"),
                        ("avg", "CALCULATE ( AVERAGE ( fact_sales[unit_price] ), ALL ( "
                                "fact_sales[channel] ) )")], ["channel", "status"]))
    got = _run(con, r, 2)
    for (ch, st), (pct, avg) in got.items():
        part = [x for x in FACTS if x["status"] == st]
        assert pct == pytest.approx(_sum([x for x in part if x["channel"] == ch]) / _sum(part))
        assert avg == pytest.approx(float(sum(x["unit_price"] for x in part)) / len(part))


def test_all_of_a_table_removes_its_expanded_table(con):
    """ALL(dim_product) also takes off a grouping on dim_category, which it reaches."""
    r = _compile(_unit([("pct", "DIVIDE ( [Sales], CALCULATE ( [Sales], ALL ( dim_product ) "
                                ") )")], ["department", "channel"], [CAT, FACT]))
    got = _run(con, r, 2)
    for (dept, ch), (pct,) in got.items():
        part = [x for x in FACTS if x["channel"] == ch]
        mine = [x for x in part if DEPT_OF_PRODUCT.get(x["product_key"]) == dept]
        assert pct == pytest.approx((_sum(mine) or 0) / _sum(part)) if _sum(mine) else \
            pct is None


def test_allexcept_and_allselected(con):
    r = _compile(_unit([("ex", "CALCULATE ( [Sales], ALLEXCEPT ( fact_sales, "
                               "fact_sales[channel] ) )")],
                       ["channel", "status"],
                       filters=[{"column": "region", "table": CUST, "op": "in",
                                 "value": ["South"], "stage": "dimension"}]))
    # ALLEXCEPT(fact_sales, channel) removes the region filter too (its expanded table holds
    # dim_customer): each channel's total over every row, on each row the visual lists.
    assert r.coverage == sockets.TRANSLATED, r.reason
    for (ch, _st), (ex,) in _run(con, r, 2).items():
        assert ex == pytest.approx(_sum([x for x in FACTS if x["channel"] == ch]))
    r = _compile(_unit([("sel", "CALCULATE ( [Sales], ALLSELECTED ( ) )")],
                       ["channel", "status"],
                       filters=[{"column": "status", "op": "in", "value": ["Returned"],
                                 "stage": "dimension"}]))
    total = _sum([x for x in FACTS if x["status"] == "Returned"])
    assert all(v == pytest.approx((total,)) for v in _run(con, r, 2).values())


def test_all_of_a_column_the_visual_filters_reads_the_rows_without_that_filter(con):
    """ALL(channel) takes the visual's channel filter off: the aggregate is its own
    statement over every channel, beside the ONLINE row the visual shows."""
    r = _compile(_unit([("x", "CALCULATE ( [Sales], ALL ( fact_sales[channel] ) )")],
                       ["channel"], filters=[{"column": "channel", "op": "in",
                                              "value": ["ONLINE"], "stage": "dimension"}]))
    assert _run(con, r, 1) == {("ONLINE",): pytest.approx((_sum(FACTS),))}


def test_a_distinct_count_over_all_of_a_grouped_column_is_its_own_statement(con):
    """Not additive: the distinct count over every channel is computed again over the same
    rows (one value), never summed from the channels' counts."""
    r = _compile(_unit([("x", "CALCULATE ( DISTINCTCOUNT ( fact_sales[order_id] ), ALL ( "
                              "fact_sales[channel] ) )")], ["channel"]))
    got = _run(con, r, 1)
    ids = {x["order_id"] for x in FACTS}
    assert set(got.values()) == {(len(ids),)}
    assert "engine.dax_context_statement" in r.rules_used


# ------------------------------------------------------------------ row iterators
def test_row_iterators_over_the_measure_s_own_table(con):
    r = _compile(_unit([("rev", "SUMX ( fact_sales, fact_sales[qty] * fact_sales[unit_price] )"),
                        ("margin", "SUMX ( fact_sales, fact_sales[amount] - fact_sales[cost] )"),
                        ("mx", "MAXX ( fact_sales, fact_sales[amount] )"),
                        ("cx", "COUNTX ( fact_sales, fact_sales[amount] )"),
                        ("lv", "SUMX ( fact_sales, fact_sales[qty] * RELATED ( "
                               "dim_product[list_price] ) )"),
                        ("big", "SUMX ( FILTER ( fact_sales, fact_sales[qty] >= 3 ), "
                                "fact_sales[amount] )")], ["channel"]))
    got = _run(con, r, 1)
    for ch in ("ONLINE", "STORE", None):
        rows = [x for x in FACTS if x["channel"] == ch]
        rev = float(sum(x["qty"] * x["unit_price"] for x in rows))
        # `a - b` with a blank side treats it as 0; blank only when both are.
        mg = [(x["amount"] or 0) - (x["cost"] or 0) for x in rows
              if not (x["amount"] is None and x["cost"] is None)]
        amounts = [x["amount"] for x in rows if x["amount"] is not None]
        lv = [x["qty"] * LIST_PRICE[x["product_key"]] for x in rows if x["product_key"] in
              LIST_PRICE]
        big = _sum([x for x in rows if x["qty"] >= 3])
        assert got[(ch,)] == pytest.approx((rev, float(sum(mg)), float(max(amounts)),
                                            len(amounts), float(sum(lv)), big))


def test_a_measure_per_fact_row_is_read_in_that_row_s_context(con):
    """SUMX / AVERAGEX / COUNTROWS(FILTER) over the fact reading a measure: each row's
    context transition filters every column to the row's values, so rows alike in every
    column read their sum together, each counted (seen live: equal to executeQueries on a
    fact of distinct rows). Two identical rows here make the weighting visible."""
    con.execute("CREATE TABLE IF NOT EXISTS syn.fact_dup AS SELECT * FROM syn.fact_sales")
    con.execute("INSERT INTO syn.fact_dup SELECT * FROM syn.fact_sales WHERE order_id = 1")
    r = _compile(_unit([("x", "SUMX ( fact_sales, [Sales] )"),
                        ("a", "AVERAGEX ( fact_sales, [Sales] )"),
                        ("n", "COUNTROWS ( FILTER ( fact_sales, [Sales] > 5 ) )")], ["channel"]))
    assert "engine.dax_member_iterator" in r.rules_used
    got = _run(con, r, 1)
    for ch in ("ONLINE", "STORE", None):
        rows = [x for x in FACTS if x["channel"] == ch]
        amts = [float(x["amount"]) for x in rows if x["amount"] is not None]
        want = (pytest.approx(sum(amts)), pytest.approx(sum(amts) / len(amts)),
                sum(1 for a in amts if a > 5))
        assert dict(zip("xan", got[(ch,)])) == dict(zip("xan", want))
    dup = _run(con, type(r)(sql=r.sql.replace("syn.fact_sales", "syn.fact_dup")), 1)
    one = next(x for x in FACTS if x["order_id"] == 1)
    a = float(one["amount"] or 0)
    # The duplicated row: two rows, each reading both (2 x 2a more than a single row's a).
    assert dup[(one["channel"],)][0] == pytest.approx(got[(one["channel"],)][0] + 3 * a)


def test_iterators_over_the_members_of_a_table_or_a_column(con):
    """Seen live: AVERAGEX(Customer, COUNTROWS(RELATEDTABLE(Sales))) averages over the
    customers that have rows (a blank count is skipped) and never over the table's blank row
    (unmatched and empty keys); VALUES(c) includes the blank member; FILTER(VALUES(k),
    [measure] > x) keeps the members whose value passes; a fact filter of the visual gates
    each member's rows."""
    r = _compile(_unit([
        ("lines per customer", "AVERAGEX ( dim_customer, COUNTROWS ( RELATEDTABLE ( "
                               "fact_sales ) ) )"),
        ("max customer sales", "MAXX ( dim_customer, SUMX ( RELATEDTABLE ( fact_sales ), "
                               "fact_sales[amount] ) )"),
        ("avg key sales", "AVERAGEX ( VALUES ( fact_sales[customer_key] ), [Sales] )"),
        ("big regions", "COUNTROWS ( FILTER ( VALUES ( dim_customer[region] ), [Sales] > "
                        "2000 ) )"),
        ("s", "[Sales]")], ["channel"]))
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert "engine.dax_member_iterator" in r.rules_used
    got = _run(con, r, 1)
    for ch in ("ONLINE", "STORE", None):
        rows = [x for x in FACTS if x["channel"] == ch]
        per_cust: dict = {}
        for x in rows:
            if x["customer_key"] in REGION:
                per_cust.setdefault(x["customer_key"], []).append(x)
        lines = sum(len(v) for v in per_cust.values()) / len(per_cust)
        mx = max(_sum(v) for v in per_cust.values() if _sum(v) is not None)
        by_key: dict = {}
        for x in rows:
            by_key.setdefault(x["customer_key"], []).append(x)
        vals = [_sum(v) for v in by_key.values() if _sum(v) is not None]
        by_region: dict = {}
        for x in rows:
            by_region.setdefault(REGION.get(x["customer_key"]), []).append(x)
        big = sum(1 for v in by_region.values() if (_sum(v) or 0) > 2000) or None
        assert got[(ch,)] == pytest.approx((lines, mx, sum(vals) / len(vals), big,
                                            _sum(rows))), ch


def test_an_aggregate_of_another_tables_column_reads_that_table(con):
    r = _compile(_unit([("x", "SUM ( dim_product[list_price] )")]))
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert "FROM   syn.dim_product t" in r.sql


# ------------------------------------------------------------------ logic and blanks
def test_switch_on_a_blank_if_eager_coalesce(con):
    r = _compile(_unit([("code", "SWITCH ( [Kept Returns], BLANK (), \"none\", \"some\" )"),
                        ("eager", "IF.EAGER ( [Kept Returns] > 0, [Kept Returns] )"),
                        ("zero", "COALESCE ( [Kept Returns], 0 )")], ["status"]))
    got = _run(con, r, 1)
    returned = _sum([x for x in FACTS if x["status"] == "Returned"])
    assert got[("Complete",)] == ("none", None, 0)
    assert got[("Returned",)] == ("some", pytest.approx(returned), pytest.approx(returned))


def test_iferror_catches_a_division_by_zero_or_blank_and_keeps_a_blank(con):
    """Seen live: inside IFERROR a division by zero or BLANK under a non-blank dividend IS an
    error (IFERROR(5 / 0, -1) is -1, though 5 / 0 alone is infinity), a BLANK is not
    (IFERROR(BLANK(), -1) is BLANK, and so is BLANK() / 0). COALESCE gave -1 for the blank."""
    r = _compile(_unit([("blank", "IFERROR ( [Kept Returns], -1 )"),
                        ("safe", "IFERROR ( 5 / [Kept Returns], 0 )"),
                        ("blank_num", "IFERROR ( [Kept Returns] / 0, 9 )"),
                        ("err", "IF ( ISERROR ( 5 / [Kept Returns] ), 1, 2 )")], ["status"]))
    assert r.coverage == sockets.TRANSLATED, r.reason
    got = _run(con, r, 1)
    returned = _sum([x for x in FACTS if x["status"] == "Returned"])
    assert got[("Complete",)] == (None, 0, None, 1)
    assert got[("Returned",)] == (pytest.approx(returned), pytest.approx(5 / returned), 9, 2)


def test_iferror_catches_what_sqrt_and_the_logarithms_raise(con):
    """Seen live: SQRT of a negative raises, SQRT(BLANK()) is BLANK; LN, LOG10 and LOG of zero,
    a negative or BLANK raise, and so does LOG with a base of 1. IFERROR / ISERROR read each
    function row's own condition; before, IFERROR around them was refused by name."""
    r = _compile(_unit([("sq", "IFERROR ( SQRT ( 0 - [Sales] ), -1 )"),
                        ("sq_blank", "IFERROR ( SQRT ( [Kept Returns] ), -1 )"),
                        ("ln_blank", "IFERROR ( LN ( [Kept Returns] ), -1 )"),
                        ("log_one", "IFERROR ( LOG ( [Sales], 1 ), -2 )"),
                        ("log_ten", "IFERROR ( LOG ( [Sales] ), -2 )"),
                        ("log10", "LOG10 ( [Sales] )"),
                        ("err", "IF ( ISERROR ( LN ( 0 - [Sales] ) ), 1, 0 )")], ["status"]))
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert {"dax.sqrt", "dax.ln", "dax.log", "dax.log10"} <= set(r.rules_used)
    got = _run(con, r, 1)
    returned = _sum([x for x in FACTS if x["status"] == "Returned"])
    sales = _sum([x for x in FACTS if x["status"] == "Complete"])
    assert got[("Complete",)] == (-1, None, -1, -2, pytest.approx(math.log10(sales)),
                                  pytest.approx(math.log10(sales)), 1)
    assert got[("Returned",)][1:3] == (pytest.approx(math.sqrt(returned)),
                                       pytest.approx(math.log(returned)))


def test_iferror_around_a_text_conversion_stays_refused_by_name():
    """VALUE parses text by the model's culture (seen live: VALUE("1,234") is 1234 and
    VALUE("$5") is 5, VALUE("5%") raises), which no warehouse cast reproduces."""
    r = _compile(_unit([("v", "IFERROR ( VALUE ( \"12\" ), -1 )")]))
    assert not r.sql and "VALUE" in r.reason


def test_the_division_operator_is_ieee(con):
    r = _compile(_unit([("a", "5 / [Kept Returns]"), ("b", "[Kept Returns] / 0"),
                        ("c", "0 / [Kept Returns]")], ["status"]))
    got = _run(con, r, 1)
    assert got[("Complete",)][0] == float("inf")
    assert got[("Complete",)][1] is None
    assert got[("Complete",)][2] != got[("Complete",)][2]           # NaN
    assert "Infinity" in r.sql
    r = _compile(_unit([("a", "[Sales] / [Lines]")]), dialect="tsql")
    assert not r.sql and "tsql" in r.reason


def test_a_measure_not_blank_on_an_empty_row_lists_every_member_of_a_dimension(con):
    """A + 0 / COALESCE / IF with an else is not BLANK on a region with no fact rows: Power BI
    lists every member of the dimension (and the blank one), with the value on an empty row."""
    regions = {r for _k, r in ROWS["cust"]}
    for formula, empty in (("[Sales] + 0", 0), ("COALESCE ( [Sales], 0 )", 0),
                           ("IF ( [Sales] < 10, 1, 0 )", 1)):
        r = _compile(_unit([("x", formula)], ["region"], [CUST]))
        assert r.coverage == sockets.TRANSLATED, (formula, r.reason)
        assert "engine.value_on_empty_rows" in r.rules_used
        got = _run(con, r, 1)
        # Every member, the blank one too (fact rows with no or an unknown customer).
        assert {k[0] for k in got} >= {x for x in regions if x is not None} | {None}
    # A total over ALL is not a constant on an empty row: its own statement's value there
    # (more in test_dax_context).
    r = _compile(_unit([("x", "CALCULATE ( [Sales], ALL ( dim_customer ) )")], ["region"],
                       [CUST]))
    got = _run(con, r, 1)
    assert {k[0] for k in got} >= {x for x in regions if x is not None} | {None}
    assert all(v == pytest.approx((_sum(FACTS),)) for v in got.values())
    # Blank on an empty row: compiled as before.
    r = _compile(_unit([("x", "DIVIDE ( [Sales] - [Returns], [Sales] )")], ["region"], [CUST]))
    assert r.sql, r.reason
    # Grouped by the fact's own column only: the visual lists only members with rows.
    r = _compile(_unit([("x", "[Sales] + 0")], ["channel"]))
    assert r.sql, r.reason


# ------------------------------------------------------------------ USERELATIONSHIP
def test_userelationship_joins_along_the_named_relationship(con):
    ship = "CALCULATE ( [Sales], USERELATIONSHIP ( fact_sales[ship_date], dim_date[date_key] ) )"
    r = _compile(_unit([("s", ship)], ["year"], [DATE]))
    assert "ON j1.date_key = t.ship_date" in r.sql
    got = _run(con, r, 1)
    for y in (2023, 2024, 2025):
        assert got[(y,)] == pytest.approx(
            (_sum([x for x in FACTS if x["ship_date"] and x["ship_date"].year == y]),))
    assert got[(None,)] == pytest.approx((_sum([x for x in FACTS if not x["ship_date"]]),))
    # Beside a measure on the active relationship each is its own statement, joined on the
    # year: a year either has (the blank year too) keeps its row.
    mixed = _compile(_unit([("s", ship), ("o", "[Sales]")], ["year"], [DATE]))
    assert mixed.coverage == sockets.TRANSLATED, mixed.reason
    assert "engine.statements_per_relationship" in mixed.rules_used
    both = _run(con, mixed, 1)
    for y in (2023, 2024, 2025):
        s_y = _sum([x for x in FACTS if x["ship_date"] and x["ship_date"].year == y])
        o_y = _sum([x for x in FACTS if x["order_date"].year == y])
        assert both[(y,)] == pytest.approx((s_y, o_y))


# ------------------------------------------------------------------ time intelligence
def _ctx_dates(year=None, month=None):
    return [d for d, y, m in ROWS["dates"] if (year is None or y == year)
            and (month is None or m == month)]


def _sales_between(lo, hi, rows=FACTS):
    return _sum([x for x in rows if lo <= x["order_date"] <= hi])


def _month_end(d):
    nxt = (d.replace(day=28) + dt.timedelta(days=4))
    return nxt - dt.timedelta(days=nxt.day)


def _add_months(d, n):
    y, m = divmod(d.month - 1 + n, 12)
    first = dt.date(d.year + y, m + 1, 1)
    return min(d.replace(year=first.year, month=first.month, day=1) +
               dt.timedelta(days=d.day - 1), _month_end(first))


def _shifted(dates, n):
    """DATEADD by n months as the tool does it (seen live)."""
    have, out = set(dates), set()
    for d in dates:
        s = _add_months(d, n)
        out.add(s)
        if d == _month_end(d) and d - dt.timedelta(days=1) in have:
            e = s
            while e < _month_end(s):
                e += dt.timedelta(days=1)
                out.add(e)
    table = {d for d, _y, _m in ROWS["dates"]}
    return out & table


def _ti_unit(measures, group_by=("year", "month")):
    return _unit(measures, list(group_by), [DATE] * len(group_by))


def test_year_quarter_month_to_date_by_month(con):
    r = _compile(_ti_unit([("ytd", "TOTALYTD ( [Sales], dim_date[date_key] )"),
                           ("fytd", "TOTALYTD ( [Sales], dim_date[date_key], \"6-30\" )"),
                           ("qtd", "TOTALQTD ( [Sales], dim_date[date_key] )"),
                           ("mtd", "CALCULATE ( [Sales], DATESMTD ( dim_date[date_key] ) )"),
                           ("s", "[Sales]")]))
    assert r.coverage == sockets.TRANSLATED, r.reason
    got = _run(con, r, 2)
    for (y, m) in [(2023, 1), (2024, 2), (2024, 7), (2025, 6), (2025, 9)]:
        hi = max(_ctx_dates(y, m))
        fy_start = dt.date(y if m >= 7 else y - 1, 7, 1)
        q_start = dt.date(y, (m - 1) // 3 * 3 + 1, 1)
        want = (_sales_between(dt.date(y, 1, 1), hi), _sales_between(fy_start, hi),
                _sales_between(q_start, hi), _sales_between(dt.date(y, m, 1), hi),
                _sales_between(dt.date(y, m, 1), hi))
        assert got.get((y, m)) == pytest.approx(want), (y, m)


def test_a_card_reads_the_year_to_date_of_the_date_table_s_last_date(con):
    r = _compile(_ti_unit([("ytd", "TOTALYTD ( [Sales], dim_date[date_key] )")], ()))
    assert _run(con, r)[()] == pytest.approx((_sales_between(dt.date(2025, 1, 1), LAST),))
    r = _compile(_unit([("ytd", "TOTALYTD ( [Sales], dim_date[date_key] )")],
                       filters=[{"column": "year", "table": DATE, "op": "in", "value": [2024],
                                 "stage": "dimension"}]))
    assert _run(con, r)[()] == pytest.approx(
        (_sales_between(dt.date(2024, 1, 1), dt.date(2024, 12, 31)),))


def test_same_period_last_year_and_dateadd_follow_the_month_end_rule(con):
    r = _compile(_ti_unit([("ly", "CALCULATE ( [Sales], SAMEPERIODLASTYEAR ( "
                                  "dim_date[date_key] ) )"),
                           ("pm", "CALCULATE ( [Sales], DATEADD ( dim_date[date_key], -1, "
                                  "MONTH ) )"),
                           ("yoy", "DIVIDE ( [Sales] - CALCULATE ( [Sales], "
                                   "SAMEPERIODLASTYEAR ( dim_date[date_key] ) ), CALCULATE ( "
                                   "[Sales], SAMEPERIODLASTYEAR ( dim_date[date_key] ) ) )")]))
    got = _run(con, r, 2)
    for (y, m) in [(2024, 2), (2024, 3), (2025, 2), (2025, 3), (2023, 3)]:
        ctx = _ctx_dates(y, m)
        ly = _sum([x for x in FACTS if x["order_date"] in _shifted(ctx, -12)])
        pm = _sum([x for x in FACTS if x["order_date"] in _shifted(ctx, -1)])
        cur = _sales_between(min(ctx), max(ctx))
        yoy = None if not ly else ((cur or 0) - ly) / ly
        assert got.get((y, m)) == pytest.approx((ly, pm, yoy)), (y, m)
    # February 2025 a year back is all 29 days of February 2024.
    assert len(_shifted(_ctx_dates(2025, 2), -12)) == 29


def test_a_context_that_is_not_one_range_shifts_each_date(con):
    r = _compile(_ti_unit([("ly", "CALCULATE ( [Sales], SAMEPERIODLASTYEAR ( "
                                  "dim_date[date_key] ) )")], ("month",)))
    got = _run(con, r, 1)
    ctx = _ctx_dates(month=3)
    assert got[(3,)] == pytest.approx(
        (_sum([x for x in FACTS if x["order_date"] in _shifted(ctx, -12)]),))


def test_parallel_period_previous_month_in_period_and_between(con):
    r = _compile(_ti_unit([
        ("py", "CALCULATE ( [Sales], PARALLELPERIOD ( dim_date[date_key], -1, YEAR ) )"),
        ("prev", "CALCULATE ( [Sales], PREVIOUSMONTH ( dim_date[date_key] ) )"),
        ("r3", "CALCULATE ( [Sales], DATESINPERIOD ( dim_date[date_key], MAX ( "
               "dim_date[date_key] ), -3, MONTH ) )"),
        ("btw", "CALCULATE ( [Sales], DATESBETWEEN ( dim_date[date_key], DATE ( 2024, 1, 1 ), "
                "DATE ( 2024, 1, 31 ) ) )")]))
    got = _run(con, r, 2)
    for (y, m) in [(2024, 3), (2025, 1), (2024, 12), (2023, 11), (2024, 2)]:
        hi = max(_ctx_dates(y, m))
        # From a month's end, the edge is the end of the month it lands in (seen live).
        edge = _month_end(_add_months(hi, -3)) if hi == _month_end(hi) else _add_months(hi, -3)
        lo3 = edge + dt.timedelta(days=1)
        prev = _add_months(dt.date(y, m, 1), -1)
        want = (_sales_between(dt.date(y - 1, 1, 1), dt.date(y - 1, 12, 31)),
                _sales_between(prev, _month_end(prev)), _sales_between(lo3, hi),
                _sales_between(dt.date(2024, 1, 1), dt.date(2024, 1, 31)))
        assert got.get((y, m)) == pytest.approx(want), (y, m)


def test_a_running_total_is_every_date_up_to_the_row_s_last(con):
    """The cumulative-total pattern as pattern libraries write it (FILTER over ALL of the date
    column, or its shorthand): every date of the date table up to the row's last (proven
    live)."""
    forms = [("f", "CALCULATE ( [Sales], FILTER ( ALL ( dim_date[date_key] ), "
                   "dim_date[date_key] <= MAX ( dim_date[date_key] ) ) )"),
             ("s", "CALCULATE ( [Sales], dim_date[date_key] <= MAX ( dim_date[date_key] ) )")]
    r = _compile(_ti_unit(forms))
    assert r.coverage == sockets.TRANSLATED, r.reason
    got = _run(con, r, 2)
    for (y, m) in [(2023, 1), (2023, 7), (2024, 2), (2025, 6)]:
        want = _sales_between(FIRST, max(_ctx_dates(y, m)))
        assert got.get((y, m)) == pytest.approx((want, want)), (y, m)


def test_datesbetween_from_a_blank_start_is_a_running_total_with_its_blank_row(con):
    """DATESBETWEEN(dates, BLANK(), MAX(dates)): every date up to the row's last. Seen live
   : on the date table's blank row (here the inactive ship
    date's empty keys) the end is blank too, which reads as the column's last date, so that
    row shows the grand running total."""
    r = _compile(_ti_unit([("b", "CALCULATE ( [Sales], DATESBETWEEN ( dim_date[date_key], "
                                 "BLANK (), MAX ( dim_date[date_key] ) ) )")]))
    assert r.coverage == sockets.TRANSLATED, r.reason
    got = _run(con, r, 2)
    for (y, m) in [(2023, 1), (2023, 7), (2024, 2), (2025, 6)]:
        want = _sales_between(FIRST, max(_ctx_dates(y, m)))
        assert got.get((y, m)) == pytest.approx((want,)), (y, m)
    assert got[(None, None)] == pytest.approx((_sales_between(FIRST, LAST),))


def test_a_running_total_over_another_column_is_not_read_as_one():
    """Over a column the date table is not related on, the tool keeps the date table's
    other filters: no date set, the filter is compiled (or refused) as any other."""
    r = _compile(_ti_unit([("x", "CALCULATE ( [Sales], FILTER ( ALL ( fact_sales[order_date] ), "
                                 "fact_sales[order_date] <= MAX ( fact_sales[order_date] ) ) )")]))
    assert "engine.dax_time_running_total" not in r.rules_used


def test_time_intelligence_over_a_column_that_is_not_the_relationship_key_is_refused():
    r = _compile(_ti_unit([("x", "CALCULATE ( [Sales], SAMEPERIODLASTYEAR ( "
                                 "fact_sales[order_date] ) )")]))
    assert not r.sql and "SAMEPERIODLASTYEAR" in r.reason and "date column" in r.reason


def test_a_period_total_with_a_filter_argument_is_calculate_with_that_filter(con):
    r = _compile(_ti_unit([("x", "TOTALYTD ( [Sales], dim_date[date_key], "
                                 "fact_sales[channel] = \"ONLINE\" )"),
                           ("y", "CALCULATE ( [Sales], DATESYTD ( dim_date[date_key] ), "
                                 "fact_sales[channel] = \"ONLINE\" )")]))
    assert r.coverage == sockets.TRANSLATED, r.reason
    got = _run(con, r, 2)
    online = [x for x in FACTS if x["channel"] == "ONLINE"]
    for (y, m) in [(2023, 3), (2024, 12), (2025, 6)]:
        want = _sales_between(dt.date(y, 1, 1), max(_ctx_dates(y, m)), online)
        assert got[(y, m)] == pytest.approx((want, want)), (y, m)


def test_a_calculate_filter_beside_a_date_set_replaces_the_visual_s_filter(con):
    """Seen live: with the visual filtered to STORE, CALCULATE([Sales], DATESYTD(..),
    channel = "ONLINE") is the ONLINE year to date (the visual's channel filter is replaced),
    while [Sales] beside it keeps the STORE filter."""
    unit = _ti_unit([("oytd", "CALCULATE ( [Sales], DATESYTD ( dim_date[date_key] ), "
                              "fact_sales[channel] = \"ONLINE\" )"),
                     ("o", "CALCULATE ( [Sales], fact_sales[channel] = \"ONLINE\" )"),
                     ("s", "[Sales]")])
    unit["filters"] = [{"column": "channel", "op": "in", "value": ["STORE"],
                        "table": FACT}]
    r = _compile(unit)
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert "engine.dax_time_intelligence_override" in r.rules_used
    got = _run(con, r, 2)
    online = [x for x in FACTS if x["channel"] == "ONLINE"]
    store = [x for x in FACTS if x["channel"] == "STORE"]
    for (y, m) in [(2023, 1), (2024, 2), (2025, 6)]:
        hi = max(_ctx_dates(y, m))
        want = (_sales_between(dt.date(y, 1, 1), hi, online),
                _sales_between(dt.date(y, m, 1), hi, online),
                _sales_between(dt.date(y, m, 1), hi, store))
        assert got[(y, m)] == pytest.approx(want), (y, m)


# ------------------------------------------------------------------ RANKX
def _rank(vals: dict, key, desc=True, dense=False):
    """RANKX as seen live: a blank compares as 0; SKIP is 1 + the members that beat the
    row's value, DENSE 1 + the distinct values that do."""
    me = vals.get(key) or 0
    beat = [v or 0 for v in vals.values() if ((v or 0) > me if desc else (v or 0) < me)]
    return 1 + (len(set(beat)) if dense else len(beat))


def test_rankx_over_all_and_allselected_of_a_column(con):
    unit = _unit([("r", "RANKX ( ALL ( dim_customer[region] ), [Sales] )"),
                  ("ra", "RANKX ( ALL ( dim_customer[region] ), [Sales], , ASC )"),
                  ("rs", "RANKX ( ALLSELECTED ( dim_customer[region] ), [Sales], , DESC, "
                         "DENSE )"),
                  ("s", "[Sales]")], ["region"], [CUST],
                 filters=[{"column": "region", "table": CUST, "op": "in",
                           "value": ["North", "South", "north"]}])
    r = _compile(unit)
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert "engine.dax_rankx" in r.rules_used
    got = _run(con, r, 1)
    by_region: dict = {}
    for k, reg in REGION.items():
        by_region.setdefault(reg, [])
    for x in FACTS:
        reg = REGION.get(x["customer_key"])        # unmatched and empty keys: the blank member
        by_region.setdefault(reg, []).append(x)
    vals = {k: _sum(v) for k, v in by_region.items()}
    shown = ["North", "South", "north"]
    sel = {k: vals[k] for k in shown}
    assert set(got) == {(k,) for k in shown}
    for k in shown:
        assert got[(k,)] == pytest.approx((_rank(vals, k), _rank(vals, k, desc=False),
                                           _rank(sel, k, dense=True), vals[k])), k


def test_rankx_on_a_card_and_by_a_fact_column(con):
    r = _compile(_unit([("r", "RANKX ( ALL ( fact_sales[channel] ), [Sales] )")]))
    assert _run(con, r)[()] == (1,)
    r = _compile(_unit([("r", "RANKX ( ALL ( fact_sales[channel] ), [Sales], , ASC, DENSE )")],
                       ["channel"], filters=[{"column": "status", "op": "in",
                                              "value": ["Returned"], "table": FACT}]))
    got = _run(con, r, 1)
    rows = [x for x in FACTS if x["status"] == "Returned"]
    vals = {ch: _sum([x for x in rows if x["channel"] == ch]) for ch in ("ONLINE", "STORE", None)}
    assert got == {(ch,): (_rank(vals, ch, desc=False, dense=True),) for ch in vals}


# ------------------------------------------------------------------ tests of the context
def test_isinscope_hasonevalue_isfiltered_on_rows_subtotals_and_the_grand_total(con):
    """Seen live on a matrix with subtotals: ISINSCOPE is TRUE only where the row groups by
    the column, HASONEVALUE where one value is in context (a subtotal of its own level), and
    ISFILTERED where the visual groups or filters by it."""
    unit = _unit([("scoped", "IF ( ISINSCOPE ( dim_customer[region] ), [Sales], - [Sales] )"),
                  ("one dept", "IF ( HASONEVALUE ( dim_category[department] ), [Sales] )"),
                  ("one channel", "IF ( HASONEVALUE ( fact_sales[channel] ), [Sales] )"),
                  ("filtered", "IF ( ISFILTERED ( fact_sales[status] ), [Sales] )")],
                 ["department", "region"], [CAT, CUST],
                 filters=[{"column": "status", "op": "in", "value": ["Returned"],
                           "table": FACT},
                          {"column": "channel", "op": "in", "value": ["ONLINE"],
                           "table": FACT}],
                 totals=[{"group_by": ["department"], "kind": "subtotal"},
                         {"group_by": [], "kind": "grand_total"}])
    r = _compile(unit)
    assert r.coverage == sockets.TRANSLATED, r.reason
    rows = [x for x in FACTS if x["status"] == "Returned" and x["channel"] == "ONLINE"]
    dept = {x["order_id"]: DEPT_OF_PRODUCT.get(x["product_key"]) for x in rows}
    got = _run(con, r, 2)
    for (d, reg), vals in got.items():
        mine = _sum([x for x in rows if dept[x["order_id"]] == d
                     and REGION.get(x["customer_key"]) == reg])
        assert vals == pytest.approx((mine, mine, mine, mine)), (d, reg)
    sub = {e["kind"]: e for e in r.totals}
    got = _run(con, B.Result() if False else type("R", (), {"sql": sub["subtotal"]["sql"]}), 1)
    for (d,), vals in got.items():
        mine = _sum([x for x in rows if dept[x["order_id"]] == d])
        assert vals == pytest.approx((-mine, mine, mine, mine)), d
    got = _run(con, type("R", (), {"sql": sub["grand_total"]["sql"]}))
    total = _sum(rows)
    # Two departments and the blank one: not one value; the visual filters one channel.
    assert got[()] == pytest.approx((-total, None, total, total))


def test_treatas_of_values_is_a_filter_that_replaces_the_visual_s(con):
    """Seen live: CALCULATE([Sales], TREATAS({"ONLINE", "STORE"}, fact_sales[channel])) is the
    same on every channel row (the visual's channel is replaced); on a dimension column it
    reaches the fact through the relationship."""
    r = _compile(_unit([("two", "CALCULATE ( [Sales], TREATAS ( { \"ONLINE\", \"STORE\" }, "
                               "fact_sales[channel] ) )"),
                        ("sport", "CALCULATE ( [Sales], TREATAS ( { \"Sport\" }, "
                                  "dim_category[department] ) )")], ["status"]))
    assert r.coverage == sockets.TRANSLATED, r.reason
    got = _run(con, r, 1)
    for st in ("Complete", "Returned"):
        rows = [x for x in FACTS if x["status"] == st]
        assert got[(st,)] == pytest.approx((
            _sum([x for x in rows if x["channel"] in ("ONLINE", "STORE")]),
            _sum([x for x in rows if DEPT_OF_PRODUCT.get(x["product_key"]) == "Sport"])))
    r = _compile(_unit([("two", "CALCULATE ( [Sales], TREATAS ( { \"ONLINE\", \"STORE\" }, "
                               "fact_sales[channel] ) )")], ["channel"]))
    want = _sum([x for x in FACTS if x["channel"] in ("ONLINE", "STORE")])
    got = _run(con, r, 1)
    assert len(got) == 3 and all(v == pytest.approx((want,)) for v in got.values())


# ------------------------------------------------------------------ OFFSET / INDEX / WINDOW
def test_offset_index_and_window_over_the_members_of_a_column(con):
    """Each year of the date table is a member (one with no sales keeps its place): OFFSET(-1)
    is the previous year's sales, INDEX(1) the first year's, WINDOW(1, ABS, 0, REL) the running
    total, all per channel; a year whose own sales are blank still shows its previous one."""
    rel = "ALLSELECTED ( dim_date[year] ), ORDERBY ( dim_date[year] )"
    unit = _unit([("prev", f"CALCULATE ( [Sales], OFFSET ( -1, {rel} ) )"),
                  ("first", f"CALCULATE ( [Sales], INDEX ( 1, {rel} ) )"),
                  ("running", f"CALCULATE ( [Sales], WINDOW ( 1, ABS, 0, REL, {rel} ) )"),
                  ("last", f"CALCULATE ( [Sales], INDEX ( -1, {rel} ) )"),
                  ("s", "[Sales]")], ["channel", "year"], [FACT, DATE])
    r = _compile(unit)
    assert r.coverage == sockets.TRANSLATED, r.reason
    got = _run(con, r, 2)
    years = sorted({y for _d, y, _m in ROWS["dates"]})
    for ch in ("ONLINE", "STORE", None):
        per = {y: _sum([x for x in FACTS if x["channel"] == ch and x["order_date"].year == y])
               for y in years}
        run = 0.0
        for i, y in enumerate(years):
            run = run + (per[y] or 0)
            prev = per[years[i - 1]] if i else None
            want = (prev, per[years[0]], run if any(per[z] for z in years[:i + 1]) else None,
                    per[years[-1]], per[y])
            if all(v is None for v in want):
                assert (ch, y) not in got
                continue
            assert got[(ch, y)] == pytest.approx(want), (ch, y)


def test_a_member_iterator_by_a_folded_text_column_is_one_row_per_value(con):
    """'North', 'north' and 'North ' are one region in the model (seen live): the customers of
    all three are averaged together."""
    u = _unit([("x", "AVERAGEX ( dim_customer, COUNTROWS ( RELATEDTABLE ( fact_sales ) ) )")],
              ["region"], [CUST])
    r = B.compile_unit(u, RULES, "duckdb", columns=COLS, measures=MEASURES, table_of=TABLE_OF,
                       types=TYPES, model_graph=GRAPH, text_key=True)
    got = {_key(k[0]): v for k, v in _run(con, r, 1).items()}
    per: dict = {}
    for x in FACTS:
        if x["customer_key"] in REGION:
            per.setdefault(x["customer_key"], 0)
            per[x["customer_key"]] += 1
    by: dict = {}
    for k, n in per.items():
        by.setdefault(_key(REGION[k]), []).append(n)
    assert got == {k: (pytest.approx(sum(v) / len(v)),) for k, v in by.items()}


def test_topn_as_a_calculate_filter_sums_the_top_members(con):
    """Seen live: CALCULATE([Sales], TOPN(n, ALL(column), [Sales][, ASC])) is the sales of the n
    members with the most (fewest) sales in the row's other filters, a blank member ranked as
    0 and ties kept; the same on every row that groups by the column."""
    unit = _unit([("top2", "CALCULATE ( [Sales], TOPN ( 2, ALL ( dim_customer[region] ), "
                           "[Sales] ) )"),
                  ("bottom1", "CALCULATE ( [Sales], TOPN ( 1, ALL ( dim_customer[region] ), "
                              "[Sales], ASC ) )")], ["status"])
    r = _compile(unit)
    assert r.coverage == sockets.TRANSLATED, r.reason
    got = _run(con, r, 1)
    regions = set(REGION.values())
    for st in ("Complete", "Returned"):
        rows = [x for x in FACTS if x["status"] == st]
        vals = {reg: _sum([x for x in rows if REGION.get(x["customer_key"]) == reg])
                for reg in regions | {None}}
        def top(n, desc=True):
            keep = [k for k in vals if _rank(vals, k, desc=desc) <= n]
            return _sum([x for x in rows if REGION.get(x["customer_key"]) in keep]) \
                if any(vals[k] is not None for k in keep) else None
        assert got[(st,)] == pytest.approx((top(2), top(1, desc=False))), st


# ------------------------------------------------------------------ calculation groups
_TIME_CALC = {"time calc": {"column": "calc", "items": [
    {"name": "Current", "expression": "SELECTEDMEASURE ( )"},
    {"name": "YTD", "expression": "CALCULATE ( SELECTEDMEASURE ( ), DATESYTD ( "
                                  "dim_date[date_key] ) )"},
    {"name": "Online", "expression": "CALCULATE ( SELECTEDMEASURE ( ), fact_sales[channel] = "
                                     "\"ONLINE\" )"},
    {"name": "Named", "expression": "IF ( ISSELECTEDMEASURE ( [s] ), SELECTEDMEASURE ( ) )"}]}}


def test_a_calculation_group_on_a_visual_is_one_statement_per_item(con):
    unit = _unit([("s", "[Sales]")], ["year", "calc"], [DATE, "time calc"])
    r = B._calculation_items(unit, _TIME_CALC, _compile, RULES, "duckdb")
    assert r.coverage == sockets.TRANSLATED, r.reason
    got = _run(con, r, 2)
    online = [x for x in FACTS if x["channel"] == "ONLINE"]
    for y in (2023, 2024, 2025):
        rows = [x for x in FACTS if x["order_date"].year == y]
        assert got[(y, "Current")] == pytest.approx((_sum(rows),))
        assert got[(y, "Named")] == pytest.approx((_sum(rows),))
        assert got[(y, "Online")] == pytest.approx((_sum([x for x in online
                                                         if x["order_date"].year == y]),))
        # The year to date of a whole year is the year.
        assert got[(y, "YTD")] == pytest.approx((_sum(rows),))
    # One item kept by the visual's filter, not on the visual: that item on every measure.
    unit = _unit([("s", "[Sales]")], ["year"], [DATE], filters=[
        {"column": "calc", "table": "time calc", "op": "in", "value": ["Online"]}])
    r = B._calculation_items(unit, _TIME_CALC, _compile, RULES, "duckdb")
    assert _run(con, r, 1)[(2024,)] == pytest.approx(
        (_sum([x for x in online if x["order_date"].year == 2024]),))
    assert B._calculation_items(_unit([("s", "[Sales]")], ["year"], [DATE]), _TIME_CALC,
                                _compile, RULES, "duckdb") is None


def test_window_functions_on_a_row_with_no_current_member(con):
    """Seen live: on a total (or a visual not grouped by the relation) a window function is
    the union of the members each member's window reaches: OFFSET(-1) is every year but the
    last, INDEX(n) the n-th member, WINDOW(1, ABS, 0, REL) every year. The date table's
    blank member (the empty ship dates of its inactive relationship make one, seen live)
    comes first."""
    rel = "ALLSELECTED ( dim_date[year] ), ORDERBY ( dim_date[year] )"
    r = _compile(_unit([("prev", f"CALCULATE ( [Sales], OFFSET ( -1, {rel} ) )"),
                        ("second", f"CALCULATE ( [Sales], INDEX ( 3, {rel} ) )"),
                        ("running", f"CALCULATE ( [Sales], WINDOW ( 1, ABS, 0, REL, {rel} ) )")],
                       ["channel"]))
    assert r.coverage == sockets.TRANSLATED, r.reason
    got = _run(con, r, 1)
    years = sorted({y for _d, y, _m in ROWS["dates"]})
    for ch in ("ONLINE", "STORE"):
        rows = [x for x in FACTS if x["channel"] == ch]
        assert got[(ch,)] == pytest.approx((
            _sum([x for x in rows if x["order_date"].year != years[-1]]),
            _sum([x for x in rows if x["order_date"].year == years[1]]), _sum(rows))), ch


def test_a_calculation_group_column_the_unit_names_without_its_table(con):
    """A calculation group reads no warehouse table, so the unit may name its column with no
    table: the one calculation group holding that column is the one applied."""
    unit = _unit([("s", "[Sales]")], ["calc", "year"], [None, DATE], tables=[FACT, DATE],
                 filters=[{"column": "calc", "op": "in", "value": ["Current", "Online"]}])
    r = B._calculation_items(unit, _TIME_CALC, _compile, RULES, "duckdb")
    got = _run(con, r, 2)
    assert {k[0] for k in got} == {"Current", "Online"}
    assert got[("Current", 2024)] == pytest.approx(
        (_sum([x for x in FACTS if x["order_date"].year == 2024]),))


Tests = pytest.cases(globals())
