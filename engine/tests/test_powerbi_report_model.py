"""The Power BI report and model layer, from the files to the number, checked on rows.

A synthetic TMDL model and a PBIR report are written at test time, run through A1, A2 and A3
as an operator runs them, and every statement A3 writes is run on DuckDB over a small star
whose fact carries a NULL amount, a NULL date and a NULL customer, so a wrong reading shows up
as a wrong number:

* a column a visual aggregates (an IMPLICIT measure: Sum, Average, Count, Count (Distinct),
  Min, Max, Median, Standard deviation, Variance) is that aggregate, never a grouping column;
* a DAX calculated column used as a grouping column, as a filter, or inside a measure is its
  formula, with DAX's blank rules (`BLANK - 5` is -5; `BLANK >= 100` is FALSE);
* a level of a date column's auto date/time hierarchy (Year, Quarter, Month, Day) is that part
  of the date, a NULL date the blank member;
* a drill saved at one level groups by that level only;
* a calculated table is refused by name, never joined as a warehouse table;
* the legacy layout (a PBIP report.json, a .pbix's UTF-16 `Report/Layout`) gives the same
  visuals; TMDL keywords are read in any case.
"""
from __future__ import annotations

import plain_pytest as pytest

import json
import pathlib
import statistics
import zipfile

import duckdb

from metrics_agent.plugs.readers import pbix as X
from metrics_agent.plugs.readers import powerbi as P

DB = "syn_db"
FACT = f"{DB}.sales.fact_sales"
CUST = f"{DB}.sales.dim_customer"

# (order_id, customer_key, channel, amount, cost, qty, order_date)
FACT_ROWS = [
    (1, 1, "ONLINE", 150.0, 50.0, 2, "2024-01-15"),
    (2, 2, "ONLINE", 80.0, 30.0, 1, "2024-05-20"),
    (3, 3, "STORE", None, 5.0, 4, "2024-11-02"),
    (4, None, "STORE", 120.0, 60.0, 3, "2025-02-10"),
    (5, 1, "STORE", 40.0, 10.0, 5, None),
    (6, 2, None, 200.0, 90.0, 1, "2025-08-31"),
]
CUST_ROWS = [(1, "Retail"), (2, "Wholesale"), (3, "retail")]


def _m(table: str) -> str:
    return ("let\n"
            '\t\t\t\tSource = Snowflake.Databases("acct.snowflakecomputing.com", "WH"),\n'
            f'\t\t\t\tDb = Source{{[Name="{DB.upper()}",Kind="Database"]}}[Data],\n'
            '\t\t\t\tSch = Db{[Name="SALES",Kind="Schema"]}[Data],\n'
            f'\t\t\t\tT = Sch{{[Name="{table}",Kind="Table"]}}[Data]\n'
            "\t\t\tin\n\t\t\t\tT")


# Keywords in other cases on purpose: TMDL reads them case-insensitively.
FACT_TMDL = f"""table FACT_SALES

\tmeasure Sales = SUM(FACT_SALES[AMOUNT])
\tMeasure 'Total Margin' = SUM(FACT_SALES[Margin])

\tcolumn ORDER_ID
\t\tdataType: int64
\t\tsourceColumn: ORDER_ID
\tcolumn CUSTOMER_KEY
\t\tdataType: int64
\t\tsourceColumn: CUSTOMER_KEY
\tCOLUMN CHANNEL
\t\tDataType: string
\t\tSourceColumn: CHANNEL
\tcolumn AMOUNT
\t\tdataType: double
\t\tsummarizeBy: sum
\t\tsourceColumn: AMOUNT
\tcolumn COST
\t\tdataType: double
\t\tsourceColumn: COST
\tcolumn QTY
\t\tdataType: int64
\t\tsourceColumn: QTY
\tcolumn ORDER_DATE
\t\tdataType: dateTime
\t\tsourceColumn: ORDER_DATE
\tcolumn 'Price Band' = IF(FACT_SALES[AMOUNT] >= 100, "High", IF(ISBLANK(FACT_SALES[AMOUNT]), "Unknown", "Low"))
\t\tdataType: string
\tcolumn Margin = FACT_SALES[AMOUNT] - FACT_SALES[COST]
\t\tdataType: double

\tpartition FACT_SALES = m
\t\tmode: import
\t\tsource =
\t\t\t{_m("FACT_SALES")}
"""

