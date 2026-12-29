"""Power BI report filters and slicers, from the files to the number, checked on rows.

A synthetic TMDL model and a PBIR report are written at test time and run through A1, A2 and
A3 as an operator runs them; each statement A3 writes is run on DuckDB over a small star with
a NULL channel, a NULL amount, a NULL product key, a NULL date, a product never sold and two
products tied on sales, so a wrong reading shows up as a wrong number:

* a slicer's saved selection filters the other visuals on its page, except one whose
  interaction with it is set to none; the slicer is no question of its own;
* a basic filter selecting or excluding (Blank) keeps or drops the NULL rows;
* a comparison an empty cell passes when read as 0 or as the zero date (`AMOUNT < 60`,
  `ORDER_DATE <= 2024-03-31`) keeps the empty rows, as DAX compares a BLANK;
* contains / does not contain / starts with fold case; `Or`; is blank;
* a filter on a measure, or on a column aggregated there, is a HAVING at the visual's grain;
* a Top N keeps its members ranked within the visual's other filters, ties included, a member
  whose measure is BLANK never ranked, beside a legend and by a measure not on the visual;
* a row whose every measure is BLANK is hidden (a HAVING over the values); "show items with
  no data" lists every member of the grouping column, with the values where it has rows;
* a tuple filter (a hierarchy slicer's paths) keeps the selected combinations; a relative
  week counts from Sunday; a field of no known kind is refused by name; a relative date
  compiles to bounds from the current UTC time.
"""
from __future__ import annotations

import plain_pytest as pytest

import json
import pathlib

import duckdb

DB = "syn_db"
FACT = f"{DB}.sales.fact_sales"
PROD = f"{DB}.sales.dim_product"

# (order_id, product_key, channel, amount, qty, order_date)
FACT_ROWS = [
    (1, 1, "ONLINE", 100.0, 1, "2024-01-10"),
    (2, 1, "STORE", 50.0, 2, "2024-02-10"),
    (3, 2, "ONLINE", 100.0, 1, "2024-03-10"),
    (4, 2, None, 50.0, 3, "2024-04-10"),
    (5, 3, "STORE", None, 1, "2024-05-10"),
    (6, 4, "ONLINE", 30.0, -12, None),
    (7, None, "STORE", 20.0, 2, "2024-07-10"),
    (8, 3, "STORE", None, 2, "2024-08-10"),
]
# Alpha and Beta tie on sales (150); Gamma's sales are all BLANK; Epsilon is never sold.
PROD_ROWS = [(1, "Alpha", "Bikes"), (2, "Beta", "Bikes"), (3, "Gamma", "Helmets"),
             (4, "Delta", "Helmets"), (5, "Epsilon", "Lamps")]


def _m(table: str) -> str:
    return ("let\n"
            '\t\t\t\tSource = Snowflake.Databases("acct.snowflakecomputing.com", "WH"),\n'
            f'\t\t\t\tDb = Source{{[Name="{DB.upper()}",Kind="Database"]}}[Data],\n'
            '\t\t\t\tSch = Db{[Name="SALES",Kind="Schema"]}[Data],\n'
            f'\t\t\t\tT = Sch{{[Name="{table}",Kind="Table"]}}[Data]\n'
            "\t\t\tin\n\t\t\t\tT")


def _cols(*cols):
    return "".join(f"\tcolumn {c}\n\t\tdataType: {t}\n\t\tsourceColumn: {c}\n" for c, t in cols)


FACT_TMDL = (
    "table FACT_SALES\n\n"
    "\tmeasure Sales = SUM(FACT_SALES[AMOUNT])\n"
    "\tmeasure Orders = COUNTROWS(FACT_SALES)\n"
    "\tmeasure 'Avg Amount' = AVERAGE(FACT_SALES[AMOUNT])\n\n"
    + _cols(("ORDER_ID", "int64"), ("PRODUCT_KEY", "int64"), ("CHANNEL", "string"),
            ("AMOUNT", "double"), ("QTY", "int64"), ("ORDER_DATE", "dateTime"))
    + f"\n\tpartition FACT_SALES = m\n\t\tmode: import\n\t\tsource =\n\t\t\t{_m('FACT_SALES')}\n")
