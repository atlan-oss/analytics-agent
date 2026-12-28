"""Power BI visual and report features, from the files to the number, checked on rows.

A synthetic TMDL model and a PBIR report are written at test time and run through A1, A2 and
A3; each statement A3 writes is run on DuckDB over a small star (a NULL channel, a NULL
amount, a fact row with no product, a product never sold):

* a user hierarchy's level (a RENAMED one too) is the column the model names for it;
* a field switch (field parameter) shows the field its page's slicer chose, the first by
  order with none, and every other choice is a variant unit of its own;
* a drillthrough page's field is a parameter of its units, and a variant unit answers it for
  every member at once (grouped by the field);
* a slicer with no selection of its own takes its sync group's, from another page;
* a KPI's number is its value at the latest point of the trend (a variant unit);
* small multiples, a gauge's and a scatter's roles map by each field's kind;
* "show items with no data" over two tables is the members crossed, its values joined;
* the legacy layout's interaction codes: 3 (none) takes the slicer off, 1 keeps it;
* A2 caps the variants of one widget by policy and names the ones it cuts.
"""
from __future__ import annotations

import plain_pytest as pytest

import json
import pathlib

import duckdb

DB = "syn_db"
FACT = f"{DB}.sales.fact_sales"
PROD = f"{DB}.sales.dim_product"

# (order_id, product_key, channel, amount, order_date)
FACT_ROWS = [
    (1, 1, "ONLINE", 100.0, "2024-01-10"),
    (2, 1, "STORE", 50.0, "2024-02-10"),
    (3, 2, "ONLINE", 100.0, "2025-03-10"),
    (4, 2, None, 50.0, "2025-04-10"),
    (5, 3, "STORE", None, "2025-05-10"),
    (6, 4, "ONLINE", 30.0, "2026-06-10"),
    (7, None, "STORE", 20.0, "2026-07-10"),
]
# Epsilon is never sold; Gamma's amounts are all BLANK.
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
    "\tmeasure Orders = COUNTROWS(FACT_SALES)\n\n"
    + _cols(("ORDER_ID", "int64"), ("PRODUCT_KEY", "int64"), ("CHANNEL", "string"),
            ("AMOUNT", "double"), ("ORDER_DATE", "dateTime"))
    + f"\n\tpartition FACT_SALES = m\n\t\tmode: import\n\t\tsource =\n\t\t\t{_m('FACT_SALES')}\n")
# A hierarchy with a RENAMED level: 'Line' is CATEGORY.
PROD_TMDL = (
    "table DIM_PRODUCT\n\n"
    + _cols(("PRODUCT_KEY", "int64"), ("PRODUCT_NAME", "string"), ("CATEGORY", "string"))
    + "\n\thierarchy 'Product Line'\n\t\tlineageTag: h1\n\n"
    "\t\tlevel Line\n\t\t\tlineageTag: l1\n\t\t\tcolumn: CATEGORY\n\n"
    "\t\tlevel Item\n\t\t\tcolumn: PRODUCT_NAME\n"
    + f"\n\tpartition DIM_PRODUCT = m\n\t\tmode: import\n\t\tsource =\n\t\t\t{_m('DIM_PRODUCT')}\n")
# A field switch, as Desktop saves a field parameter.
PICK_TMDL = (
    "table 'Metric Pick'\n\n"
    "\tcolumn 'Metric Pick'\n\t\tdataType: string\n\t\tsourceColumn: [Value1]\n"
    "\t\tsortByColumn: 'Metric Pick Order'\n\n"
    "\tcolumn 'Metric Pick Fields'\n\t\tdataType: string\n\t\tisHidden\n"
    "\t\tsourceColumn: [Value2]\n\t\textendedProperty ParameterMetadata =\n"
    '\t\t\t\t{\n\t\t\t\t  "version": 3,\n\t\t\t\t  "kind": 2\n\t\t\t\t}\n\n'
    "\tcolumn 'Metric Pick Order'\n\t\tdataType: int64\n\t\tisHidden\n"
    "\t\tsourceColumn: [Value3]\n\n"
    "\tpartition 'Metric Pick' = calculated\n\t\tmode: import\n\t\tsource =\n"
    "\t\t\t\t{\n"
    "\t\t\t\t    (\"Amount\", NAMEOF('FACT_SALES'[Sales]), 0),\n"
    "\t\t\t\t    (\"Orders\", NAMEOF('FACT_SALES'[Orders]), 1),\n"
    "\t\t\t\t    (\"By product\", NAMEOF('DIM_PRODUCT'[PRODUCT_NAME]), 2)\n"
    "\t\t\t\t}\n")
