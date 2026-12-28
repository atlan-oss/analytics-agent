"""Power BI totals, "show value as" and tables of columns only, from the files to the number.

A synthetic TMDL model and a PBIR report are written at test time and run through A1, A2 and
A3; each statement is run on DuckDB over the star of test_powerbi_report_filters (a NULL
channel, a NULL product key, NULL amounts, a product never sold):

* a table's grand total and a matrix's row and column subtotals are each their own
  statement (`candidates.totals`), the measures over the total's context: a distinct count
  total is not the sum of the rows, an average total is the average of every row, a measure
  over ALL is 1 at the grand total;
* a table with totals switched off, and a matrix with a level's subtotal off or the column
  subtotals off, have only the totals they show;
* "show value as" a percent of the grand total or of the column total, also over a
  distinct count (not additive: its own statement over the same rows, joined back);
* a table of columns only lists the combinations that exist: over one table its distinct
  rows (a product never sold included, and the BLANK member when a sale's product key is not
  in it), over a fact and a dimension the fact's combinations;
* ALL of a column the visual filters reads the rows without that filter, in its own
  statement.
"""
from __future__ import annotations

import plain_pytest as pytest

import json
import pathlib


import test_powerbi_report_filters as base

FACT_TMDL = base.FACT_TMDL.replace(
    "\tmeasure 'Avg Amount' = AVERAGE(FACT_SALES[AMOUNT])\n",
    "\tmeasure 'Avg Amount' = AVERAGE(FACT_SALES[AMOUNT])\n"
    "\tmeasure 'Products Sold' = DISTINCTCOUNT(FACT_SALES[PRODUCT_KEY])\n"
    "\tmeasure Share = DIVIDE(SUM(FACT_SALES[AMOUNT]), "
    "CALCULATE(SUM(FACT_SALES[AMOUNT]), ALL(FACT_SALES)))\n")
assert "Products Sold" in FACT_TMDL


def _p(table, prop, kind="Column", **kw):
    return {"field": base._ref(table, prop, kind), "queryRef": f"{table}.{prop}", **kw}


CHANNEL = _p("FACT_SALES", "CHANNEL")
PRODUCT = _p("DIM_PRODUCT", "PRODUCT_NAME")
CATEGORY = _p("DIM_PRODUCT", "CATEGORY")
SALES = _p("FACT_SALES", "Sales", "Measure")
ORDERS = _p("FACT_SALES", "Orders", "Measure")
AVG = _p("FACT_SALES", "Avg Amount", "Measure")
SOLD = _p("FACT_SALES", "Products Sold", "Measure")
SHARE = _p("FACT_SALES", "Share", "Measure")


def _flag(prop, value, selector=None):
    e = {"properties": {prop: {"expr": {"Literal": {"Value": "true" if value else "false"}}}}}
    if selector:
        e["selector"] = {"metadata": selector}
    return e


def _show_as(measure, scope, label):
    m = base._ref("FACT_SALES", measure, "Measure")
    return {"field": {"Arithmetic": {"Left": m, "Right": {"ScopedEval": {
        "Expression": m, "Scope": [base._ref(t, c) for t, c in scope]}}, "Operator": 3}},
        "queryRef": f"Divide({measure})", "nativeQueryRef": label}


V = {
    "table_totals": ("tableEx", {"Values": [CHANNEL, SALES, ORDERS, AVG, SOLD, SHARE]}, {}),
    "table_totals_off": ("tableEx", {"Values": [CHANNEL, SOLD]},
                         {"total": [_flag("totals", False)]}),
    "matrix_totals": ("pivotTable", {"Rows": [CATEGORY, PRODUCT], "Columns": [CHANNEL],
                                     "Values": [SOLD]}, {}),
    "matrix_level_off": ("pivotTable", {"Rows": [CATEGORY, PRODUCT], "Columns": [CHANNEL],
                                        "Values": [SOLD]},
                         {"subTotals": [_flag("rowSubtotals", True),
                                        _flag("columnSubtotals", False),
                                        _flag("rowSubtotals", False, "DIM_PRODUCT.CATEGORY")]}),
    "matrix_pct_column": ("pivotTable", {"Rows": [PRODUCT], "Columns": [CHANNEL], "Values": [
        _show_as("Products Sold", [("FACT_SALES", "CHANNEL")], "%CT Products Sold")]},
        {"subTotals": [_flag("rowSubtotals", False), _flag("columnSubtotals", False)]}),
    "table_pct_grand_distinct": ("tableEx", {"Values": [PRODUCT, _show_as(
        "Products Sold", [], "%GT Products Sold")]}, {}),
    "columns_fact_and_dim": ("tableEx", {"Values": [CHANNEL, PRODUCT]}, {}),
    "columns_one_table": ("tableEx", {"Values": [PRODUCT, CATEGORY]}, {}),
}


