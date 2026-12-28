"""A what-if parameter, from the files to the number, checked on rows.

A what-if parameter is a calculated table of a number series (GENERATESERIES) that no
relationship reaches, read through `SELECTEDVALUE(T[c], fallback)`. Seen live (executeQueries
on a Desktop-shaped model): one value selected is that value; none, several, or a value the
series does not hold is the fallback (BLANK without one); a visual grouped by the column shows
one row per value; MAX / MIN / HASONEVALUE / ISFILTERED / COUNTROWS read the rows the filters
leave. A synthetic TMDL model and a PBIR report are run through A1, A2 and A3, and each
statement is run on DuckDB. Every name and value here is synthetic.
"""
from __future__ import annotations

import plain_pytest as pytest

import json
import pathlib

import duckdb

from test_dax_semantics import con  # noqa: F401 - the synthetic star, a fixture

from metrics_agent.plugs.readers import daxtables as D
from metrics_agent.plugs.readers import fixedtables as F

DB = "syn_db"
FACT = f"{DB}.sales.fact_sales"
FACT_ROWS = [(1, "ONLINE", 150.0), (2, "ONLINE", 80.0), (3, "STORE", None), (4, "STORE", 120.0),
             (5, None, 40.0), (6, "STORE", 600.0)]
SALES = sum(a for _o, _c, a in FACT_ROWS if a is not None)


def _m(table: str) -> str:
    return ("let\n"
            '\t\t\t\tSource = Snowflake.Databases("acct.snowflakecomputing.com", "WH"),\n'
            f'\t\t\t\tDb = Source{{[Name="{DB.upper()}",Kind="Database"]}}[Data],\n'
            '\t\t\t\tSch = Db{[Name="SALES",Kind="Schema"]}[Data],\n'
            f'\t\t\t\tT = Sch{{[Name="{table}",Kind="Table"]}}[Data]\n'
            "\t\t\tin\n\t\t\t\tT")


FACT_TMDL = f"""table FACT_SALES

\tmeasure Sales = SUM(FACT_SALES[AMOUNT])
\tmeasure 'Net Sales' = [Sales] * (1 - [Discount Value])
\tmeasure 'Net No Default' = [Sales] * (1 - [Discount Pick])
\tmeasure 'Net Line Sum' = SUMX(FACT_SALES, FACT_SALES[AMOUNT] * (1 - [Discount Value]))
\tmeasure 'Big Sales' = VAR t = [Threshold Value] RETURN CALCULATE([Sales], FACT_SALES[AMOUNT] > t)
\tmeasure 'Probe' = IF(HASONEVALUE('Discount'[Discount]), 1, 0) + 10 * IF(ISFILTERED('Discount'[Discount]), 1, 0) + 100 * COUNTROWS('Discount') + 1000 * MAX('Discount'[Discount])

\tcolumn ORDER_ID
\t\tdataType: int64
\t\tsourceColumn: ORDER_ID
\tcolumn CHANNEL
\t\tdataType: string
\t\tsourceColumn: CHANNEL
\tcolumn AMOUNT
\t\tdataType: double
\t\tsourceColumn: AMOUNT

\tpartition FACT_SALES = m
\t\tmode: import
\t\tsource =
\t\t\t{_m("FACT_SALES")}
"""

DISCOUNT_TMDL = """table Discount

\tmeasure 'Discount Value' = SELECTEDVALUE('Discount'[Discount], 0.1)
\tmeasure 'Discount Pick' = SELECTEDVALUE('Discount'[Discount])

\tcolumn Discount
\t\tdataType: decimal
\t\tformatString: 0%
\t\tsourceColumn: [Value]
\t\textendedProperty ParameterMetadata =
\t\t\t{
\t\t\t  "version": 0
\t\t\t}

\tpartition Discount = calculated
\t\tmode: import
\t\tsource = GENERATESERIES(0, 0.5, 0.05)
"""

THRESHOLD_TMDL = """table Threshold

\tmeasure 'Threshold Value' = SELECTEDVALUE(Threshold[Threshold], 100)

\tcolumn Threshold
\t\tdataType: int64
\t\tsourceColumn: [Value]

\tpartition Threshold = calculated
\t\tmode: import
\t\tsource = GENERATESERIES(0, 1000, 100)
"""

# A series longer than a widget's variants may be (policy bi.max_variants_per_widget: 12).
STEPS_TMDL = """table Steps

\tcolumn Step
\t\tdataType: int64
\t\tsourceColumn: [Value]

\tpartition Steps = calculated
\t\tmode: import
\t\tsource = GENERATESERIES(1, 20, 1)
"""


def _col(table, prop):
    return {"Column": {"Expression": {"SourceRef": {"Entity": table}}, "Property": prop}}