RELS = ("relationship fact_product\n\tfromColumn: FACT_SALES.PRODUCT_KEY\n"
        "\ttoColumn: DIM_PRODUCT.PRODUCT_KEY\n")


def _ref(table, prop, kind="Column", source=None):
    ref = {"Source": source} if source else {"Entity": table}
    return {kind: {"Expression": {"SourceRef": ref}, "Property": prop}}


def _proj(field, **kw):
    return {"field": field, "queryRef": "q", **kw}


def _lit(v):
    return {"Literal": {"Value": "'" + v.replace("'", "''") + "'"}}


def _level(table, hier, level):
    return {"HierarchyLevel": {"Expression": {"Hierarchy": {
        "Expression": {"SourceRef": {"Entity": table}}, "Hierarchy": hier}}, "Level": level}}


SALES = _proj(_ref("FACT_SALES", "Sales", "Measure"))
ORDERS = _proj(_ref("FACT_SALES", "Orders", "Measure"))
CHANNEL = _proj(_ref("FACT_SALES", "CHANNEL"))
PRODUCT = _proj(_ref("DIM_PRODUCT", "PRODUCT_NAME"))
PICK = _proj(_ref("Metric Pick", "Metric Pick"))


def _visual(vid, vtype, roles, filters=(), **extra):
    qs = {role: (projs if isinstance(projs, dict) else {"projections": projs})
          for role, projs in roles.items()}
    doc = {"name": vid, "visual": {"visualType": vtype, "query": {"queryState": qs}, **extra}}
    if filters:
        doc["filterConfig"] = {"filters": list(filters)}
    return doc


def _slicer(vid, table, prop, values=None, sync=None, hidden=False):
    vis = {"visualType": "slicer",
           "query": {"queryState": {"Values": {"projections": [_proj(_ref(table, prop))]}}}}
    if values is not None:
        vis["objects"] = {"general": [{"properties": {"filter": {"filter": {
            "Version": 2, "From": [{"Name": "d", "Entity": table, "Type": 0}],
            "Where": [{"Condition": {"In": {"Expressions": [_ref(table, prop, source="d")],
                                            "Values": [[_lit(v)] for v in values]}}}]}}}}]}
    if sync:
        vis["syncGroup"] = {"groupName": sync, "fieldChanges": True, "filterChanges": True}
    return {"name": vid, "visual": vis, **({"isHidden": True} if hidden else {})}


DRILL = {"name": "drill0", "field": _ref("DIM_PRODUCT", "CATEGORY"), "type": "Categorical",
         "howCreated": "Drillthrough"}