CUST_TMDL = f"""table DIM_CUSTOMER

\tcolumn CUSTOMER_KEY
\t\tdataType: int64
\t\tisKey
\t\tsourceColumn: CUSTOMER_KEY
\tcolumn SEGMENT
\t\tdataType: string
\t\tsourceColumn: SEGMENT
\tcolumn Size = IF(DIM_CUSTOMER[CUSTOMER_KEY] > 1, "big", "small")
\t\tdataType: string
\tcolumn 'Is Retail' = IF(DIM_CUSTOMER[SEGMENT] = "RETAIL", "Yes", "No")
\t\tdataType: string

\tpartition DIM_CUSTOMER = m
\t\tmode: import
\t\tsource =
\t\t\t{_m("DIM_CUSTOMER")}
"""

CAL_TMDL = """table Calendar

\tcolumn Date
\t\tdataType: dateTime
\t\tsourceColumn: [Date]
\tcolumn Year = YEAR([Date])
\t\tdataType: int64

\tpartition Calendar = calculated
\t\tmode: import
\t\tsource = CALENDAR(DATE(2024, 1, 1), DATE(2025, 12, 31))
"""

RELS = """relationship fact_customer
\tfromColumn: FACT_SALES.CUSTOMER_KEY
\ttoColumn: DIM_CUSTOMER.CUSTOMER_KEY

relationship fact_calendar
\tfromColumn: FACT_SALES.ORDER_DATE
\ttoColumn: Calendar.Date
"""


def _col(table, prop):
    return {"Column": {"Expression": {"SourceRef": {"Entity": table}}, "Property": prop}}


def _proj(field, **kw):
    return {"field": field, **kw}


def _agg(prop, code, table="FACT_SALES"):
    return _proj({"Aggregation": {"Expression": _col(table, prop), "Function": code}})


def _meas(prop):
    return _proj({"Measure": {"Expression": {"SourceRef": {"Entity": "FACT_SALES"}},
                              "Property": prop}})


def _level(level, prop="ORDER_DATE"):
    return _proj({"HierarchyLevel": {"Expression": {"Hierarchy": {
        "Expression": {"PropertyVariationSource": {
            "Expression": {"SourceRef": {"Entity": "FACT_SALES"}},
            "Name": "Variation", "Property": prop}},
        "Hierarchy": "Date Hierarchy"}}, "Level": level}})


def _in(table, prop, values):
    return {"name": "f", "field": _col(table, prop), "type": "Categorical",
            "filter": {"Version": 2, "From": [{"Name": "x", "Entity": table, "Type": 0}],
                       "Where": [{"Condition": {"In": {
                           "Expressions": [{"Column": {"Expression": {
                               "SourceRef": {"Source": "x"}}, "Property": prop}}],
                           "Values": [[{"Literal": {"Value": f"'{v}'"}}] for v in values]}}}]}}