PROD_TMDL = (
    "table DIM_PRODUCT\n\n"
    + _cols(("PRODUCT_KEY", "int64"), ("PRODUCT_NAME", "string"), ("CATEGORY", "string"))
    + f"\n\tpartition DIM_PRODUCT = m\n\t\tmode: import\n\t\tsource =\n\t\t\t{_m('DIM_PRODUCT')}\n")
RELS = ("relationship fact_product\n\tfromColumn: FACT_SALES.PRODUCT_KEY\n"
        "\ttoColumn: DIM_PRODUCT.PRODUCT_KEY\n")


def _ref(table, prop, kind="Column", source=None):
    ref = {"Source": source} if source else {"Entity": table}
    return {kind: {"Expression": {"SourceRef": ref}, "Property": prop}}


def _proj(field, **kw):
    return {"field": field, "queryRef": "q", **kw}


def _lit(v):
    if v is None:
        return {"Literal": {"Value": "null"}}
    if isinstance(v, int):
        return {"Literal": {"Value": f"{v}L"}}
    if isinstance(v, float):
        return {"Literal": {"Value": f"{v}D"}}
    if isinstance(v, str) and v.startswith("datetime'"):
        return {"Literal": {"Value": v}}
    return {"Literal": {"Value": "'" + v.replace("'", "''") + "'"}}


def _filter(table, prop, cond, kind="Column", ftype="Advanced"):
    """A filter card on `table.prop` (a measure with kind='Measure'); `cond(x)` builds the
    condition over the field `x` read through the alias `x`."""
    x = _ref(table, prop, kind, source="x")
    return {"name": f"f_{prop}", "field": _ref(table, prop, kind), "type": ftype,
            "filter": {"Version": 2, "From": [{"Name": "x", "Entity": table, "Type": 0}],
                       "Where": [{"Condition": cond(x)}]}}


def _in(values):
    return lambda x: {"In": {"Expressions": [x], "Values": [[_lit(v)] for v in values]}}


def _not(c):
    return lambda x: {"Not": {"Expression": c(x)}}


def _cmp(kind, v):
    return lambda x: {"Comparison": {"ComparisonKind": kind, "Left": x, "Right": _lit(v)}}


def _text(op, v):
    return lambda x: {op: {"Left": x, "Right": _lit(v)}}


def _or(a, b):
    return lambda x: {"Or": {"Left": a(x), "Right": b(x)}}


def _now(*steps):
    """A clock expression: Now, then each ("add", n, unit) / ("span", unit) applied."""
    node = {"Now": {}}
    for st in steps:
        if st[0] == "add":
            node = {"DateAdd": {"Expression": node, "Amount": st[1], "TimeUnit": st[2]}}
        else:
            node = {"DateSpan": {"Expression": node, "TimeUnit": st[1]}}
    return node


def _between_now(lo, hi):
    return lambda x: {"Between": {"Expression": x, "LowerBound": lo, "UpperBound": hi}}


def _agg_filter(prop, code, cond):
    field = {"Aggregation": {"Expression": _ref("FACT_SALES", prop), "Function": code}}
    x = {"Aggregation": {"Expression": _ref("FACT_SALES", prop, source="x"), "Function": code}}
    return {"name": "f_agg", "field": field, "type": "Advanced",
            "filter": {"Version": 2, "From": [{"Name": "x", "Entity": "FACT_SALES", "Type": 0}],
                       "Where": [{"Condition": cond(x)}]}}


def _top_n(n, measure, direction=2):
    """A Top N filter card on DIM_PRODUCT.PRODUCT_NAME by `measure` (Direction 2 = DESC)."""
    sub = {"Subquery": {"Query": {
        "Version": 2,
        "From": [{"Name": "p", "Entity": "DIM_PRODUCT", "Type": 0},
                 {"Name": "f", "Entity": "FACT_SALES", "Type": 0}],
        "Select": [{**_ref("DIM_PRODUCT", "PRODUCT_NAME", source="p"), "Name": "field"}],
        "OrderBy": [{"Direction": direction,
                     "Expression": _ref("FACT_SALES", measure, "Measure", source="f")}],
        "Top": n}}}
    return {"name": "f_top", "field": _ref("DIM_PRODUCT", "PRODUCT_NAME"), "type": "TopN",
            "filter": {"Version": 2,
                       "From": [{"Name": "subquery", "Expression": sub, "Type": 2},
                                {"Name": "p", "Entity": "DIM_PRODUCT", "Type": 0}],
                       "Where": [{"Condition": {"In": {
                           "Expressions": [_ref("DIM_PRODUCT", "PRODUCT_NAME", source="p")],
                           "Table": {"SourceRef": {"Source": "subquery"}}}}}]}}