def _meas(table, prop):
    return {"field": {"Measure": {"Expression": {"SourceRef": {"Entity": table}},
                                  "Property": prop}}}


def _in(table, prop, values):
    return {"name": "f", "field": _col(table, prop), "type": "Categorical",
            "filter": {"Version": 2, "From": [{"Name": "x", "Entity": table, "Type": 0}],
                       "Where": [{"Condition": {"In": {
                           "Expressions": [{"Column": {"Expression": {
                               "SourceRef": {"Source": "x"}}, "Property": prop}}],
                           "Values": [[{"Literal": {"Value": v}}] for v in values]}}}]}}


NET = [_meas("FACT_SALES", "Net Sales")]
VISUALS = {
    "card_none": ("card", {"Values": NET}, []),
    "card_one": ("card", {"Values": NET}, [_in("Discount", "Discount", ["0.2M"])]),
    "card_two": ("card", {"Values": NET}, [_in("Discount", "Discount", ["0.2M", "0.3M"])]),
    "card_off_series": ("card", {"Values": NET}, [_in("Discount", "Discount", ["0.7M"])]),
    "bar_channel": ("clusteredBarChart", {
        "Category": [{"field": _col("FACT_SALES", "CHANNEL")}],
        "Y": [_meas("FACT_SALES", m) for m in ("Net Sales", "Net No Default",
                                                "Net Line Sum", "Big Sales")]},
        [_in("Discount", "Discount", ["0.25M"]), _in("Threshold", "Threshold", ["300L"])]),
    "table_by_discount": ("tableEx", {"Values": [{"field": _col("Discount", "Discount")}] + NET},
                          [_in("Discount", "Discount", ["0.1M", "0.2M"])]),
    "table_by_step": ("tableEx", {"Values": [{"field": _col("Steps", "Step")},
                                             _meas("FACT_SALES", "Sales")]}, []),
    "card_probe_none": ("card", {"Values": [_meas("FACT_SALES", "Probe")]}, []),
    "card_probe_one": ("card", {"Values": [_meas("FACT_SALES", "Probe")]},
                       [_in("Discount", "Discount", ["0.3M"])]),
}


def _visual(vid, vtype, roles, filters):
    doc = {"name": vid, "visual": {"visualType": vtype, "query": {"queryState": {
        role: {"projections": projs} for role, projs in roles.items()}}}}
    if filters:
        doc["filterConfig"] = {"filters": filters}
    return doc


def write_model(root: pathlib.Path) -> pathlib.Path:
    d = root / "Synthetic WhatIf.SemanticModel"
    (d / "definition" / "tables").mkdir(parents=True)
    (d / "definition" / "model.tmdl").write_text("model Model\n\tculture: en-US\n", encoding="utf-8")
    (d / "definition" / "tables" / "FACT_SALES.tmdl").write_text(FACT_TMDL, encoding="utf-8")
    (d / "definition" / "tables" / "Discount.tmdl").write_text(DISCOUNT_TMDL, encoding="utf-8")
    (d / "definition" / "tables" / "Threshold.tmdl").write_text(THRESHOLD_TMDL, encoding="utf-8")
    (d / "definition" / "tables" / "Steps.tmdl").write_text(STEPS_TMDL, encoding="utf-8")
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
    con.execute(f"CREATE TABLE {FACT} (order_id INT, channel VARCHAR, amount DOUBLE)")
    con.executemany(f"INSERT INTO {FACT} VALUES (?, ?, ?)", FACT_ROWS)
    yield con
    con.close()


@pytest.fixture(scope="module")
def compiled(tmp_path_factory):
    from engine_steps import Runner
    tmp = tmp_path_factory.mktemp("what_if")
    model = write_model(tmp)
    tables = tmp / "tables.txt"
    tables.write_text(f"{FACT}\n", encoding="utf-8")
    r = Runner(tmp / "run", {"METRICS_AGENT_WAREHOUSE_KIND": "duckdb",
                             "METRICS_AGENT_WAREHOUSE_DSN": str(tmp / "none.duckdb")})
    r.stage("s0_inputs.py", "--scope", "s", "--dialect", "duckdb", "--bi", str(model),
            "--bi-vendor", "powerbi", "--tables-file", str(tables), "--witness-mode", "parse")
    for s in ("a1_parse_bi.py", "a2_question_units.py", "a3_translate.py"):
        r.stage(s)
    cands = {c["provenance"]["bi"]["visual"]: c
             for c in r.read("bi_candidates.json")["candidates"] if c.get("sql")}
    return {"cands": cands, "report": r.read("a3_compile_report.json"),
            "facts": r.read("bi_facts.json"), "units": r.read("question_units.json")}


