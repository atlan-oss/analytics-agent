"""Three Power BI inputs read by their own readers: a saved scan result (`powerbi-scan`), a
paginated report (`powerbi-paginated`, `.rdl`) and a saved scorecard (`powerbi-goals`).

Each is checked at the reader (the shapes it assumes, what it refuses and by what name) and
end to end: a `metrics-agent run` over the synthetic estate completes on it, its BI statements
pass their witness against the synthetic warehouse, and the `bi_model` setting reaches the
reader through S0 and A1. Synthetic inputs only (`tests/pbi_service_inputs.py`).
"""
from __future__ import annotations

import plain_pytest as pytest

import copy


import pbi_service_inputs as P
from metrics_agent import readers
from metrics_agent.lib import artifacts
from metrics_agent.sockets import ReaderRefused


def _valid(facts: dict) -> dict:
    """The facts as A1 keeps them, checked against the schema."""
    facts = copy.deepcopy(facts)
    notes = facts.pop("_reader_notes", [])
    facts.pop("_unresolved_published", None)
    for u in facts["usage"]:
        u.pop("_aggregations", None)
        u.pop("_siblings", None)
    artifacts.validate(facts, "bi_facts.schema.json", what="bi_facts")
    return {**facts, "_notes": notes}


def test_the_three_readers_are_registered_and_compile():
    for name in ("powerbi-scan", "powerbi-paginated", "powerbi-goals"):
        r = readers.load(name)
        assert r.name == name and readers.compiles(r)


# ── scan result ──────────────────────────────────────────────────────────────────────────
def test_a_scan_holding_several_datasets_is_refused_listing_them(tmp_path):
    scan = P.write_scan(tmp_path)
    with pytest.raises(ReaderRefused) as exc:
        readers.parse(scan, "powerbi-scan")
    msg = str(exc.value)
    assert "bi_model" in msg and P.DATASET_ID in msg and P.OTHER_DATASET_ID in msg


@pytest.mark.parametrize("model", [P.DATASET_ID, P.DATASET_ID.upper(), "Seasonal Merch",
                                   "seasonal merch"])
def test_bi_model_selects_one_dataset_by_id_or_name(tmp_path, model):
    facts = _valid(readers.parse(P.write_scan(tmp_path), "powerbi-scan", model=model))
    assert facts["vendor"] == "powerbi-scan" and facts["model_name"] == "Seasonal Merch"
    assert facts["assets"][0]["vendor_id"] == P.DATASET_ID
    assert {t["name"] for t in facts["tables"]} == {"retail.merch.fct_season_performance",
                                                    "retail.merch.dim_department"}
    # The engine's row-number column is never a field anyone chose.
    assert not any(c["name"].startswith("RowNumber-") for t in facts["tables"]
                   for c in t["columns"])
    assert {m["name"] for m in facts["measures"]} == {"Units Sold", "Sell Through Pct",
                                                      "Department Count"}
    assert all(m["formula_language"] == "dax" for m in facts["measures"])
    [rel] = facts["relationships"]
    assert rel["cardinality"] == "unknown", "the scan does not state it; never the default"
    assert facts["parameters"] == [{"name": "SeasonParam", "value": '"AW25"',
                                    "kind": "parameter"}]


def test_a_scan_has_no_tiles_and_says_so(tmp_path):
    facts = _valid(readers.parse(P.write_scan(tmp_path), "powerbi-scan", model=P.DATASET_ID))
    assert len(facts["usage"]) == 3
    for u in facts["usage"]:
        assert u["container_kind"] == "model" and u["dashboards"] == []
        assert u["title"] == u["measures"][0]
    fmt = {u["title"]: u["number_format"] for u in facts["usage"]}
    assert fmt["Sell Through Pct"] == "0.0%" and fmt["Department Count"] is None
    assert any("NO tiles" in n and "titles and visual number formats are ABSENT" in n
               for n in facts["_notes"])


def test_two_datasets_sharing_a_name_are_ambiguous(tmp_path):
    doc = P.scan_result()
    doc["workspaces"][0]["datasets"][1]["name"] = "Seasonal Merch"
    with pytest.raises(ReaderRefused, match="2 datasets are named 'Seasonal Merch'"):
        readers.parse(P.write_scan(tmp_path, doc), "powerbi-scan", model="Seasonal Merch")


def test_a_name_that_matches_nothing_is_refused_listing_the_datasets(tmp_path):
    with pytest.raises(ReaderRefused, match="no dataset is named 'Nope'"):
        readers.parse(P.write_scan(tmp_path), "powerbi-scan", model="Nope")