SALES = _proj(_ref("FACT_SALES", "Sales", "Measure"))
ORDERS = _proj(_ref("FACT_SALES", "Orders", "Measure"))
AVG = _proj(_ref("FACT_SALES", "Avg Amount", "Measure"))
PRODUCT = _proj(_ref("DIM_PRODUCT", "PRODUCT_NAME"))
CHANNEL = _proj(_ref("FACT_SALES", "CHANNEL"))


def _card(m, filters=()):
    return ("card", {"Values": [m]}, list(filters))


def _bar(cats, ms, filters=(), **state):
    return ("clusteredBarChart", {"Category": {"projections": list(cats), **state},
                                  "Y": {"projections": list(ms)}}, list(filters))


V = {
    "bar_with_blank": _bar([CHANNEL], [SALES], [_filter("FACT_SALES", "CHANNEL",
                                                        _in(["ONLINE", None]), "Column",
                                                        "Categorical")]),
    "bar_not_blank": _bar([CHANNEL], [SALES], [_filter("FACT_SALES", "CHANNEL",
                                                       _not(_in([None])), "Column",
                                                       "Categorical")]),
    "card_amount_lt": _card(ORDERS, [_filter("FACT_SALES", "AMOUNT", _cmp(3, 60.0))]),
    "card_qty_gte": _card(ORDERS, [_filter("FACT_SALES", "QTY", _cmp(2, -10))]),
    "card_before": _card(ORDERS, [_filter("FACT_SALES", "ORDER_DATE",
                                          _cmp(4, "datetime'2024-03-31T00:00:00'"))]),
    "card_amount_gt": _card(ORDERS, [_filter("FACT_SALES", "AMOUNT", _cmp(1, 60.0))]),
    "card_contains": _card(SALES, [_filter("DIM_PRODUCT", "PRODUCT_NAME",
                                           _text("Contains", "TA"))]),
    "card_not_contains": _card(SALES, [_filter("DIM_PRODUCT", "PRODUCT_NAME",
                                               _not(_text("Contains", "ta")))]),
    "card_starts": _card(SALES, [_filter("DIM_PRODUCT", "PRODUCT_NAME",
                                         _text("StartsWith", "al"))]),
    "card_or": _card(ORDERS, [_filter("FACT_SALES", "AMOUNT",
                                      _or(_cmp(1, 90.0), _cmp(3, 25.0)))]),
    "card_is_blank": _card(ORDERS, [_filter("FACT_SALES", "CHANNEL", _cmp(0, None))]),
    "table_sales_over": _bar([PRODUCT], [SALES], [_filter("FACT_SALES", "Sales", _cmp(1, 100.0),
                                                          "Measure")]),
    "table_agg_filter": _bar([CHANNEL], [ORDERS], [_agg_filter("AMOUNT", 0, _cmp(1, 60.0))]),
    "card_measure_filter": _card(SALES, [_filter("FACT_SALES", "Orders", _cmp(1, 100),
                                                 "Measure")]),
    "bar_top1": _bar([PRODUCT], [SALES], [_top_n(1, "Sales")]),
    "bar_top1_legend": _bar([PRODUCT, CHANNEL], [SALES], [_top_n(1, "Sales")]),
    "bar_top1_online": _bar([PRODUCT], [SALES], [_top_n(1, "Sales"),
                                                 _filter("FACT_SALES", "CHANNEL",
                                                         _in(["ONLINE"]), "Column",
                                                         "Categorical")]),
    "bar_bottom2": _bar([PRODUCT], [SALES], [_top_n(2, "Sales", direction=1)]),
    "bar_top_by_other": _bar([PRODUCT], [ORDERS], [_top_n(1, "Sales")]),
    "table_avg": _bar([PRODUCT], [AVG]),
    # "Show value as percent of grand total": Sales divided by Sales over an empty scope.
    "bar_pct_total": _bar([CHANNEL], [_proj({"Arithmetic": {
        "Left": _ref("FACT_SALES", "Sales", "Measure"),
        "Right": {"ScopedEval": {"Expression": _ref("FACT_SALES", "Sales", "Measure"),
                                 "Scope": []}},
        "Operator": 3}}, nativeQueryRef="%GT Sales")]),
    "table_show_all": _bar([PRODUCT], [SALES], showAll=True),
    "card_tuple": _card(SALES, [{"name": "f_t", "field": _ref("DIM_PRODUCT", "CATEGORY"),
                                 "type": "Tuple", "filter": {"Version": 2, "Where": [{
                                     "Condition": {"In": {
                                         "Expressions": [_ref("DIM_PRODUCT", "CATEGORY"),
                                                         _ref("DIM_PRODUCT", "PRODUCT_NAME")],
                                         "Values": [[_lit("Bikes"), _lit("Alpha")],
                                                    [_lit("Helmets"), _lit("Delta")]]}}}]}}]),
    "card_not_tuple": _card(SALES, [{"name": "f_t", "field": _ref("DIM_PRODUCT", "CATEGORY"),
                                     "type": "Tuple", "filter": {"Version": 2, "Where": [{
                                         "Condition": {"Not": {"Expression": {"In": {
                                             "Expressions": [_ref("DIM_PRODUCT", "CATEGORY"),
                                                             _ref("DIM_PRODUCT",
                                                                  "PRODUCT_NAME")],
                                             "Values": [[_lit("Bikes"), _lit("Alpha")]]}}}}}]}}]),
    "card_last_year": _card(ORDERS, [_filter("FACT_SALES", "ORDER_DATE", _between_now(
        _now(("add", -1, 3), ("span", 3)), _now(("add", -1, 3), ("span", 3))), ftype="RelativeDate")]),
    "card_last_week": _card(ORDERS, [_filter("FACT_SALES", "ORDER_DATE", _between_now(
        _now(("add", -1, 1), ("span", 1)), _now(("span", 0))), ftype="RelativeDate")]),
}