VISUALS = {
    # Only an implicit measure: before, no measure at all, and the card was dropped.
    "card_sum": ("card", {"Values": [_agg("AMOUNT", 0)]}, []),
    "table_aggs": ("tableEx", {"Values": [
        _proj(_col("FACT_SALES", "CHANNEL")), _agg("AMOUNT", 1), _agg("CUSTOMER_KEY", 2),
        _agg("ORDER_DATE", 3), _agg("ORDER_DATE", 4), _agg("ORDER_ID", 5), _agg("QTY", 6),
        _agg("AMOUNT", 7), _agg("AMOUNT", 8)]}, []),
    "bar_band": ("clusteredBarChart", {"Category": [_proj(_col("FACT_SALES", "Price Band"))],
                                       "Y": [_meas("Sales")]}, []),
    "card_high": ("card", {"Values": [_meas("Sales")]},
                  [_in("FACT_SALES", "Price Band", ["High"])]),
    "bar_margin": ("clusteredBarChart", {"Category": [_proj(_col("FACT_SALES", "CHANNEL"))],
                                         "Y": [_meas("Total Margin")]}, []),
    "bar_size": ("clusteredBarChart", {"Category": [_proj(_col("DIM_CUSTOMER", "Size"))],
                                       "Y": [_agg("AMOUNT", 0)]}, []),
    "bar_retail": ("clusteredBarChart", {"Category": [_proj(_col("DIM_CUSTOMER", "Is Retail"))],
                                         "Y": [_meas("Sales")]}, []),
    "line_year_quarter": ("lineChart", {"Category": [_level("Year"), _level("Quarter")],
                                        "Y": [_meas("Sales")]}, []),
    "line_month": ("lineChart", {"Category": [_level("Month")], "Y": [_meas("Sales")]}, []),
    "line_day": ("lineChart", {"Category": [_level("Day")], "Y": [_meas("Sales")]}, []),
    # Saved drilled up: the axis holds CHANNEL and the date, only CHANNEL active.
    "drill": ("clusteredColumnChart", {"Category": [
        _proj(_col("FACT_SALES", "CHANNEL"), active=True),
        _proj(_col("FACT_SALES", "ORDER_DATE"), active=False)], "Y": [_meas("Sales")]}, []),
    "bar_calendar": ("clusteredBarChart", {"Category": [_proj(_col("Calendar", "Year"))],
                                           "Y": [_meas("Sales")]}, []),
}


def _visual(vid, vtype, roles, filters):
    doc = {"name": vid, "visual": {"visualType": vtype, "query": {"queryState": {
        role: {"projections": projs} for role, projs in roles.items()}}}}
    if filters:
        doc["filterConfig"] = {"filters": filters}
    return doc


def write_model(root: pathlib.Path) -> pathlib.Path:
    d = root / "Synthetic Sales.SemanticModel"
    (d / "definition" / "tables").mkdir(parents=True)
    (d / "definition" / "model.tmdl").write_text("model Model\n\tculture: en-US\n", encoding="utf-8")
    (d / "definition" / "tables" / "FACT_SALES.tmdl").write_text(FACT_TMDL, encoding="utf-8")
    (d / "definition" / "tables" / "DIM_CUSTOMER.tmdl").write_text(CUST_TMDL, encoding="utf-8")
    (d / "definition" / "tables" / "Calendar.tmdl").write_text(CAL_TMDL, encoding="utf-8")
    (d / "definition" / "relationships.tmdl").write_text(RELS, encoding="utf-8")
    page = d / "definition" / "pages" / "p1"
    (page / "visuals").mkdir(parents=True)
    (d / "definition" / "pages" / "pages.json").write_text(json.dumps({"pageOrder": ["p1"]}), encoding="utf-8")
    (page / "page.json").write_text(json.dumps({"name": "p1", "displayName": "Overview"}), encoding="utf-8")
    for vid, (vtype, roles, filters) in VISUALS.items():
        (page / "visuals" / vid).mkdir()
        (page / "visuals" / vid / "visual.json").write_text(
            json.dumps(_visual(vid, vtype, roles, filters)), encoding="utf-8")
    return d


@pytest.fixture(scope="module")
def db():
    con = duckdb.connect()
    con.execute(f"ATTACH ':memory:' AS {DB}")
    con.execute(f"CREATE SCHEMA {DB}.sales")
    con.execute(f"CREATE TABLE {FACT} (order_id INT, customer_key INT, channel VARCHAR, "
                "amount DOUBLE, cost DOUBLE, qty INT, order_date DATE)")
    con.executemany(f"INSERT INTO {FACT} VALUES (?, ?, ?, ?, ?, ?, ?)", FACT_ROWS)
    con.execute(f"CREATE TABLE {CUST} (customer_key INT, segment VARCHAR)")
    con.executemany(f"INSERT INTO {CUST} VALUES (?, ?)", CUST_ROWS)
    yield con
    con.close()


@pytest.fixture(scope="module")
def compiled(tmp_path_factory):
    """A1 -> A2 -> A3 on the synthetic model, as an operator runs them: each visual's unit and
    its candidate (or its refusal)."""
    import os
    import subprocess
    import sys

    from engine_steps import Runner  # noqa: F401
    tmp = tmp_path_factory.mktemp("pbi_report_model")
    model = write_model(tmp)
    tables = tmp / "tables.txt"
    tables.write_text(f"{FACT}\n{CUST}\n", encoding="utf-8")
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
    return {"units": units, "cands": cands, "report": report, "run": r,
            "facts": r.read("bi_facts.json")}