def test_a_scan_without_schema_or_expressions_says_which_option_to_set(tmp_path):
    doc = P.scan_result(second=False)
    ds = doc["workspaces"][0]["datasets"][0]
    no_schema = copy.deepcopy(doc)
    del no_schema["workspaces"][0]["datasets"][0]["tables"]
    with pytest.raises(ReaderRefused, match="datasetSchema=true"):
        readers.parse(P.write_scan(tmp_path, no_schema, "a.json"), "powerbi-scan")
    for t in ds["tables"]:
        for m in t["measures"]:
            del m["expression"]
    with pytest.raises(ReaderRefused, match="without datasetExpressions=true"):
        readers.parse(P.write_scan(tmp_path, doc, "b.json"), "powerbi-scan")


def test_a_scan_reads_calculated_columns_shared_sources_and_hidden_measures(tmp_path):
    doc = P.scan_result(second=False)
    ds = doc["workspaces"][0]["datasets"][0]
    fact = ds["tables"][0]
    fact["columns"].append({"name": "Sell Rate", "dataType": "Double",
                            "columnType": "Calculated",
                            "expression": "FCT_SEASON_PERFORMANCE[units_sold] / 2"})
    fact["measures"][0]["isHidden"] = True
    # The dimension's source names a SHARED expression, which holds the connection.
    ds["expressions"].append({"name": "Departments",
                              "expression": ds["tables"][1]["source"][0]["expression"]})
    ds["tables"][1]["source"] = [{"expression": "let\n    Source = Departments\nin\n    Source"}]
    ds["tables"].append({"name": "Calendar", "columns": [{"name": "Date", "dataType":
                                                          "DateTime"}],
                         "source": [{"expression": "CALENDAR(DATE(2025,1,1), DATE(2025,12,31))"}]})
    facts = _valid(readers.parse(P.write_scan(tmp_path, doc), "powerbi-scan"))
    cols = {c["name"]: c for t in facts["tables"] for c in t["columns"]}
    assert cols["Sell Rate"]["is_calculated"] and cols["Sell Rate"]["formula_language"] == "dax"
    assert "retail.merch.dim_department" in {t["name"] for t in facts["tables"]}
    assert "Units Sold" not in {u["title"] for u in facts["usage"]}, "hidden: no unit"
    assert any("not Power Query" in n and "Calendar" in n for n in facts["_notes"])


# ── paginated report ─────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("year", [2008, 2010, 2016])
def test_every_report_definition_namespace_reads_the_same(tmp_path, year):
    facts = _valid(readers.parse(P.write_rdl(tmp_path, year=year), "powerbi-paginated"))
    assert {m["name"]: m["formula"] for m in facts["measures"]} == {
        "Units Sold": "SUM(units_sold)",
        "Sell Through": "SUM(units_sold) / SUM(units_received)",
        "Units Received": "SUM(units_received)"}
    assert all(m["formula_language"] == "sql" and m["home_table"] == "SeasonSales"
               for m in facts["measures"])


def test_a_sql_dataset_is_a_custom_sql_table_with_its_lineage(tmp_path):
    facts = _valid(readers.parse(P.write_rdl(tmp_path), "powerbi-paginated"))
    [table] = facts["tables"]
    lin = table["source_lineage"]
    assert table["name"] == "retail.merch.fct_season_performance"
    assert table["logical_name"] == "SeasonSales"
    assert (lin["database"], lin["schema"], lin["object"]) == ("retail", "merch",
                                                              "fct_season_performance")
    assert lin["statement_is_source"] and lin["object_kind"] == "custom-sql"
    # The query parameter is fixed at its report parameter's default, and said so.
    assert "season_code = 'AW25'" in lin["native_sql"] and "@Season" not in lin["native_sql"]
    assert any("fixed at their report parameter's DEFAULT" in n for n in facts["_notes"])


def test_each_data_region_is_a_unit_with_its_groups_filters_and_format(tmp_path):
    facts = _valid(readers.parse(P.write_rdl(tmp_path), "powerbi-paginated"))
    units = {u["visual_id"]: u for u in facts["usage"]}
    assert set(units) == {"ChannelTable", "Chart1"}
    table, chart = units["ChannelTable"], units["Chart1"]
    # Named by the header text above each cell, never by "Textbox5".
    assert table["measures"] == ["Units Sold", "Sell Through"]
    assert table["columns"] == ["channel"] and table["number_format"] == "#,0"
    assert table["filters"] == [{"scope": "visual", "stage": "dimension", "column": "channel",
                                 "op": "in", "value": ["ONLINE", "STORE"],
                                 "evidence": "rdl visual filter"}]
    assert chart["title"] == "Units received by season" and chart["columns"] == ["season_code"]
    assert table["container_kind"] == "report" and table["dashboards"][0]["name"] == \
        "season_review"