# A second page: a slicer on DIM_PRODUCT.CATEGORY saved with Bikes selected, a card it
# filters, one whose interaction with it is set to none, and a card with its own filter.
SLICER = {"name": "slicer_category", "visual": {
    "visualType": "slicer",
    "query": {"queryState": {"Values": {"projections": [
        _proj(_ref("DIM_PRODUCT", "CATEGORY"))]}}},
    "objects": {"general": [{"properties": {"filter": {"filter": {
        "Version": 2, "From": [{"Name": "d", "Entity": "DIM_PRODUCT", "Type": 0}],
        "Where": [{"Condition": {"In": {
            "Expressions": [_ref("DIM_PRODUCT", "CATEGORY", source="d")],
            "Values": [[_lit("Bikes")]]}}}]}}}}]}}}
SLICED = {"card_sliced": _card(SALES), "card_not_sliced": _card(SALES),
          "bar_sliced_channel": _bar([CHANNEL], [SALES], [_filter(
              "FACT_SALES", "CHANNEL", _in(["STORE"]), "Column", "Categorical")])}


def _visual(vid, vtype, roles, filters):
    qs = {role: (projs if isinstance(projs, dict) else {"projections": projs})
          for role, projs in roles.items()}
    doc = {"name": vid, "visual": {"visualType": vtype, "query": {"queryState": qs}}}
    if filters:
        doc["filterConfig"] = {"filters": filters}
    return doc


def write_model(root: pathlib.Path) -> pathlib.Path:
    d = root / "Synthetic Filters.SemanticModel"
    (d / "definition" / "tables").mkdir(parents=True)
    (d / "definition" / "model.tmdl").write_text("model Model\n\tculture: en-US\n", encoding="utf-8")
    (d / "definition" / "tables" / "FACT_SALES.tmdl").write_text(FACT_TMDL, encoding="utf-8")
    (d / "definition" / "tables" / "DIM_PRODUCT.tmdl").write_text(PROD_TMDL, encoding="utf-8")
    (d / "definition" / "relationships.tmdl").write_text(RELS, encoding="utf-8")
    pages = d / "definition" / "pages"
    pages.mkdir()
    (pages / "pages.json").write_text(json.dumps({"pageOrder": ["p1", "p2"]}), encoding="utf-8")
    for pid, visuals, extra in (
            ("p1", V, []),
            ("p2", SLICED, [SLICER])):
        (pages / pid / "visuals").mkdir(parents=True)
        meta = {"name": pid, "displayName": pid}
        if pid == "p2":
            meta["visualInteractions"] = [{"source": "slicer_category",
                                           "target": "card_not_sliced", "type": "NoFilter"}]
        (pages / pid / "page.json").write_text(json.dumps(meta), encoding="utf-8")
        for vid, (vtype, roles, filters) in visuals.items():
            (pages / pid / "visuals" / vid).mkdir()
            (pages / pid / "visuals" / vid / "visual.json").write_text(
                json.dumps(_visual(vid, vtype, roles, filters)), encoding="utf-8")
        for doc in extra:
            (pages / pid / "visuals" / doc["name"]).mkdir()
            (pages / pid / "visuals" / doc["name"] / "visual.json").write_text(json.dumps(doc), encoding="utf-8")
    return d