PAGES = {
    "p1": ({}, [
        _visual("bar_by_line", "clusteredBarChart",
                {"Category": [_proj(_level("DIM_PRODUCT", "Product Line", "Line"))],
                 "Y": [SALES]}),
        _visual("bar_pick", "clusteredBarChart", {"Category": [CHANNEL], "Y": [PICK]}),
        _visual("kpi_sales", "kpi", {"Indicator": [SALES], "TrendLine": [PRODUCT]}),
        _visual("col_small_multiples", "clusteredColumnChart",
                {"Category": [CHANNEL], "Y": [SALES], "SmallMultiple": [PRODUCT]}),
        _visual("gauge_sales", "gauge", {"Y": [SALES], "MaxValue": [ORDERS]}),
        _visual("table_all_members", "tableEx",
                {"Values": {"projections": [PRODUCT, CHANNEL], "showAll": True}, "Y": [SALES]}),
    ]),
    "p_pick": ({}, [
        _visual("bar_pick_orders", "clusteredBarChart", {"Category": [CHANNEL], "Y": [PICK]}),
        _slicer("slicer_pick", "Metric Pick", "Metric Pick", ["Orders"]),
    ]),
    "p_drill": ({"filterConfig": {"filters": [DRILL]},
                 "pageBinding": {"name": "b1", "type": "Drillthrough",
                                 "acceptsFilterContext": "None",
                                 "parameters": [{"name": "drill0_param", "boundFilter": "drill0",
                                                 "fieldExpr": DRILL["field"]}]}}, [
        _visual("card_drill", "card", {"Values": [SALES]}),
    ]),
    "p_level_slicer": ({}, [
        _visual("card_by_level_slicer", "card", {"Values": [SALES]}),
        {"name": "slicer_level", "visual": {
            "visualType": "slicer",
            "query": {"queryState": {"Values": {"projections": [
                _proj(_level("DIM_PRODUCT", "Product Line", "Line"))]}}},
            "objects": {"general": [{"properties": {"filter": {"filter": {
                "Version": 2, "From": [{"Name": "d", "Entity": "DIM_PRODUCT", "Type": 0}],
                "Where": [{"Condition": {"In": {
                    "Expressions": [{"HierarchyLevel": {"Expression": {"Hierarchy": {
                        "Expression": {"SourceRef": {"Source": "d"}},
                        "Hierarchy": "Product Line"}}, "Level": "Line"}}],
                    "Values": [[_lit("Helmets")]]}}}]}}}}]}}},
    ]),
    "p_sync_a": ({}, [_slicer("slicer_a", "FACT_SALES", "CHANNEL", ["STORE"], sync="ch")]),
    "p_sync_b": ({}, [_visual("card_synced", "card", {"Values": [SALES]}),
                      _slicer("slicer_b", "FACT_SALES", "CHANNEL", None, sync="ch",
                              hidden=True)]),
}


def write_model(root: pathlib.Path) -> pathlib.Path:
    d = root / "Synthetic Visuals.SemanticModel"
    (d / "definition" / "tables").mkdir(parents=True)
    (d / "definition" / "model.tmdl").write_text("model Model\n\tculture: en-US\n", encoding="utf-8")
    (d / "definition" / "tables" / "FACT_SALES.tmdl").write_text(FACT_TMDL, encoding="utf-8")
    (d / "definition" / "tables" / "DIM_PRODUCT.tmdl").write_text(PROD_TMDL, encoding="utf-8")
    (d / "definition" / "tables" / "Metric Pick.tmdl").write_text(PICK_TMDL, encoding="utf-8")
    (d / "definition" / "relationships.tmdl").write_text(RELS, encoding="utf-8")
    pages = d / "definition" / "pages"
    pages.mkdir()
    (pages / "pages.json").write_text(json.dumps({"pageOrder": list(PAGES)}), encoding="utf-8")
    for pid, (meta, visuals) in PAGES.items():
        (pages / pid / "visuals").mkdir(parents=True)
        (pages / pid / "page.json").write_text(json.dumps({"name": pid, "displayName": pid,
                                                           **meta}), encoding="utf-8")
        for doc in visuals:
            (pages / pid / "visuals" / doc["name"]).mkdir()
            (pages / pid / "visuals" / doc["name"] / "visual.json").write_text(json.dumps(doc), encoding="utf-8")
    return d


@pytest.fixture(scope="module")
def db():
    con = duckdb.connect()
    con.execute(f"ATTACH ':memory:' AS {DB}")
    con.execute(f"CREATE SCHEMA {DB}.sales")
    con.execute(f"CREATE TABLE {FACT} (order_id INT, product_key INT, channel VARCHAR, "
                "amount DOUBLE, order_date DATE)")
    con.executemany(f"INSERT INTO {FACT} VALUES (?, ?, ?, ?, ?)", FACT_ROWS)
    con.execute(f"CREATE TABLE {PROD} (product_key INT, product_name VARCHAR, category VARCHAR)")
    con.executemany(f"INSERT INTO {PROD} VALUES (?, ?, ?)", PROD_ROWS)
    yield con
    con.close()