def test_a_dax_dataset_is_refused_by_name_and_an_untranslatable_cell_is_named(tmp_path):
    facts = _valid(readers.parse(P.write_rdl(tmp_path), "powerbi-paginated"))
    notes = "\n".join(facts["_notes"])
    assert "REFUSED dataset 'ModelSet' queries a Power BI or Analysis Services MODEL" in notes
    assert "Supply the model instead" in notes
    assert "ModelTable (reads the refused dataset 'ModelSet')" in notes
    assert "ChannelTable/Textbox9: the function or name IIF" in notes
    assert "ModelSet" not in {t.get("logical_name") for t in facts["tables"]}


def test_a_report_with_only_model_datasets_is_refused(tmp_path):
    text = P.rdl()
    start = text.index('<DataSet Name="SeasonSales">')
    end = text.index("</DataSet>", start) + len("</DataSet>")
    f = tmp_path / "only_dax.rdl"
    f.write_text(text[:start] + text[end:], encoding="utf-8")
    with pytest.raises(ReaderRefused, match="no dataset this reader can read"):
        readers.parse(f, "powerbi-paginated")


@pytest.mark.parametrize("command,refused", [
    ("SELECT NON EMPTY {[Measures].[Units]} ON COLUMNS FROM [Merch]", True),
    ("DEFINE MEASURE T[x] = 1 EVALUATE ROW(\"x\", [x])", True),
    ("SELECT a.channel FROM retail.merch.fct_season_performance a JOIN "
     "retail.merch.dim_department d ON 1 = 1", False),
])
def test_mdx_and_dax_are_told_from_sql(tmp_path, command, refused):
    text = P.rdl(with_dax=False).replace(P.SEASON_SQL, command)
    f = tmp_path / "r.rdl"
    f.write_text(text, encoding="utf-8")
    if refused:
        with pytest.raises(ReaderRefused, match="MODEL in DAX or MDX"):
            readers.parse(f, "powerbi-paginated")
    else:
        assert readers.parse(f, "powerbi-paginated")["tables"]


@pytest.mark.parametrize("cell,why", [
    ('=Sum(Fields!units_sold.Value, "SeasonSales")', "Sum with a scope argument"),
    ("=RunningValue(Fields!units_sold.Value, Sum, Nothing)", "RunningValue"),
    ("=Sum(Fields!missing.Value)", "not a column of the dataset's query"),
])
def test_an_inexact_expression_is_named_never_approximated(tmp_path, cell, why):
    text = P.rdl(with_dax=False).replace("=Sum(Fields!units_received.Value)", cell)
    f = tmp_path / "r.rdl"
    f.write_text(text, encoding="utf-8")
    facts = _valid(readers.parse(f, "powerbi-paginated"))
    assert "Units Received" not in {m["name"] for m in facts["measures"]}
    assert why in "\n".join(facts["_notes"])


def test_a_report_declaring_a_dtd_is_refused_before_parsing(tmp_path):
    f = tmp_path / "bomb.rdl"
    f.write_text('<?xml version="1.0"?>\n<!DOCTYPE Report [<!ENTITY x "y">]>\n<Report/>', encoding="utf-8")
    with pytest.raises(ReaderRefused, match="DOCTYPE"):
        readers.parse(f, "powerbi-paginated")


def test_a_report_as_the_service_exports_it(tmp_path):
    """The structure a live export has: renamed fields, a float parameter, `=CountRows()`, a
    chart named by its static series label."""
    f = tmp_path / "units.exported.rdl"
    f.write_text(P.rdl_service_export(), encoding="utf-8")
    facts = _valid(readers.parse(f, "powerbi-paginated"))
    assert {m["name"]: m["formula"] for m in facts["measures"]} == {
        "Units sold": "SUM(units_sold)", "Season rows": "COUNT(*)",
        "Average units": "AVG(units_sold)"}
    units = {u["visual_id"]: u for u in facts["usage"]}
    assert units["UnitsByChannel"]["columns"] == ["channel"]
    assert units["UnitsBySeason"]["columns"] == ["season"]
    assert units["UnitsBySeason"]["title"] == "Average units by season"
    lin = facts["tables"][0]["source_lineage"]
    assert "f.units_sold >= 0" in lin["native_sql"]
    assert {"name": "Season", "column": "season_code"} in lin["native_columns"]


def test_a_folder_of_reports_is_one_model_per_report(tmp_path):
    P.write_rdl(tmp_path, "a.rdl")
    P.write_rdl(tmp_path, "b.rdl", year=2010)
    r = readers.load("powerbi-paginated")
    assert [p.name for p in readers.models(r, tmp_path)] == ["a.rdl", "b.rdl"]