def _one(compiled, db, vid):
    c = compiled["cands"].get(vid)
    assert c is not None, (vid, json.dumps(compiled["report"], default=str)[:3000])
    return c, db.execute(c["sql"]).fetchall()


def test_the_reader_records_the_rows_a_series_fixes(compiled):
    t = next(t for t in compiled["facts"]["tables"] if t.get("logical_name") == "Discount")
    assert t["fixed_rows"] == {"columns": ["Value"],
                               "series": {"start": 0, "step": 0.05, "count": 11}}


@pytest.mark.parametrize("vid,discount,said", [
    ("card_none", 0.1, "no single value selected, so its fallback 0.1"),
    ("card_one", 0.2, "Discount[Discount] = 0.2"),
    ("card_two", 0.1, "no single value selected"),
    # A value the series does not hold leaves no row: the fallback (seen live).
    ("card_off_series", 0.1, "no value selected")])
def test_selectedvalue_is_the_one_value_left_or_the_fallback(compiled, db, vid, discount,
                                                             said):
    c, rows = _one(compiled, db, vid)
    assert rows[0][0] == pytest.approx(SALES * (1 - discount))
    assert any(said in g and "a person can pick another value" in g for g in c["gotchas"])


def test_a_parameter_inside_a_row_iterator_and_a_calculate_filter(compiled, db):
    """SUMX over the fact reading the parameter's measure (a constant: no context
    transition), a BLANK fallback (1 - BLANK is 1), and the parameter through a VAR in a
    CALCULATE filter (a measure there is an error in the BI tool itself)."""
    c, _rows = _one(compiled, db, "bar_channel")
    cur = db.execute(c["sql"])
    names = [d[0].lower() for d in cur.description]
    got = {r[0]: dict(zip(names[1:], r[1:])) for r in cur.fetchall()}
    for ch in ("ONLINE", "STORE", None):
        amts = [a for _o, c, a in FACT_ROWS if c == ch and a is not None]
        s = sum(amts)
        net, nnd, nls, big = (pytest.approx(s * 0.75), pytest.approx(s * 0.75),
                              pytest.approx(s * 0.75),
                              pytest.approx(sum(a for a in amts if a > 300) or None))
        row = got[ch]
        assert (row["net_sales"], row["net_no_default"], row["net_line_sum"]) == (net, nnd, nls)
        assert row["big_sales"] == big


def test_a_visual_grouped_by_the_parameter_shows_one_row_per_value(compiled, db):
    _c, rows = _one(compiled, db, "table_by_discount")
    assert sorted((float(v), n) for v, n in rows) == [
        (0.1, pytest.approx(SALES * 0.9)), (0.2, pytest.approx(SALES * 0.8))]


@pytest.mark.parametrize("vid,want", [
    # HASONEVALUE, ISFILTERED, COUNTROWS of the rows left, MAX of the values left.
    ("card_probe_none", 0 + 0 + 100 * 11 + 1000 * 0.5),
    ("card_probe_one", 1 + 10 + 100 * 1 + 1000 * 0.3)])
def test_the_other_reads_of_a_parameter_table(compiled, db, vid, want):
    _c, rows = _one(compiled, db, vid)
    assert rows[0][0] == pytest.approx(want)


def test_a_table_a_relationship_reaches_is_not_a_parameter():
    facts = {"tables": [{"name": "calculated.dax.bands__calculated", "logical_name": "Bands",
                         "columns": [{"name": "Band", "source_column": "Band"}],
                         "fixed_rows": {"columns": ["Band"], "rows": [["a"], ["b"]]}}]}
    assert F.index(facts, []) and not F.index(facts, [{"from_table": "FACT",
                                                       "to_table": "Bands"}])


@pytest.mark.parametrize("f,kept", [
    ({"op": "in", "value": ["b", "C"]}, ["b", "c"]), ({"op": "not_in", "value": ["a"]},
                                                     ["b", "c", None]),
    ({"op": "is_null"}, [None]), ({"op": "not_null"}, ["a", "b", "c"]),
    ({"op": "gt", "value": "a"}, ["b", "c"]), ({"op": "range", "value": {"min": "b"}},
                                             ["b", "c"])])
def test_the_filters_on_a_parameter_table_are_read_off_its_rows(f, kept):
    rows = ["a", "b", "c", None]
    assert [r for r in rows if F._passes(r, f)] == kept