def _run(tmp: pathlib.Path, policy: dict | None = None):
    from engine_steps import Runner
    model = write_model(tmp)
    tables = tmp / "tables.txt"
    tables.write_text(f"{FACT}\n{PROD}\n", encoding="utf-8")
    env = {"METRICS_AGENT_WAREHOUSE_KIND": "duckdb",
           "METRICS_AGENT_WAREHOUSE_DSN": str(tmp / "none.duckdb")}
    if policy:
        import yaml
        data = pathlib.Path(__file__).resolve().parents[1] / "src/metrics_agent/data"
        doc = yaml.safe_load((data / "agent_policy.yml").read_text(encoding="utf-8"))
        doc["bi"].update(policy)
        (tmp / "policy.yml").write_text(yaml.safe_dump(doc), encoding="utf-8")
        env["METRICS_AGENT_POLICY"] = str(tmp / "policy.yml")
    r = Runner(tmp / "run", env)
    r.stage("s0_inputs.py", "--scope", "s", "--dialect", "duckdb", "--bi", str(model),
            "--bi-vendor", "powerbi", "--tables-file", str(tables), "--witness-mode", "parse")
    for s in ("a1_parse_bi.py", "a2_question_units.py", "a3_translate.py"):
        r.stage(s)
    return r


@pytest.fixture(scope="module")
def compiled(tmp_path_factory):
    r = _run(tmp_path_factory.mktemp("pbi_visuals"))
    qu = r.read("question_units.json")
    units = {u["unit_id"].split("::", 3)[-1]: u for u in qu["units"]}
    cands = {c["provenance"]["bi"]["unit_id"].split("::", 3)[-1]: c
             for c in r.read("bi_candidates.json")["candidates"] if c.get("sql")}
    return {"units": units, "cands": cands, "dropped": qu["dropped"],
            "facts": r.read("bi_facts.json"), "report": r.read("a3_compile_report.json")}


def _sql(compiled, key) -> str:
    c = compiled["cands"].get(key)
    assert c is not None, (key, sorted(compiled["cands"]),
                           json.dumps(compiled["report"], default=str)[:3000])
    return c["sql"]


def _lower(names):
    return [str(n).lower() for n in names]


def _rows(db, sql):
    return sorted(db.execute(sql).fetchall(), key=lambda r: tuple((x is None, str(x)) for x in r))


# ------------------------------------------------------------------ hierarchies
def test_a_hierarchy_level_is_the_column_the_model_names_for_it(compiled, db):
    t = next(x for x in compiled["facts"]["tables"] if x.get("hierarchies"))
    assert t["hierarchies"] == [{"name": "Product Line", "levels": [
        {"name": "Line", "column": "CATEGORY"}, {"name": "Item", "column": "PRODUCT_NAME"}]}]
    assert _lower(compiled["units"]["bar_by_line"]["group_by"]) == ["category"]
    assert _rows(db, _sql(compiled, "bar_by_line")) == [
        ("Bikes", 300.0), ("Helmets", 30.0), (None, 20.0)]


def test_a_slicer_on_a_hierarchy_level_filters_the_levels_column(compiled, db):
    f = compiled["units"]["card_by_level_slicer"]["filters"]
    assert [(x["scope"], x["column"].lower(), x["value"]) for x in f] == [
        ("slicer", "category", "Helmets")]
    assert _rows(db, _sql(compiled, "card_by_level_slicer")) == [(30.0,)]


# ------------------------------------------------------------------ field switches
def test_a_field_switch_shows_the_first_choice_and_each_other_choice_is_a_variant(compiled, db):
    t = next(x for x in compiled["facts"]["tables"] if x.get("field_choices"))
    assert [(c["label"], c["kind"]) for c in t["field_choices"]] == [
        ("Amount", "measure"), ("Orders", "measure"), ("By product", "column")]
    assert [m["name"] for m in compiled["units"]["bar_pick"]["measures"]] == ["Sales"]
    v = compiled["units"]["bar_pick::metric pick=Orders"]
    assert v["variant_of"].endswith("bar_pick") and "Orders" in v["variant"]
    assert _rows(db, _sql(compiled, "bar_pick::metric pick=Orders")) == [
        ("ONLINE", 3), ("STORE", 3), (None, 1)]
    # A column choice puts the column on the visual: a table of channel x product.
    assert sorted(_lower(compiled["units"]["bar_pick::metric pick=By product"]["group_by"])) == [
        "channel", "product_name"]