@pytest.fixture(scope="module")
def db():
    con = duckdb.connect()
    con.execute(f"ATTACH ':memory:' AS {DB}")
    con.execute(f"CREATE SCHEMA {DB}.sales")
    con.execute(f"CREATE TABLE {FACT} (order_id INT, product_key INT, channel VARCHAR, "
                "amount DOUBLE, qty INT, order_date DATE)")
    con.executemany(f"INSERT INTO {FACT} VALUES (?, ?, ?, ?, ?, ?)", FACT_ROWS)
    con.execute(f"CREATE TABLE {PROD} (product_key INT, product_name VARCHAR, category VARCHAR)")
    con.executemany(f"INSERT INTO {PROD} VALUES (?, ?, ?)", PROD_ROWS)
    yield con
    con.close()


@pytest.fixture(scope="module")
def compiled(tmp_path_factory):
    from engine_steps import Runner
    tmp = tmp_path_factory.mktemp("pbi_report_filters")
    model = write_model(tmp)
    tables = tmp / "tables.txt"
    tables.write_text(f"{FACT}\n{PROD}\n", encoding="utf-8")
    r = Runner(tmp / "run", {"METRICS_AGENT_WAREHOUSE_KIND": "duckdb",
                             "METRICS_AGENT_WAREHOUSE_DSN": str(tmp / "none.duckdb")})
    r.stage("s0_inputs.py", "--scope", "s", "--dialect", "duckdb", "--bi", str(model),
            "--bi-vendor", "powerbi", "--tables-file", str(tables), "--witness-mode", "parse")
    for s in ("a1_parse_bi.py", "a2_question_units.py", "a3_translate.py"):
        r.stage(s)
    units = {u["unit_id"].split("::")[-1]: u for u in r.read("question_units.json")["units"]}
    report = r.read("a3_compile_report.json")
    cands = {c["provenance"]["bi"]["visual"]: c
             for c in r.read("bi_candidates.json")["candidates"] if c.get("sql")}
    return {"units": units, "cands": cands, "report": report,
            "facts": r.read("bi_facts.json")}


def _sql(compiled, vid) -> str:
    c = compiled["cands"].get(vid)
    assert c is not None, (vid, sorted(compiled["cands"]),
                           json.dumps(compiled["report"], default=str)[:3000])
    return c["sql"]


def _rows(db, sql):
    return sorted(db.execute(sql).fetchall(), key=lambda r: tuple((x is None, str(x)) for x in r))


def _one(db, sql):
    rows = db.execute(sql).fetchall()
    return rows[0][0] if rows else None


# ------------------------------------------------------------------ slicers
def test_a_slicer_selection_filters_the_other_visuals_on_its_page(compiled, db):
    usage = {u["visual_id"]: u for u in compiled["facts"]["usage"]}
    assert "slicer_category" not in usage           # a slicer is no question of its own
    f = [x for x in usage["card_sliced"]["filters"] if x["scope"] == "slicer"]
    assert [(x["column"], x["op"], x["value"], x.get("table")) for x in f] == [
        ("category", "in", "Bikes", "DIM_PRODUCT")]
    assert _one(db, _sql(compiled, "card_sliced")) == 300.0
    # The slicer AND the visual's own filter: Bikes sold in STORE.
    assert _rows(db, _sql(compiled, "bar_sliced_channel")) == [("STORE", 50.0)]


def test_a_visual_whose_interaction_is_none_is_not_filtered_by_the_slicer(compiled, db):
    usage = {u["visual_id"]: u for u in compiled["facts"]["usage"]}
    assert not [x for x in usage["card_not_sliced"]["filters"] if x["scope"] == "slicer"]
    assert _one(db, _sql(compiled, "card_not_sliced")) == 350.0