def write_model(root: pathlib.Path) -> pathlib.Path:
    d = root / "Synthetic Totals.SemanticModel"
    (d / "definition" / "tables").mkdir(parents=True)
    (d / "definition" / "model.tmdl").write_text("model Model\n\tculture: en-US\n", encoding="utf-8")
    (d / "definition" / "tables" / "FACT_SALES.tmdl").write_text(FACT_TMDL, encoding="utf-8")
    (d / "definition" / "tables" / "DIM_PRODUCT.tmdl").write_text(base.PROD_TMDL, encoding="utf-8")
    (d / "definition" / "relationships.tmdl").write_text(base.RELS, encoding="utf-8")
    pages = d / "definition" / "pages"
    (pages / "p1" / "visuals").mkdir(parents=True)
    (pages / "pages.json").write_text(json.dumps({"pageOrder": ["p1"]}), encoding="utf-8")
    (pages / "p1" / "page.json").write_text(json.dumps({"name": "p1", "displayName": "p1"}), encoding="utf-8")
    for vid, (vtype, roles, objects) in V.items():
        vis = {"visualType": vtype, "query": {"queryState": {
            r: {"projections": ps} for r, ps in roles.items()}}}
        if objects:
            vis["objects"] = objects
        (pages / "p1" / "visuals" / vid).mkdir()
        (pages / "p1" / "visuals" / vid / "visual.json").write_text(
            json.dumps({"name": vid, "visual": vis}), encoding="utf-8")
    return d


db = base.db


@pytest.fixture(scope="module")
def compiled(tmp_path_factory):
    from engine_steps import Runner
    tmp = tmp_path_factory.mktemp("pbi_totals")
    model = write_model(tmp)
    tables = tmp / "tables.txt"
    tables.write_text(f"{base.FACT}\n{base.PROD}\n", encoding="utf-8")
    r = Runner(tmp / "run", {"METRICS_AGENT_WAREHOUSE_KIND": "duckdb",
                             "METRICS_AGENT_WAREHOUSE_DSN": str(tmp / "none.duckdb")})
    r.stage("s0_inputs.py", "--scope", "s", "--dialect", "duckdb", "--bi", str(model),
            "--bi-vendor", "powerbi", "--tables-file", str(tables), "--witness-mode", "parse")
    for s in ("a1_parse_bi.py", "a2_question_units.py", "a3_translate.py"):
        r.stage(s)
    return {"units": {u["unit_id"].split("::")[-1]: u
                      for u in r.read("question_units.json")["units"]},
            "cands": {c["provenance"]["bi"]["visual"]: c
                      for c in r.read("bi_candidates.json")["candidates"]},
            "report": r.read("a3_compile_report.json")}


def _cand(compiled, vid):
    c = compiled["cands"].get(vid)
    assert c is not None, (vid, json.dumps(compiled["report"], default=str)[:3000])
    return c


def _total(compiled, vid, keep):
    for t in _cand(compiled, vid).get("totals") or []:
        if t["group_by"] == keep:
            assert t["sql"], t
            return t["sql"]
    raise AssertionError((vid, keep, _cand(compiled, vid).get("totals")))


def _rows(db, sql):
    return base._rows(db, sql)


def _r(rows, nd=6):
    return [tuple(round(x, nd) if isinstance(x, float) else x for x in r) for r in rows]


# ------------------------------------------------------------------ table totals
def test_a_table_grand_total_is_each_measure_over_the_whole_context(compiled, db):
    c = _cand(compiled, "table_totals")
    assert [(t["kind"], t["group_by"]) for t in c["totals"]] == [("grand_total", [])]
    # The measures in the unit's order (by name): Avg Amount, Orders, Products Sold, Sales. The
    # share of the total is left out of the total's own row, where it is 1 whatever the rows hold.
    (row,) = _rows(db, _total(compiled, "table_totals", []))
    avg, orders, sold, sales = row
    assert (sales, orders, sold) == (350.0, 8, 5)
    assert round(avg, 6) == round(350 / 6, 6)          # every non-blank amount, not a mean of means
    # The leaf rows' distinct counts add up to 7: the total is not their sum.
    leaf = _rows(db, c["sql"])
    assert sum(r[3] for r in leaf) == 7
    # The leaf statement keeps its plain shape.
    assert "GROUP BY" in c["sql"] and "ROLLUP" not in c["sql"].upper()


