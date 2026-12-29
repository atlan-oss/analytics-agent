"""The Tableau parser: Top-N and its sort field, packaged-workbook safety, and a directory
holding several workbooks.
"""
from __future__ import annotations

import plain_pytest as pytest

import os
import zipfile


from engine_steps import READER_DATA
from metrics_agent import sockets
from metrics_agent.plugs.readers import bicompile as B
from metrics_agent.lib import rules as R
from metrics_agent.plugs.readers import tableau

HEAD = "<?xml version='1.0' encoding='utf-8' ?>\n"
DS = """<datasource caption='Sales' name='federated.s'>
  <connection class='snowflake' dbname='RETAIL' schema='MERCH'>
    <relation name='FCT' table='[RETAIL].[MERCH].[FCT]' type='table' />
  </connection>
  <column caption='Units Sold' name='[units_sold]' datatype='integer' role='measure' />
  <column caption='Units Received' name='[units_received]' datatype='integer' role='measure' />
  <column caption='Department' name='[department]' datatype='string' role='dimension' />
  <column caption='Rank Received' name='[Calculation_r]' datatype='integer' role='measure'>
    <calculation class='tableau' formula="RANK(SUM([units_received]), 'asc')" />
  </column>
  <column caption='Margin' name='[Calculation_m]' datatype='real' role='measure'>
    <calculation class='tableau' formula='SUM([units_sold]) - SUM([units_received])' />
  </column>
</datasource>"""


def _sheet(name: str, view: str) -> str:
    return f"""<worksheet name='{name}'><table><view>
  <datasource-dependencies datasource='federated.s' />{view}</view>
  <rows>[federated.s].[none:department:nk]</rows>
  <cols>[federated.s].[sum:units_sold:qk]</cols></table></worksheet>"""


def _workbook(*sheets: str) -> str:
    return (HEAD + f"<workbook><datasources>{DS}</datasources><worksheets>"
            + "".join(sheets) + "</worksheets></workbook>")


GROUPFILTER_TOP = """<filter class='categorical' column='[federated.s].[none:department:nk]'>
  <groupfilter count='5' end='top' function='end' units='records'>
    <groupfilter direction='DESC' expression='SUM([units_received])' function='order'>
      <groupfilter function='level-members' level='[none:department:nk]' />
    </groupfilter>
  </groupfilter></filter>"""
GROUPFILTER_BOTTOM = GROUPFILTER_TOP.replace("end='top'", "end='bottom'")
GROUPFILTER_CALC = GROUPFILTER_TOP.replace("SUM([units_received])", "[Calculation_m]")
BIN_TOP = """<filter class='bin' column='[federated.s].[none:Calculation_r:qk]'>
  <bin value='Top 1-3' /></filter>"""


def _usage(tmp_path, view: str) -> dict:
    p = tmp_path / "wb.twb"
    p.write_text(_workbook(_sheet("S", view)), encoding="utf-8")
    return tableau.parse(p)["usage"][0]


@pytest.mark.parametrize("view,n,sort", [
    (GROUPFILTER_TOP, 5, "SUM([units_received]) DESC"),
    (GROUPFILTER_BOTTOM, 5, "SUM([units_received]) ASC"),
    (GROUPFILTER_CALC, 5, "[Margin] DESC"),
    (BIN_TOP, 3, "SUM([units_received]) ASC"),
], ids=["groupfilter-top", "groupfilter-bottom", "groupfilter-calc", "rank-bin"])
def test_a_top_n_carries_its_sort_field(tmp_path, view, n, sort):
    """A Top-N read from a groupfilter or from a rank calc's bin carries
    the field it ranks by and the direction. `sort` was always None, so every Top-N was ranked
    by the widget's first measure instead."""
    u = _usage(tmp_path, view)
    assert u["top_n"] == n
    assert u["sort"] == sort


def test_no_top_n_means_no_sort(tmp_path):
    """A sheet with no Top-N records neither."""
    u = _usage(tmp_path, "")
    assert u["top_n"] is None and u["sort"] is None


def _compile(tmp_path, view: str):
    u = _usage(tmp_path, view)
    unit = {"unit_id": "tableau::S", "warehouse_tables": ["retail.merch.fct"],
            "group_by": ["department"], "filters": [], "join_graph": [],
            "top_n": u["top_n"], "sort": u["sort"],
            "expression_language": u["expression_language"],
            "measures": [{"name": "units_sold", "aggregation": "sum", "formula": None,
                          "formula_language": None}]}
    cols = {"retail.merch.fct": {"units_sold", "units_received", "department"}}
    measures = {"margin": "SUM([units_sold]) - SUM([units_received])"}
    return B.compile_unit(unit, R.load(READER_DATA / "bi_compiler_rules.yml"), "duckdb",
                          columns=cols, measures=measures)


def test_a_top_n_by_another_measure_is_ordered_by_that_measure(tmp_path):
    """"top 5 departments by units RECEIVED" on a sheet showing units SOLD
    orders by units received. Ordering by the first measure returned a different five."""
    r = _compile(tmp_path, GROUPFILTER_TOP)
    assert r.coverage == sockets.TRANSLATED
    assert r.sql.endswith("ORDER BY SUM(t.units_received) DESC\nLIMIT 5")
    assert "engine.top_n_by_sort" in r.rules_used
    bottom = _compile(tmp_path, GROUPFILTER_BOTTOM)
    assert bottom.sql.endswith("ORDER BY SUM(t.units_received) ASC\nLIMIT 5")