def _sql(compiled, vid) -> str:
    c = compiled["cands"].get(vid)
    assert c is not None, (vid, sorted(compiled["cands"]),
                           json.dumps(compiled["report"], default=str)[:2000])
    return c["sql"]


def _rows(db, sql):
    return sorted(db.execute(sql).fetchall(), key=lambda r: tuple((x is None, str(x)) for x in r))


# ------------------------------------------------------------------ implicit measures
def test_an_implicit_measure_is_the_aggregate_never_a_grouping_column(compiled, db):
    u = compiled["units"]["card_sum"]
    assert [m["name"] for m in u["measures"]] == ["Sum of AMOUNT"] and u["group_by"] == []
    sql = _sql(compiled, "card_sum")
    assert "GROUP BY" not in sql
    assert _rows(db, sql) == [(590.0,)]


def test_every_implicit_function_code_compiles_to_its_aggregate(compiled, db):
    """The PBIR codes, per the semanticQuery schema: 1 Average, 2 Count (Distinct, blank not
    counted), 3 Min, 4 Max, 5 Count (non-blank), 6 Median, 7 Standard deviation and 8
    Variance (population forms)."""
    u = compiled["units"]["table_aggs"]
    assert u["group_by"] == ["CHANNEL"]
    names = {m["name"] for m in u["measures"]}
    assert names == {"Average of AMOUNT", "Count (Distinct) of CUSTOMER_KEY",
                     "Min of ORDER_DATE", "Max of ORDER_DATE", "Count of ORDER_ID",
                     "Median of QTY", "Standard deviation of AMOUNT", "Variance of AMOUNT"}
    sql = _sql(compiled, "table_aggs")
    cur = db.execute(sql)
    cols = [d[0] for d in cur.description]
    store = next(dict(zip(cols, r)) for r in cur.fetchall() if r[0] == "STORE")
    amounts = [120.0, 40.0]
    assert store["average_of_amount"] == pytest.approx(statistics.mean(amounts))
    # Distinct customers {3, NULL, 1}: the blank is not counted.
    assert store["count_distinct_of_customer_key"] == 2
    assert str(store["min_of_order_date"]) == "2024-11-02"        # the NULL date skipped
    assert str(store["max_of_order_date"]) == "2025-02-10"
    assert store["count_of_order_id"] == 3
    assert store["median_of_qty"] == pytest.approx(statistics.median([4, 3, 5]))
    assert store["standard_deviation_of_amount"] == pytest.approx(statistics.pstdev(amounts))
    assert store["variance_of_amount"] == pytest.approx(statistics.pvariance(amounts))


# ------------------------------------------------------------------ calculated columns
def test_a_calculated_column_as_a_grouping_column_is_its_formula(compiled, db):
    sql = _sql(compiled, "bar_band")
    assert '"Price Band"' not in sql and "t.Price" not in sql
    # NULL amount: BLANK >= 100 is FALSE, then ISBLANK -> Unknown, whose sum is BLANK: a row
    # the visual hides.
    assert _rows(db, sql) == [("High", 470.0), ("Low", 120.0)]


def test_a_filter_on_a_calculated_column_filters_by_its_formula(compiled, db):
    assert _rows(db, _sql(compiled, "card_high")) == [(470.0,)]


def test_a_measure_over_a_calculated_column_reads_blank_as_zero_in_minus(compiled, db):
    """`Margin = AMOUNT - COST`: on the row whose AMOUNT is blank DAX gives -COST, not blank."""
    sql = _sql(compiled, "bar_margin")
    assert _rows(db, sql) == [("ONLINE", 150.0), ("STORE", 85.0), (None, 110.0)]


def test_a_calculated_column_of_a_joined_dimension_reads_the_dimension(compiled, db):
    sql = _sql(compiled, "bar_size")
    assert "j1.CUSTOMER_KEY" in sql or "j1.customer_key" in sql.lower()
    # Customer 1 small (150+40), 2 and 3 big (80+200, NULL). The NULL customer is the blank
    # member: it has no row of the dimension, so its Size is blank, never the formula over a
    # blank key ("small", as BLANK > 1 is FALSE).
    assert _rows(db, sql) == [("big", 280.0), ("small", 190.0), (None, 120.0)]