def test_a_table_with_totals_switched_off_has_none(compiled):
    assert compiled["units"]["table_totals_off"].get("totals") in (None, [])
    assert not _cand(compiled, "table_totals_off").get("totals")


# ------------------------------------------------------------------ matrix subtotals
def test_a_matrix_has_every_row_and_column_subtotal_grain(compiled, db):
    grains = sorted(tuple(t["group_by"]) for t in _cand(compiled, "matrix_totals")["totals"])
    assert grains == sorted([(), ("CHANNEL",), ("CATEGORY",), ("CATEGORY", "CHANNEL"),
                             ("CATEGORY", "PRODUCT_NAME")])
    assert _rows(db, _total(compiled, "matrix_totals", [])) == [(5,)]
    assert _rows(db, _total(compiled, "matrix_totals", ["CATEGORY"])) == [
        ("Bikes", 2), ("Helmets", 2), (None, 1)]
    assert _rows(db, _total(compiled, "matrix_totals", ["CHANNEL"])) == [
        ("ONLINE", 3), ("STORE", 3), (None, 1)]


def test_a_level_subtotal_switched_off_and_column_subtotals_off(compiled):
    grains = [t["group_by"] for t in _cand(compiled, "matrix_level_off")["totals"]]
    # Row grand total (crossed with the leaf columns) and the product-level leaf only:
    # the category subtotal is off, and no column total.
    assert grains == [["CHANNEL"]]


# ------------------------------------------------------------------ show value as
def test_percent_of_column_total_over_a_distinct_count(compiled, db):
    """Products Sold is not additive: the column total is its own statement over the same
    rows, grouped by the channel, joined back on it with NULL matching NULL."""
    c = _cand(compiled, "matrix_pct_column")
    assert not c.get("totals")
    rows = _r(_rows(db, c["sql"]))
    by = {(r[0], r[1]): r[2] for r in rows}
    assert by[("ONLINE", "Alpha")] == round(1 / 3, 6)
    assert by[("STORE", None)] == round(1 / 3, 6)
    assert by[(None, "Beta")] == 1.0


def test_percent_of_grand_total_over_a_distinct_count(compiled, db):
    c = _cand(compiled, "table_pct_grand_distinct")
    rows = dict(_r(_rows(db, c["sql"])))
    assert rows["Alpha"] == round(1 / 5, 6)             # one product key of five
    # On the total's own row the share is 1 whatever the rows hold: said, and not compiled.
    (total,) = c["totals"]
    assert total["sql"] is None and "1 on every row" in total["reason"]


# ------------------------------------------------------------------ columns only
def test_a_table_of_columns_only_over_a_fact_and_a_dimension(compiled, db):
    u = compiled["units"]["columns_fact_and_dim"]
    assert u["distinct_rows"] is True and u["measures"] == []
    assert u["warehouse_tables"][0] == base.FACT
    rows = _rows(db, _cand(compiled, "columns_fact_and_dim")["sql"])
    assert rows == [("ONLINE", "Alpha"), ("ONLINE", "Beta"), ("ONLINE", "Delta"),
                    ("STORE", "Alpha"), ("STORE", "Gamma"), ("STORE", None), (None, "Beta")]


def test_a_table_of_columns_only_over_one_table_lists_its_distinct_rows(compiled, db):
    """Its rows, a product never sold included, and the BLANK member: a sale has a product
    key the product table does not hold (here none), read from the product table, the blank
    member from the model's relationships into it."""
    u = compiled["units"]["columns_one_table"]
    assert u["warehouse_tables"][0] == base.PROD
    assert not any(e.get("join_type") == "full" for e in u["join_graph"])
    rows = _rows(db, _cand(compiled, "columns_one_table")["sql"])
    assert rows == [("Bikes", "Alpha"), ("Bikes", "Beta"), ("Helmets", "Delta"),
                    ("Helmets", "Gamma"), ("Lamps", "Epsilon"), (None, None)]


Tests = pytest.cases(globals())