def test_a_sort_naming_a_shown_measure_orders_by_its_alias(tmp_path):
    """When the ranking IS a measure the statement selects, the alias is used."""
    view = GROUPFILTER_TOP.replace("SUM([units_received])", "SUM([units_sold])")
    r = _compile(tmp_path, view)
    assert r.sql.endswith("ORDER BY units_sold DESC\nLIMIT 5")


def test_a_sort_the_compiler_cannot_read_refuses_the_unit(tmp_path):
    """The sort is author-controlled text. It is compiled, never pasted into the
    statement; one that does not compile refuses the unit rather than ordering by something
    else."""
    rules = R.load(READER_DATA / "bi_compiler_rules.yml")
    unit = {"unit_id": "tableau::S", "warehouse_tables": ["retail.merch.fct"],
            "group_by": ["department"], "filters": [], "join_graph": [], "top_n": 5,
            "expression_language": "tableau-calc",
            "sort": "SUM([units_sold]); DROP TABLE x DESC",
            "measures": [{"name": "units_sold", "aggregation": "sum", "formula": None,
                          "formula_language": None}]}
    r = B.compile_unit(unit, rules, "duckdb",
                       columns={"retail.merch.fct": {"units_sold", "department"}})
    assert r.coverage == sockets.REFUSED and not r.sql
    assert "ranks by" in r.reason and "DROP" not in (r.sql or "")


# ------------------------------------------------------------------
def test_a_packaged_member_that_names_a_path_outside_is_never_written(tmp_path):
    """A `.twbx` member named `../../escape.twb` is read in memory like any other
    member; the parser writes nothing to disk, inside the package's folder or outside it."""
    d = tmp_path / "in" / "deep"
    d.mkdir(parents=True)
    pkg = d / "evil.twbx"
    with zipfile.ZipFile(pkg, "w") as z:
        z.writestr("../../escape.twb", _workbook(_sheet("S", "")))
        z.writestr("/abs/escape2.twb", "<workbook/>")
    before = sorted(str(p) for p in tmp_path.rglob("*"))
    with pytest.raises(tableau.TableauError, match="holds 2 workbooks"):
        tableau.parse(pkg)
    roots = tableau._read_xml(pkg)
    assert [n for n, _ in roots] == ["../../escape.twb", "/abs/escape2.twb"]
    assert sorted(str(p) for p in tmp_path.rglob("*")) == before, "nothing was written"
    assert not (tmp_path / "escape.twb").exists() and not os.path.exists("/abs/escape2.twb")


def test_a_packaged_member_declaring_entities_is_refused(tmp_path):
    """Entity expansion inside a `.tdsx` member is refused before parsing, as it
    is for a `.twbx` (`test_tableau_xml_safety.py`)."""
    bomb = (HEAD + "<!DOCTYPE datasource [<!ENTITY a 'aaaaaaaaaa'>"
            "<!ENTITY b '&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;'>]><datasource name='&b;'/>")
    pkg = tmp_path / "bomb.tdsx"
    with zipfile.ZipFile(pkg, "w") as z:
        z.writestr("Data/bomb.tds", bomb)
    with pytest.raises(tableau.UnsafeXMLError, match="declares a DOCTYPE"):
        tableau.parse(pkg)


def test_a_packaged_member_over_the_cap_is_refused_before_it_is_inflated(tmp_path,
                                                                         monkeypatch):
    """The bomb case at the real cap lives in `test_bi_filter_values.py`; here a
    member that LIES about its size (declares small, inflates large) is stopped by the read
    cap rather than trusted."""
    monkeypatch.setattr(tableau, "MAX_XML_MEMBER_BYTES", 1024)
    pkg = tmp_path / "big.twbx"
    with zipfile.ZipFile(pkg, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("wb.twb", "<workbook>" + " " * 4096 + "</workbook>")
    with pytest.raises(tableau.TableauError, match="cap"):
        tableau.parse(pkg)


# ------------------------------------------------------------------
def test_a_directory_of_two_workbooks_is_refused_by_name(tmp_path):
    """A directory holding two workbooks used to read the FIRST workbook's
    sheets and silently drop the second's. It is refused, naming both."""
    (tmp_path / "a.twb").write_text(_workbook(_sheet("A", "")), encoding="utf-8")
    (tmp_path / "b.twb").write_text(_workbook(_sheet("B", "")), encoding="utf-8")
    with pytest.raises(tableau.TableauError, match="2 workbooks") as e:
        tableau.parse(tmp_path)
    assert "a.twb" in str(e.value) and "b.twb" in str(e.value)
    assert "ONE workbook" in str(e.value)


def test_a_workbook_with_its_datasources_beside_it_is_one_workbook(tmp_path):
    """A datasource file next to the workbook is not a second workbook."""
    (tmp_path / "a.twb").write_text(_workbook(_sheet("A", "")), encoding="utf-8")
    (tmp_path / "s.tds").write_text(HEAD + DS, encoding="utf-8")
    facts = tableau.parse(tmp_path)
    assert [u["unit_id"] for u in facts["usage"]] == ["tableau::A"]


Tests = pytest.cases(globals())