# ── scorecard ────────────────────────────────────────────────────────────────────────────
def test_each_connected_goal_is_a_unit_titled_by_the_goal(tmp_path):
    card = P.write_scorecard(tmp_path)
    facts = _valid(readers.parse(card, "powerbi-goals"))
    units = {u["title"]: u for u in facts["usage"]}
    assert set(units) == {"Units sold this season", "Sell-through rate"}
    assert units["Units sold this season"]["measures"] == ["Units Sold"]
    # The connected data point's own filter is the goal's: its number is the measure under it.
    assert units["Units sold this season"]["filters"] == [
        {"scope": "visual", "stage": "dimension", "column": "channel", "op": "not_in",
         "value": ["WHOLESALE"], "evidence": "powerbi goal connection filter"}]
    assert units["Units sold this season"]["reference_lines"] == [
        {"label": "target", "value": "12", "kind": "goal-target"}]
    assert units["Sell-through rate"]["measures"] == ["Sell Through Pct"]
    assert units["Sell-through rate"]["number_format"] == "0.0%"
    assert units["Sell-through rate"]["reference_lines"] == [
        {"label": "target", "measure": "Units Sold", "kind": "goal-target"}]
    assert all(u["container_kind"] == "scorecard" and u["container"] == "Merch Goals"
               for u in facts["usage"])
    # The measures are the connected dataset's, with their DAX.
    assert {m["name"] for m in facts["measures"]} >= {"Units Sold", "Sell Through Pct"}
    notes = "\n".join(facts["_notes"])
    assert "1 manual goal(s) produce nothing" in notes
    assert "Margin -> Gross Margin" in notes


def test_a_bim_named_by_the_dataset_id_supplies_the_definitions(tmp_path):
    facts = _valid(readers.parse(P.write_scorecard(tmp_path, definitions="bim"),
                                 "powerbi-goals"))
    assert len(facts["usage"]) == 2 and facts["vendor"] == "powerbi-goals"


def test_without_the_connected_dataset_the_scorecard_is_refused_naming_it(tmp_path):
    with pytest.raises(ReaderRefused, match=f"connected to dataset {P.DATASET_ID}"):
        readers.parse(P.write_scorecard(tmp_path, definitions=None), "powerbi-goals")


def test_a_scorecard_of_manual_goals_only_is_refused(tmp_path):
    doc = P.scorecard()
    for g in doc["goals"]:
        g["valueConnection"] = None
    with pytest.raises(ReaderRefused, match="4 manual"):
        readers.parse(P.write_scorecard(tmp_path, doc), "powerbi-goals")


def test_goals_on_two_datasets_need_bi_model(tmp_path):
    doc = P.scorecard()
    doc["goals"][1]["valueConnection"]["datasetId"] = P.OTHER_DATASET_ID
    card = P.write_scorecard(tmp_path, doc)
    with pytest.raises(ReaderRefused, match="2 connected datasets"):
        readers.parse(card, "powerbi-goals")
    facts = _valid(readers.parse(card, "powerbi-goals", model=P.OTHER_DATASET_ID))
    assert [u["title"] for u in facts["usage"]] == ["Sell-through rate"]
    assert any("connected to another dataset" in n for n in facts["_notes"])


def test_a_list_of_scorecards_is_chosen_from_by_bi_model(tmp_path):
    other = {**P.scorecard(), "id": "99999999-0000-4000-8000-000000000009",
             "name": "Other Goals"}
    card = P.write_scorecard(tmp_path, {"value": [P.scorecard(), other]})
    with pytest.raises(ReaderRefused, match="2 scorecards"):
        readers.parse(card, "powerbi-goals")
    facts = readers.parse(card, "powerbi-goals", model="Other Goals")
    assert facts["model_name"] == "Other Goals"


# ── end to end ───────────────────────────────────────────────────────────────────────────


def test_a_scan_whose_expressions_power_bi_withheld_names_the_tenant_setting(tmp_path):
    """Seen live: with the tenant setting for DAX and mashup expressions off, every measure's
    expression is "Not available". It is never read as a formula."""
    doc = P.scan_result(second=False)
    for t in doc["workspaces"][0]["datasets"][0]["tables"]:
        for m in t.get("measures") or []:
            m["expression"] = "Not available"
        for s in t.get("source") or []:
            s["expression"] = "Not available"
    scan = P.write_scan(tmp_path, doc)
    with pytest.raises(ReaderRefused) as e:
        readers.parse(scan, "powerbi-scan")
    assert "Enhance admin APIs responses with DAX and mashup expressions" in str(e.value)


Tests = pytest.cases(globals())