def test_a_field_switch_slicer_chooses_and_filters_no_rows(compiled, db):
    u = compiled["units"]["bar_pick_orders"]
    assert [m["name"] for m in u["measures"]] == ["Orders"]
    assert u["filters"] == []
    assert "bar_pick_orders::metric pick=Amount" in compiled["units"]


# ------------------------------------------------------------------ drillthrough
def test_a_drillthrough_field_is_a_parameter_and_its_variant_groups_by_it(compiled, db):
    u = compiled["units"]["card_drill"]
    assert u["parameters"] == [{"name": "drill0_param", "kind": "member", "column": "category",
                                "table": f"{DB}.sales.dim_product", "keeps_filters": False}]
    assert _rows(db, _sql(compiled, "card_drill")) == [(350.0,)]
    key = "card_drill::for each category"
    assert _lower(compiled["units"][key]["group_by"]) == ["category"]
    assert _rows(db, _sql(compiled, key)) == [("Bikes", 300.0), ("Helmets", 30.0), (None, 20.0)]


# ------------------------------------------------------------------ synced slicers
def test_a_hidden_synced_slicer_takes_its_groups_selection(compiled, db):
    f = compiled["units"]["card_synced"]["filters"]
    assert [(x["scope"], x["column"], x["value"]) for x in f] == [("slicer", "channel", "STORE")]
    assert _rows(db, _sql(compiled, "card_synced")) == [(70.0,)]


# ------------------------------------------------------------------ roles
def test_a_kpi_shows_its_value_at_the_latest_trend_point(compiled, db):
    key = "kpi_sales::latest"
    assert compiled["units"][key]["top_n"] == 1
    sql = _sql(compiled, key)
    assert "ORDER BY UPPER(RTRIM(j1.PRODUCT_NAME)) DESC" in sql and "LIMIT 1" in sql
    # Gamma has no amount (a hidden row), so the latest point shown is Delta.
    assert _rows(db, sql) == [("Delta", 30.0)]


def test_small_multiples_and_a_gauges_roles_map_by_kind(compiled, db):
    assert sorted(_lower(compiled["units"]["col_small_multiples"]["group_by"])) == [
        "channel", "product_name"]
    assert sorted(m["name"] for m in compiled["units"]["gauge_sales"]["measures"]) == [
        "Orders", "Sales"]


def test_show_items_with_no_data_crosses_two_tables_members(compiled, db):
    rows = _rows(db, _sql(compiled, "table_all_members"))
    # The fact's channels (ONLINE, STORE, blank) crossed with 5 products and the blank one.
    assert len(rows) == 3 * 6
    assert ("ONLINE", "Epsilon", None) in rows and ("ONLINE", "Alpha", 100.0) in rows
    assert (None, None, None) in rows and ("STORE", None, 20.0) in rows


# ------------------------------------------------------------------ legacy interactions
def test_legacy_interaction_codes(tmp_path):
    from metrics_agent.plugs.readers import powerbi as reader
    sel = {"Version": 2, "From": [{"Name": "d", "Entity": "FACT_SALES", "Type": 0}],
           "Where": [{"Condition": {"In": {"Expressions": [_ref("FACT_SALES", "CHANNEL",
                                                                source="d")],
                                           "Values": [[_lit("STORE")]]}}}]}
    slicer = {"name": "s1", "singleVisual": {"visualType": "slicer", "objects": {
        "general": [{"properties": {"filter": {"filter": sel}}}]}}}

    def card(name):
        return {"config": json.dumps({"name": name, "singleVisual": {
            "visualType": "card", "projections": {"Values": [{"queryRef": "FACT_SALES.Sales"}]},
            "prototypeQuery": {"Version": 2, "From": [{"Name": "f", "Entity": "FACT_SALES"}],
                               "Select": [{"Measure": {"Expression": {"SourceRef": {
                                   "Source": "f"}}, "Property": "Sales"},
                                   "Name": "FACT_SALES.Sales"}]}}})}
    layout = {"sections": [{"name": "s", "displayName": "S", "config": json.dumps(
        {"relationships": [{"source": "s1", "target": "c_none", "type": 3},
                           {"source": "s1", "target": "c_filter", "type": 1},
                           {"source": "s1", "target": "c_odd", "type": 9}]}),
        "visualContainers": [{"config": json.dumps(slicer)}, card("c_none"), card("c_filter"),
                             card("c_odd"), card("c_default")]}]}
    (tmp_path / "report.json").write_text(json.dumps(layout), encoding="utf-8")
    usage = {u["visual_id"]: u for u in reader._parse_report(tmp_path, [])}
    ops = {k: [f["op"] for f in u["filters"]] for k, u in usage.items()}
    assert ops == {"c_none": [], "c_filter": ["in"], "c_odd": ["slicer_interaction"],
                   "c_default": ["in"]}