# ------------------------------------------------------------------ basic and advanced filters
def test_a_basic_filter_selecting_blank_keeps_the_null_rows(compiled, db):
    assert _rows(db, _sql(compiled, "bar_with_blank")) == [("ONLINE", 230.0), (None, 50.0)]


def test_a_basic_filter_excluding_blank_drops_only_the_null_rows(compiled, db):
    assert _rows(db, _sql(compiled, "bar_not_blank")) == [("ONLINE", 230.0), ("STORE", 70.0)]


def test_a_comparison_a_blank_passes_as_zero_keeps_the_empty_rows(compiled, db):
    """DAX compares a BLANK as 0: `AMOUNT < 60` keeps the two rows with no amount."""
    sql = _sql(compiled, "card_amount_lt")
    assert "IS NULL" in sql
    assert _one(db, sql) == 6
    # `AMOUNT > 60`: a BLANK (0) does not pass, the plain comparison.
    assert _one(db, _sql(compiled, "card_amount_gt")) == 2


def test_a_negative_lower_bound_and_a_date_before_keep_their_blanks(compiled, db):
    assert _one(db, _sql(compiled, "card_qty_gte")) == 7          # -12 is out; no NULL qty
    # On or before 31 Mar 2024: three dated rows, and the undated one (the zero date).
    assert _one(db, _sql(compiled, "card_before")) == 4


def test_text_tests_fold_case_and_keep_blanks_out_or_in(compiled, db):
    assert _one(db, _sql(compiled, "card_contains")) == 180.0     # Beta, Delta
    # Not containing 'ta': Alpha, Gamma (BLANK) and the row with no product (its blank name).
    assert _one(db, _sql(compiled, "card_not_contains")) == 170.0
    assert _one(db, _sql(compiled, "card_starts")) == 150.0       # Alpha


def test_an_or_of_two_comparisons(compiled, db):
    # > 90: rows 1, 3; < 25: row 7 and the two BLANK amounts (0 < 25).
    assert _one(db, _sql(compiled, "card_or")) == 5


def test_is_blank_is_a_null_test(compiled, db):
    assert _one(db, _sql(compiled, "card_is_blank")) == 1


# ------------------------------------------------------------------ filters on measures
def test_a_filter_on_a_measure_is_a_having_at_the_visual_grain(compiled, db):
    sql = _sql(compiled, "table_sales_over")
    assert "HAVING" in sql
    assert _rows(db, sql) == [("Alpha", 150.0), ("Beta", 150.0)]


def test_a_filter_on_an_aggregated_column_is_a_having_on_that_aggregate(compiled, db):
    f = next(x for x in compiled["units"]["table_agg_filter"]["filters"])
    assert f["stage"] == "measure" and f["measure"] == "Sum of AMOUNT"
    assert f["column"] != "f_agg"
    assert _rows(db, _sql(compiled, "table_agg_filter")) == [("ONLINE", 3), ("STORE", 4)]


def test_a_measure_filter_on_a_card_tests_the_total(compiled, db):
    # Orders > 100 is false for the whole card: no row, the card is BLANK.
    assert _one(db, _sql(compiled, "card_measure_filter")) is None


# ------------------------------------------------------------------ Top N
def test_a_top_n_keeps_every_member_tied_with_the_nth(compiled, db):
    sql = _sql(compiled, "bar_top1")
    assert "RANK()" in sql and "LIMIT" not in sql
    assert _rows(db, sql) == [("Alpha", 150.0), ("Beta", 150.0)]


def test_a_top_n_with_a_legend_keeps_every_legend_row_of_its_members(compiled, db):
    # The columns in name order: CHANNEL, then PRODUCT_NAME.
    assert _rows(db, _sql(compiled, "bar_top1_legend")) == [
        ("ONLINE", "Alpha", 100.0), ("ONLINE", "Beta", 100.0), ("STORE", "Alpha", 50.0),
        (None, "Beta", 50.0)]


def test_a_top_n_ranks_within_the_visuals_other_filters(compiled, db):
    # ONLINE only: Alpha 100, Beta 100, Delta 30: the top 1 is the tie.
    assert _rows(db, _sql(compiled, "bar_top1_online")) == [("Alpha", 100.0), ("Beta", 100.0)]


def test_a_bottom_n_never_ranks_a_member_whose_measure_is_blank(compiled, db):
    # Ascending: the blank product (20) and Delta (30); Gamma's BLANK sales are not ranked.
    assert _rows(db, _sql(compiled, "bar_bottom2")) == [("Delta", 30.0), (None, 20.0)]