def test_a_datatable_parameter_of_text():
    fr = D.fixed_rows('DATATABLE("Scenario", STRING, "Rate", DOUBLE, '
                      '{{"Low", 0.5}, {"High", 1.5}})')
    assert fr == {"columns": ["Scenario", "Rate"], "rows": [["Low", 0.5], ["High", 1.5]]}
    facts = {"tables": [{"name": "calculated.dax.s__calculated", "logical_name": "Scenario",
                         "columns": [{"name": "Scenario", "source_column": "Scenario"},
                                     {"name": "Rate", "source_column": "Rate"}],
                         "fixed_rows": fr}]}
    idx = F.index(facts, [])
    st = F._State(idx["scenario"], [r for r in idx["scenario"]["rows"] if r[0] == "High"],
                  {0}, set())
    from metrics_agent.plugs.readers import bicompile as B
    toks = B.tokenize("[S] * SELECTEDVALUE ( Scenario[Rate], 1 )")
    assert B._text_of(F.substitute(toks, {"scenario": st}, [])) == "[S] * 1.5"


def test_a_fallback_that_reads_another_parameter_is_written_in_too():
    """SELECTEDVALUE(A[x], SELECTEDVALUE(B[y], 1)) with two values of A left: the fallback
    is B's one value left, a literal, never a read of a table no relationship reaches."""
    from metrics_agent.plugs.readers import bicompile as B
    facts = {"tables": [
        {"name": "calculated.dax.a__calculated", "logical_name": "A",
         "columns": [{"name": "x", "source_column": "x"}],
         "fixed_rows": {"columns": ["x"], "rows": [[1], [2]]}},
        {"name": "calculated.dax.b__calculated", "logical_name": "B",
         "columns": [{"name": "y", "source_column": "y"}],
         "fixed_rows": {"columns": ["y"], "rows": [[7]]}}]}
    idx = F.index(facts, [])
    states = {"a": F._State(idx["a"], list(idx["a"]["rows"]), set(), set()),
              "b": F._State(idx["b"], list(idx["b"]["rows"]), set(), set())}
    toks = B.tokenize("[S] * SELECTEDVALUE ( A[x], SELECTEDVALUE ( B[y], 1 ) )")
    got = B._text_of(F.substitute(toks, states, []))
    assert "B[" not in got and "7" in got and "SELECTEDVALUE" not in got.upper()


def test_treatas_of_a_fixed_table_s_values_is_a_virtual_relationship(con):
    """TREATAS(VALUES(Targets[Region]), Customer[Region]) with Targets a DATATABLE no
    relationship reaches: on each target region's row its sales; with a filter on Targets,
    the regions it leaves (seen live)."""
    import test_dax_semantics as T
    facts = {"tables": [{"name": "calculated.dax.targets__calculated", "logical_name": "Targets",
                         "columns": [{"name": "Region", "source_column": "Region"}],
                         "fixed_rows": {"columns": ["Region"], "rows": [["North"], ["South"]]}}]}
    model = {"fixed": F.index(facts, []), "measures": {
        **T.MEASURES, "region sales": "CALCULATE ( [Sales], TREATAS ( VALUES ( "
                                      "Targets[Region] ), dim_customer[region] ) )"}}

    def comp(u, m):
        return T.B.compile_unit(u, T.RULES, "duckdb", columns=T.COLS, measures=m["measures"],
                                table_of=T.TABLE_OF, types=T.TYPES, model_graph=T.GRAPH,
                                text_key=True)
    by = T._unit([("rs", "[Region Sales]")], ["Region"],
                 group_tables=["calculated.dax.targets__calculated"])
    got = dict(con.execute(F.compile_with_fixed(by, model, comp, "duckdb").sql).fetchall())
    reg = {k: (v or "").rstrip().upper() for k, v in T.REGION.items()}
    for name in ("North", "South"):
        assert float(got[name]) == pytest.approx(T._sum([x for x in T.FACTS if reg.get(
            x["customer_key"]) == name.upper()]))
    card = T._unit([("rs", "[Region Sales]")], filters=[
        {"table": "calculated.dax.targets__calculated", "column": "Region", "op": "in",
         "value": ["South"]}])
    (v,), = con.execute(F.compile_with_fixed(card, model, comp, "duckdb").sql).fetchall()
    assert float(v) == pytest.approx(float(got["South"]))


def test_a_parameter_grouped_by_its_column_keeps_as_many_values_as_a_widget_has_variants(
        compiled, db):
    """Twenty values, policy bi.max_variants_per_widget 12: the statement holds the first 12,
    and the unit is partial, the other 8 named (variant_cap)."""
    (u,) = [u for u in compiled["units"]["units"] if u["unit_id"].endswith("::table_by_step")]
    assert u["max_values_grouped"] == 12
    c, rows = _one(compiled, db, "table_by_step")
    assert sorted(int(r[0]) for r in rows) == list(range(1, 13))
    assert c["translation"] == "partial"
    why = json.dumps(compiled["report"])
    assert "variant_cap: the visual shows 20 values" in why and "leaves out 8: 13, 14" in why


Tests = pytest.cases(globals())