def test_dax_compares_text_case_insensitively(compiled, db):
    """`SEGMENT = "RETAIL"` is TRUE for 'Retail' and 'retail' in DAX (seen live on a REGION
    column holding 'North' and 'north')."""
    sql = _sql(compiled, "bar_retail")
    assert "UPPER(" in sql
    # Customers 1 ('Retail') and 3 ('retail'): 150 + 40 + NULL; customer 2: 80 + 200.
    assert _rows(db, sql) == [("No", 280.0), ("Yes", 190.0), (None, 120.0)]


# ------------------------------------------------------------------ date levels
def test_auto_date_levels_are_parts_of_the_date(compiled, db):
    # The columns in name order: Quarter, then Year.
    assert _rows(db, _sql(compiled, "line_year_quarter")) == [
        ("Qtr 1", 2024, 150.0), ("Qtr 1", 2025, 120.0), ("Qtr 2", 2024, 80.0),
        ("Qtr 3", 2025, 200.0), (None, None, 40.0)]


def test_a_month_level_without_year_aggregates_across_years(compiled, db):
    assert _rows(db, _sql(compiled, "line_month")) == [
        ("August", 200.0), ("February", 120.0), ("January", 150.0), ("May", 80.0),
        (None, 40.0)]


def test_a_day_level_is_the_day_of_the_month(compiled, db):
    assert set(db.execute(_sql(compiled, "line_day")).fetchall()) == {
        (10, 120.0), (15, 150.0), (20, 80.0), (31, 200.0), (None, 40.0)}


# ------------------------------------------------------------------ drill, calculated table
def test_a_drill_saved_at_one_level_groups_by_that_level_only(compiled, db):
    assert compiled["units"]["drill"]["group_by"] == ["CHANNEL"]
    assert _rows(db, _sql(compiled, "drill")) == [("ONLINE", 230.0), ("STORE", 160.0),
                                                   (None, 200.0)]


def test_a_calculated_table_is_read_as_the_statement_of_its_rows(compiled, db):
    """A table the model computes (CALENDAR) reads no warehouse object: it is the statement of
    its rows (every date of 2024 and 2025), joined where the model relates it, never a
    `JOIN Calendar` naming a table no warehouse has. A fact row whose date the calendar does
    not hold (none here) or a blank date is the blank year."""
    cal = next(t for t in compiled["facts"]["tables"]
               if t.get("logical_name") == "Calendar")
    assert cal["source_lineage"]["object_kind"] == "statement" and not cal["source_lineage"][
        "reads"]
    sql = _sql(compiled, "bar_calendar")
    assert "JOIN Calendar" not in sql and "range(" in sql
    assert _rows(db, sql) == [(2024, 230.0), (2025, 320.0), (None, 40.0)]


def test_tmdl_keywords_are_read_in_any_case(compiled):
    fact = next(t for t in compiled["facts"]["tables"] if t["name"] == FACT)
    names = {c["name"] for c in fact["columns"]}
    assert "CHANNEL" in names
    assert any(m["name"] == "Total Margin" for m in compiled["facts"]["measures"])
    cal = next(t for t in compiled["facts"]["tables"] if t.get("logical_name", t["name"])
               == "Calendar")
    assert not (cal.get("source_lineage") or {}).get("object")