def test_a_top_n_by_a_measure_not_on_the_visual(compiled, db):
    assert _rows(db, _sql(compiled, "bar_top_by_other")) == [("Alpha", 2), ("Beta", 2)]


# ------------------------------------------------------------------ blank rows
def test_a_visual_that_hides_blank_rows_leaves_them_out_of_the_statement(compiled, db):
    """The visual leaves out a row whose every measure is BLANK (Gamma: an average of BLANK
    amounts): the statement keeps only the rows where a value is not NULL, a HAVING over the
    statement's own value expressions."""
    assert compiled["units"]["table_avg"]["blank_rows"] == "hidden"
    sql = _sql(compiled, "table_avg")
    assert "HAVING (AVG(" in sql and "IS NOT NULL)" in sql
    assert _rows(db, sql) == [("Alpha", 75.0), ("Beta", 75.0), ("Delta", 30.0), (None, 20.0)]


def test_hiding_blank_rows_is_not_read_as_a_filter_on_the_population(compiled):
    from metrics_agent.lib import sqlshape
    feat = sqlshape.extract_feat(sqlshape.parse(_sql(compiled, "table_avg"), "duckdb"), [])
    assert not feat["filters"], feat["filters"]


def test_show_items_with_no_data_lists_every_member(compiled, db):
    """Every product, Epsilon (never sold) and Gamma (BLANK sales) included, the blank
    product of the unmatched fact row too, each with its value where it has rows."""
    assert compiled["units"]["table_show_all"]["blank_rows"] == "shown"
    assert _rows(db, _sql(compiled, "table_show_all")) == [
        ("Alpha", 150.0), ("Beta", 150.0), ("Delta", 30.0), ("Epsilon", None),
        ("Gamma", None), (None, 20.0)]


# ------------------------------------------------------------------ tuples, relative dates
def test_a_tuple_filter_keeps_the_selected_combinations(compiled, db):
    f = next(x for x in compiled["units"]["card_tuple"]["filters"] if x["op"] == "tuple")
    assert [c["column"] for c in f["value"]["columns"]] == ["category", "product_name"]
    assert f["value"]["rows"] == [["Bikes", "Alpha"], ["Helmets", "Delta"]]
    assert _one(db, _sql(compiled, "card_tuple")) == 180.0          # Alpha 150 + Delta 30
    # Not (Bikes, Alpha): every other row, the unmatched one (NULL product) included.
    assert _one(db, _sql(compiled, "card_not_tuple")) == 200.0


def test_a_relative_date_compiles_to_bounds_from_the_current_utc_time(compiled, db):
    sql = _sql(compiled, "card_last_year")
    assert "timezone('UTC'" in sql and "DATE_TRUNC('year'" in sql
    assert ">=" in sql and " < " in sql
    year = db.execute("SELECT EXTRACT(year FROM CAST(timezone('UTC', current_timestamp) "
                      "AS TIMESTAMP))").fetchone()[0] - 1
    want = sum(1 for r in FACT_ROWS if r[5] and int(r[5][:4]) == year) or None
    assert _one(db, sql) == want


def test_a_relative_week_counts_from_sunday(compiled, db):
    f = next(x for x in compiled["units"]["card_last_week"]["filters"])
    assert f["value"]["week_start"] == "sunday"
    sql = _sql(compiled, "card_last_week")
    assert "ISODOW(" in sql and "- 7 + 7, 7)" in sql
    # From the Sunday of last week to today: the start is a Sunday, 7 to 13 days back.
    start = db.execute("SELECT " + sql.split(">= ", 1)[1].split(" AND ", 1)[0]).fetchone()[0]
    assert start.isoweekday() == 7


def test_show_value_as_percent_of_grand_total_is_the_share_of_the_visual_total(compiled, db):
    """Sales divided by Sales over an empty scope: each channel's share of the visual's
    total (350), named as the report labels it, never the bare measure."""
    u = compiled["units"]["bar_pct_total"]
    assert [m["name"] for m in u["measures"]] == ["%GT Sales"]
    rows = _rows(db, _sql(compiled, "bar_pct_total"))
    assert [(k, round(v, 6)) for k, v in rows] == [
        ("ONLINE", round(230 / 350, 6)), ("STORE", round(70 / 350, 6)),
        (None, round(50 / 350, 6))]


Tests = pytest.cases(globals())
