"""A BI filter keeps its VALUE. Both parsers used to record many filters with `value: None`,
which the compiler then dropped: a Power BI report's filters always, a Tableau range always.
A filter that narrows nothing (nothing selected, every member selected) is no filter at all.
"""
from __future__ import annotations

import plain_pytest as pytest

import xml.etree.ElementTree as ET

from metrics_agent import sockets
from metrics_agent.plugs.readers import powerbi, tableau


def _lit(v: str) -> dict:
    return {"Literal": {"Value": v}}


def _pbir(cond: dict | None, type_: str = "Categorical") -> dict:
    f = {"name": "f1", "type": type_,
         "field": {"Column": {"Expression": {"SourceRef": {"Entity": "SALES"}},
                              "Property": "Channel"}}}
    if cond is not None:
        f["filter"] = {"Version": 2, "Where": [{"Condition": cond}]}
    return {"filterConfig": {"filters": [f]}}


def _one(node: dict) -> dict | None:
    out = powerbi._pbir_filters(node, "page")
    return out[0] if out else None


def test_a_categorical_filter_keeps_its_members():
    f = _one(_pbir({"In": {"Values": [[_lit("'RETAIL'")], [_lit("'OUTLET'")]]}}))
    assert (f["op"], f["value"]) == ("in", ["RETAIL", "OUTLET"])
    f = _one(_pbir({"In": {"Values": [[_lit("'it''s'")]]}}))
    assert (f["op"], f["value"]) == ("in", "it's")


def test_an_inverted_filter_is_an_exclusion():
    f = _one(_pbir({"Not": {"Expression": {"In": {"Values": [[_lit("'RETAIL'")]]}}}}))
    assert (f["op"], f["value"]) == ("not_in", ["RETAIL"])


def test_comparisons_and_a_between_keep_their_bounds():
    gt = _one(_pbir({"Comparison": {"ComparisonKind": 1, "Right": _lit("100L")}}, "Advanced"))
    assert (gt["op"], gt["value"]) == ("gt", "100")
    between = _one(_pbir({"And": {
        "Left": {"Comparison": {"ComparisonKind": 2, "Right": _lit("10D")}},
        "Right": {"Comparison": {"ComparisonKind": 4,
                                 "Right": _lit("datetime'2025-12-31T00:00:00'")}}}},
        "Advanced"))
    assert between["op"] == "range"
    # A datetime literal at midnight is the date it names: compared with a date column as one.
    assert between["value"] == {"min": "10", "max": "2025-12-31"}


def test_a_filter_with_nothing_selected_narrows_nothing_and_a_top_n_is_not_a_predicate():
    f = _one(_pbir(None))
    assert f["value"] is None and f["value_kind"] == "absent", "context kept, no restriction"
    # A Top N whose subquery states no limit or ranking: the members it keeps are unknown,
    # so it carries no value and the compiler refuses it by name.
    top = _one(_pbir({"In": {"Table": {}}}, "TopN"))
    assert (top["op"], top["value"]) == ("top_n", None)


def test_a_condition_that_cannot_be_read_keeps_no_value_so_the_compiler_refuses_it():
    f = _one(_pbir({"Or": {"Left": {}, "Right": {}}}, "Advanced"))
    assert f["value"] is None


def _tableau(inner: str, cls: str = "quantitative") -> list[dict]:
    ws = ET.fromstring(
        f"<worksheet><filter class='{cls}' column='[ds].[none:sold_at:qk]'>{inner}"
        "</filter></worksheet>")
    return tableau._filters(ws, {})


def test_a_tableau_range_keeps_both_bounds():
    f, = _tableau("<min>#2025-01-01#</min><max>#2025-12-31#</max>")
    assert (f["op"], f["value"]) == ("range", {"min": "2025-01-01", "max": "2025-12-31"})
    f, = _tableau("<max>100</max>")
    assert f["value"] == {"min": None, "max": "100"}


def test_a_tableau_filter_on_every_member_narrows_nothing():
    f, = _tableau("<groupfilter function='level-members' level='[none:sold_at:qk]'/>",
                  "categorical")
    assert f["value"] is None and f["value_kind"] == "absent"


def test_a_packaged_workbook_member_over_the_cap_is_refused(tmp_path, monkeypatch):
    import zipfile

    import plain_pytest as pytest
    pkg = tmp_path / "big.twbx"
    with zipfile.ZipFile(pkg, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("big.twb", "<workbook>" + " " * 4096 + "</workbook>")
    monkeypatch.setattr(tableau, "MAX_XML_MEMBER_BYTES", 1024)
    with pytest.raises(tableau.TableauError, match="cap"):
        tableau._read_xml(pkg)
    (tmp_path / "not.twbx").write_text("not a zip", encoding="utf-8")
    with pytest.raises(tableau.TableauError, match="not a readable package"):
        tableau._read_xml(tmp_path / "not.twbx")


def test_the_compiler_skips_a_filter_that_narrows_nothing_and_refuses_an_unread_one():
    from engine_steps import READER_DATA
    from metrics_agent.lib import rules as R
    from metrics_agent.plugs.readers import bicompile as B
    rules = R.load(READER_DATA / "bi_compiler_rules.yml")
    unit = {"unit_id": "u", "warehouse_tables": ["retail.fct_sales"], "group_by": [],
            "top_n": None, "join_graph": [],
            "measures": [{"name": "units_sold", "aggregation": "sum", "formula": None,
                          "formula_language": None}]}
    cols = {"retail.fct_sales": {"units_sold", "channel"}}
    absent = {"stage": "dimension", "column": "channel", "op": "filter", "value": None,
              "value_kind": "absent", "scope": "page", "evidence": "page filter"}
    r = B.compile_unit({**unit, "filters": [absent]}, rules, "duckdb", columns=cols)
    assert r.coverage == sockets.TRANSLATED and "WHERE" not in r.sql
    unread = {k: v for k, v in absent.items() if k != "value_kind"}
    r = B.compile_unit({**unit, "filters": [unread]}, rules, "duckdb", columns=cols)
    assert r.coverage == sockets.REFUSED


Tests = pytest.cases(globals())