# ------------------------------------------------------------------ the legacy layout
def _legacy_layout() -> dict:
    """The PBIR-off report: one section, one visual whose config is a JSON STRING, with a
    prototypeQuery naming the fields by alias, plus one with only the queryRef."""
    proto = {"Version": 2, "From": [{"Name": "f", "Entity": "FACT_SALES", "Type": 0}],
             "Select": [
                 {"Column": {"Expression": {"SourceRef": {"Source": "f"}},
                             "Property": "CHANNEL"}, "Name": "FACT_SALES.CHANNEL"},
                 {"Aggregation": {"Expression": {"Column": {
                     "Expression": {"SourceRef": {"Source": "f"}}, "Property": "AMOUNT"}},
                     "Function": 1}, "Name": "Avg(FACT_SALES.AMOUNT)"},
                 {"Measure": {"Expression": {"SourceRef": {"Source": "f"}},
                              "Property": "Sales"}, "Name": "FACT_SALES.Sales"}]}
    vis1 = {"name": "vis1", "singleVisual": {
        "visualType": "clusteredBarChart",
        "projections": {"Category": [{"queryRef": "FACT_SALES.CHANNEL", "active": True}],
                        "Y": [{"queryRef": "Avg(FACT_SALES.AMOUNT)"}],
                        "Tooltips": [{"queryRef": "FACT_SALES.Sales"}]},
        "prototypeQuery": proto}}
    vis2 = {"name": "vis2", "singleVisual": {
        "visualType": "card", "projections": {"Values": [{"queryRef": "Sum(FACT_SALES.AMOUNT)"}]}}}
    return {"sections": [{"displayName": "Overview", "visualContainers": [
        {"config": json.dumps(vis1)}, {"config": json.dumps(vis2)}]}]}


def _legacy_units(usage, tables, measures):
    P.finish_usage(usage, tables, measures)
    return {u["visual_id"]: (u["measures"], u["columns"]) for u in usage}


def test_the_legacy_layout_reads_kinds_from_its_query_not_the_role(tmp_path):
    d = tmp_path / "legacy"
    d.mkdir()
    (d / "report.json").write_text(json.dumps(_legacy_layout()), encoding="utf-8")
    measures: list[dict] = [{"name": "Sales", "formula": "SUM(FACT_SALES[AMOUNT])"}]
    got = _legacy_units(P._parse_report(d, []), [], measures)
    # The Tooltips measure is a measure (the role name would have made it a column), the
    # aggregated AMOUNT is an Average, and the queryRef `Sum(FACT_SALES.AMOUNT)` is a Sum,
    # never a column called `AMOUNT)`.
    assert got == {"vis1": (["Average of AMOUNT", "Sales"], ["CHANNEL"]),
                   "vis2": (["Sum of AMOUNT"], [])}
    implicit = {m["name"]: m["formula"] for m in measures}
    assert implicit["Sum of AMOUNT"] == "SUM('FACT_SALES'[AMOUNT])"
    assert implicit["Average of AMOUNT"] == "AVERAGE('FACT_SALES'[AMOUNT])"


@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16", "utf-8"])
def test_a_pbix_with_a_legacy_layout_gives_the_same_visuals(tmp_path, encoding):
    """A .pbix saved with PBIR off holds `Report/Layout` (UTF-16 LE, no BOM, from Desktop):
    its visuals are read, the same as the layout on disk, never zero usage."""
    d = tmp_path / "disk"
    d.mkdir()
    (d / "report.json").write_text(json.dumps(_legacy_layout()), encoding="utf-8")
    on_disk = _legacy_units(P._parse_report(d, []), [], [])
    f = tmp_path / "legacy.pbix"
    with zipfile.ZipFile(f, "w") as z:
        z.writestr("Report/Layout", json.dumps(_legacy_layout()).encode(encoding))
        z.writestr("DataModel", b"\x00")
    assert _legacy_units(X.report_usage(f, []), [], []) == on_disk


def test_an_oversized_legacy_layout_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(X, "MAX_REPORT_ENTRY_BYTES", 64)
    f = tmp_path / "big.pbix"
    with zipfile.ZipFile(f, "w") as z:
        z.writestr("Report/Layout", json.dumps(_legacy_layout()).encode("utf-16-le"))
    with pytest.raises(X.PBIXError, match="cap"):
        X.report_usage(f, [])