# ------------------------------------------------------------------ tabular (.bim)
def test_a_bim_model_reads_hierarchies_and_field_switches():
    from metrics_agent.plugs.readers import tabular
    model = {"tables": [
        {"name": "DIM_PRODUCT", "columns": [{"name": "CATEGORY"}, {"name": "PRODUCT_NAME"}],
         "hierarchies": [{"name": "Line", "levels": [
             {"name": "Item", "column": "PRODUCT_NAME", "ordinal": 1},
             {"name": "Cat", "column": "CATEGORY", "ordinal": 0}]}]},
        {"name": "Pick", "columns": [{"name": "Pick"}], "partitions": [{"source": {
            "type": "calculated",
            "expression": '{ ("A", NAMEOF(\'DIM_PRODUCT\'[CATEGORY]), 0), ("B", NAMEOF([M]), 1) }'}}]}]}
    facts = tabular.parse_model(model, "m.bim", "m")
    by = {t["name"]: t for t in facts["tables"]}
    assert [lv["column"] for lv in by["DIM_PRODUCT"]["hierarchies"][0]["levels"]] == [
        "CATEGORY", "PRODUCT_NAME"]
    assert [(c["label"], c["kind"], c["table"]) for c in by["Pick"]["field_choices"]] == [
        ("A", "column", "DIM_PRODUCT"), ("B", "measure", None)]


# ------------------------------------------------------------------ the variant cap
def test_variants_over_the_policy_cap_are_dropped_by_name(tmp_path):
    r = _run(tmp_path, policy={"max_variants_per_widget": 1})
    qu = r.read("question_units.json")
    cut = [d for d in qu["dropped"] if d["reason"] == "variant_cap"]
    assert cut and all("bi.max_variants_per_widget" in d["detail"] for d in cut)
    ids = [u["unit_id"] for u in qu["units"]]
    assert sum(1 for i in ids if "::metric pick=" in i and i.split("::")[-2] == "bar_pick") == 1


# ------------------------------------------------------------------ paths as Or of Ands
def test_paths_saved_as_an_or_of_ands_are_a_tuple_and_mixed_tests_are_refused():
    from metrics_agent.plugs.readers import powerbi as reader

    def col(c):
        return {"Column": {"Expression": {"SourceRef": {"Entity": "D"}}, "Property": c}}

    def cmp(c, v, kind=0):
        return {"Comparison": {"ComparisonKind": kind, "Left": col(c),
                               "Right": {"Literal": {"Value": f"{v}L"}}}}
    paths = {"Or": {"Left": {"And": {"Left": cmp("YEAR", 2024), "Right": cmp("MONTH", 1)}},
                    "Right": {"And": {"Left": cmp("YEAR", 2025), "Right": cmp("MONTH", 3)}}}}
    op, value = reader._condition(paths, {})
    assert op == "tuple" and value["rows"] == [["1", "2024"], ["3", "2025"]]
    # Two columns under one And that are not equalities: no path shape, refused (no value),
    # never read as tests of the first column.
    assert reader._condition({"And": {"Left": cmp("YEAR", 2024),
                                      "Right": cmp("MONTH", 3, kind=1)}}, {}) == ("tuple", None)


Tests = pytest.cases(globals())