def test_a_measure_the_model_does_not_define_is_refused_never_summed_as_a_column():
    """A visual can name a measure the extract lacks. With no formula and no aggregation it
    is not a column to sum: `SUM(t."Units Sold LY")` named no column and stopped the run."""
    from metrics_agent.lib import rules as R
    from metrics_agent.plugs.readers import bicompile as B
    from engine_steps import READER_DATA

    unit = {"unit_id": "u", "warehouse_tables": [FACT], "group_by": [], "filters": [],
            "top_n": None, "join_graph": [],
            "measures": [{"name": "Missing Measure", "formula": None,
                          "formula_language": None, "aggregation": None},
                         {"name": "Sum of AMOUNT", "formula": "SUM('FACT_SALES'[AMOUNT])",
                          "formula_language": "dax", "aggregation": None}]}
    res = B.compile_unit(unit, R.load(READER_DATA / "bi_compiler_rules.yml"), "duckdb")
    assert "Missing Measure" not in (res.sql or "") and "SUM(t.AMOUNT)" in res.sql
    assert "does not define it" in res.reason


def test_a_calculation_group_is_read_with_its_items_in_order(tmp_path):
    """TMDL `calculationGroup`: the column naming the items (`sourceColumn: Name`) and each
    item's DAX in ordinal order, which the compiler applies to the measures a visual shows."""
    from metrics_agent.plugs.readers import bicompile as B
    from metrics_agent.plugs.readers import powerbi as P
    d = write_model(tmp_path)
    (d / "definition" / "tables" / "Time Calc.tmdl").write_text(
        "table 'Time Calc'\n\n\tcalculationGroup\n\n"
        "\t\tcalculationItem PY = CALCULATE(SELECTEDMEASURE(), SAMEPERIODLASTYEAR(Calendar[Date]))\n"
        "\t\t\tordinal: 1\n\n"
        "\t\tcalculationItem Current = SELECTEDMEASURE()\n\t\t\tordinal: 0\n\n"
        "\tcolumn 'Time Calculation'\n\t\tdataType: string\n\t\tsourceColumn: Name\n"
        "\t\tsortByColumn: Ordinal\n\n"
        "\tcolumn Ordinal\n\t\tdataType: int64\n\t\tsourceColumn: Ordinal\n\n"
        "\tpartition 'Time Calc' = calculationGroup\n\t\tmode: import\n", encoding="utf-8")
    facts = P.parse(d)
    cg = next(t for t in facts["tables"] if t.get("logical_name") == "Time Calc"
              or t["name"] == "Time Calc")["calculation_group"]
    assert cg["column"] == "Time Calculation"
    assert [i["name"] for i in cg["items"]] == ["Current", "PY"]
    model = B.FormulaCompiler().prepare(facts)
    assert model["calc_groups"]["time calc"]["column"] == "time calculation"


def test_a_calculation_group_s_precedence_and_an_item_s_format_string_are_read(tmp_path):
    """`precedence:` under `calculationGroup` (the higher is applied around the lower) and an
    item's `formatStringDefinition` (metadata: how a value is shown, never the value)."""
    from metrics_agent.plugs.readers import bicompile as B
    from metrics_agent.plugs.readers import powerbi as P
    d = write_model(tmp_path)
    (d / "definition" / "tables" / "Scale.tmdl").write_text(
        "table Scale\n\n\tcalculationGroup\n\t\tprecedence: 10\n\n"
        "\t\tcalculationItem Plain = SELECTEDMEASURE()\n\t\t\tordinal: 0\n\n"
        "\t\tcalculationItem 'Per Order' = DIVIDE(SELECTEDMEASURE(), 3)\n\t\t\tordinal: 1\n"
        "\t\t\tformatStringDefinition = \"#,0.00\"\n\n"
        "\tcolumn 'Scale Calculation'\n\t\tdataType: string\n\t\tsourceColumn: Name\n\n"
        "\tcolumn Ordinal\n\t\tdataType: int64\n\t\tsourceColumn: Ordinal\n\n"
        "\tpartition Scale = calculationGroup\n\t\tmode: import\n", encoding="utf-8")
    facts = P.parse(d)
    cg = next(t for t in facts["tables"] if t.get("logical_name") == "Scale"
              or t["name"] == "Scale")["calculation_group"]
    assert cg["precedence"] == 10
    assert cg["items"][1] == {"name": "Per Order", "expression": "DIVIDE(SELECTEDMEASURE(), 3)",
                              "format_string": '"#,0.00"'}
    assert "format_string" not in cg["items"][0]
    model = B.FormulaCompiler().prepare(facts)
    assert model["calc_groups"]["scale"]["precedence"] == 10


Tests = pytest.cases(globals())
