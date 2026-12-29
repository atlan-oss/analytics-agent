"""Tableau parser and calc-compiler defects found on a real published-datasource workbook.

Each test is one defect. Every one of them produced SQL that parsed — or no SQL at all —
while the workbook it came from computes something else: a shared filter that never reached
the statement, an exclude read as an include, a calc that was never inlined. They are kept
here because none of them fails loudly.
"""
from __future__ import annotations

import plain_pytest as pytest


import sqlglot

from engine_steps import READER_DATA
from metrics_agent.plugs.readers import bicompile as B
from metrics_agent.lib import rules as R
from metrics_agent.plugs.readers import tableau_params as TP
from metrics_agent.plugs.readers import tableau


@pytest.fixture(scope="module")
def rules():
    return R.load(str(READER_DATA / "bi_compiler_rules.yml"))


def calc(rules, formula: str) -> str:
    return B.compile_expression(formula, "tableau-calc", rules, "t", "duckdb")[0]


# ------------------------------------------------------------------------------ parser
TDS = '''<?xml version='1.0'?>
<datasource formatted-name='sales_ds' inline='true'>
  <repository-location id='salesds' path='/datasources' site='s'/>
  <connection class='snowflake' dbname='RETAIL' schema='MERCH'>
    <relation name='FCT_SALES' table='[MERCH].[FCT_SALES]' type='table'/>
  </connection>
  <column name='[amount]' datatype='real' role='measure' type='quantitative'/>
  <column name='[region]' datatype='string' role='dimension' type='nominal'/>
  <column name='[currency]' datatype='string' role='dimension' type='nominal'/>
</datasource>
'''

TWB = '''<?xml version='1.0'?>
<workbook>
  <datasources>
    <datasource name='Parameters' hasconnection='false' inline='true'>
      <column caption='Scale' name='[Parameter 1]' datatype='string' role='measure'
              param-domain-type='list' type='nominal' value='&quot;K&quot;'>
        <members>
          <member alias='Thousands' value='&quot;K&quot;'/>
          <member alias='Millions' value='&quot;M&quot;'/>
        </members>
      </column>
    </datasource>
    <datasource name='sqlproxy.1' caption='Sales (published)'>
      <repository-location id='salesds' path='/datasources' site='s'/>
      <connection class='sqlproxy' dbname='salesds' server='tableau.example'/>
      <column caption='Scaled Amount' name='[Calculation_1]' datatype='real' role='measure'>
        <calculation class='tableau'
          formula='SUM([amount]) / (CASE [Parameters].[Parameter 1] WHEN "K" THEN 1000 ELSE 1000000 END)'/>
      </column>
      <column caption='Region' name='[Calculation_2]' datatype='string' role='dimension'>
        <calculation class='tableau' formula='[region]'/>
      </column>
      <column caption='Area' name='[region (group)]' datatype='string' role='dimension'>
        <calculation class='categorical-bin' column='[region]' new-bin='true'>
          <bin value='&quot;North&quot;'><value>&quot;NO&quot;</value><value>&quot;SE&quot;</value></bin>
          <bin value='&quot;South&quot;'><value>&quot;IT&quot;</value></bin>
        </calculation>
      </column>
    </datasource>
  </datasources>
  <shared-views>
    <shared-view name='sqlproxy.1'>
      <filter class='categorical' column='[sqlproxy.1].[none:currency:nk]'>
        <groupfilter function='member' level='[none:currency:nk]' member='&quot;USD&quot;'/>
      </filter>
    </shared-view>
  </shared-views>
  <worksheets>
    <worksheet name='Amount by region'>
      <table>
        <view>
          <datasources><datasource name='sqlproxy.1' caption='Sales (published)'/></datasources>
          <datasource-dependencies datasource='sqlproxy.1'/>
          <filter class='categorical' column='[sqlproxy.1].[none:region:nk]'>
            <groupfilter function='except'>
              <groupfilter function='level-members' level='[none:region:nk]'/>
              <groupfilter function='member' level='[none:region:nk]' member='%null%'/>
            </groupfilter>
          </filter>
          <filter class='categorical' column='[sqlproxy.1].[:Measure Names]'>
            <groupfilter function='member' member='&quot;x&quot;'/>
          </filter>
        </view>
        <panes><pane><mark class='Bar'/>
          <encodings><color column='[sqlproxy.1].[:Measure Names]'/></encodings>
        </pane></panes>
        <rows>[sqlproxy.1].[none:Calculation_2:nk]</rows>
        <cols>[sqlproxy.1].[usr:Calculation_1:qk]</cols>
      </table>
    </worksheet>
  </worksheets>
</workbook>
'''


@pytest.fixture()
def facts(tmp_path):
    (tmp_path / "wb.twb").write_text(TWB, encoding="utf-8")
    (tmp_path / "sales_ds.tds").write_text(TDS, encoding="utf-8")
    return tableau.parse(tmp_path)


def _ws(facts):
    return next(u for u in facts["usage"] if u["unit_id"] == "tableau::Amount by region")


def test_measure_names_pills_do_not_crash_or_leak(facts):
    """`[:Measure Names]` on an encoding or a filter has no field name. It used to crash the
    encoding loop, and the filter became a filter on the empty column."""
    ws = _ws(facts)
    assert "" not in ws["columns"] and "" not in ws["measures"]
    assert all(f["column"] for f in ws["filters"])


def test_a_published_datasource_adopts_its_tds_lineage(facts):
    """A workbook on a published datasource carries only a `sqlproxy` connection; the real
    table is in the .tds, whose ROOT is the datasource (a descendant search never saw it).
    They are linked by the repository-location id."""
    names = {t["name"] for t in facts["tables"]}
    assert any("FCT_SALES" in n.upper() for n in names), names
    assert not facts["_unresolved_published"]


def test_calcs_are_referenced_by_caption_and_columns_by_name(facts):
    ws = _ws(facts)
    assert "Scaled Amount" in ws["measures"]       # a calc pill resolves to its caption
    assert "Region (calc)" in ws["columns"]     # captioned like the `region` column: kept distinct
    cols = {c["name"]: c for t in facts["tables"] for c in t["columns"]}
    assert cols["amount"]["source_column"] == "amount"   # a column keeps its warehouse name


def test_parameter_references_use_the_caption_and_carry_the_domain(facts):
    m = next(m for m in facts["measures"] if m["name"] == "Scaled Amount")
    assert "[Parameters].[Scale]" in m["formula"]
    p = next(p for p in _ws(facts)["parameters"] if p["name"] == "Scale")
    assert p["default"] == '"K"'
    assert [d["alias"] for d in p["domain"]] == ["Thousands", "Millions"]


def test_shared_view_filters_reach_every_worksheet(facts):
    """"Apply to all worksheets using this data source" lives in <shared-views>, outside
    every worksheet. Unread, the statement summed every currency at once."""
    f = {f["column"]: f for f in _ws(facts)["filters"]}
    assert f["currency"]["value"] == "USD" and f["currency"]["scope"] == "datasource"


def test_an_except_filter_is_an_exclusion(facts):
    """`function='except'` over (all members, X) hides X. Read as a member list it kept ONLY
    X — "hide NULL" became "only NULL"."""
    f = {f["column"]: f for f in _ws(facts)["filters"]}
    assert f["region"]["op"] == "not_in"


def test_a_group_field_becomes_a_case_over_its_base_column(facts):
    cols = {c["name"]: c for t in facts["tables"] for c in t["columns"]}
    area = cols["Area"]["formula"]
    assert area.startswith("CASE [region]") and 'WHEN "IT" THEN "South"' in area


# ---------------------------------------------------------------------------- compiler
def test_case_if_and_boolean_logic_compile(rules):
    sql = calc(rules, 'IF [a] > 0 AND NOT [b] = "x" THEN 1 ELSEIF [c] IN ("p", "q") '
                      'THEN 2 ELSE -1 END')
    assert "CASE WHEN" in sql and " AND " in sql and "NOT" in sql and "IN ('p', 'q')" in sql
    sqlglot.parse_one(f"SELECT {sql} FROM x t", read="duckdb")


def test_double_quoted_strings_and_string_plus(rules):
    """Tableau's string literal is double-quoted and `+` concatenates text; in SQL a
    double-quoted token is an IDENTIFIER and `+` on text is an error or a cast."""
    sql = calc(rules, '[code] + " - " + [label]')
    assert "||" in sql and "' - '" in sql and '"' not in sql


def test_keywords_are_not_lexed_as_fields(rules):
    sql = calc(rules, 'CASE [k] WHEN "a" THEN [x] ELSE [y] END')
    assert "t.then" not in sql.lower() and "t.else" not in sql.lower()


def test_line_comments_are_stripped(rules):
    assert "//" not in calc(rules, "SUM([x]) // the total\n")


def test_a_case_on_a_constant_keeps_only_its_branch(rules):
    """A parameter at its default turns `CASE [Parameters].[P]` into a CASE on a constant.
    Every other branch then drags its columns into the statement for nothing."""
    tp = TP.Params({"usage": [{"parameters": [{"name": "P", "default": '"B"'}]}]})
    sql = calc(rules, tp.fix('CASE [Parameters].[P] WHEN "A" THEN [x] WHEN "B" THEN [y] END'))
    assert "t.y" in sql and "t.x" not in sql


def test_an_unknown_reference_is_refused_not_guessed(rules):
    with pytest.raises(B.CompileError):
        B.compile_expression("[Calculation_99 (copy)]", "tableau-calc", rules, "t", "duckdb")


def _unit(**kw):
    u = {"unit_id": "tableau::w", "warehouse_tables": ["retail.fct_sales"], "group_by": [],
         "measures": [], "filters": [], "top_n": None, "join_graph": [],
         "expression_language": "tableau-calc"}
    u.update(kw)
    return u


COLS = {"retail.fct_sales": {"amount", "region", "currency"}}


def test_a_tableau_calc_inlines_another_calc(rules):
    """Only DAX measures were inlined; a Tableau calc naming another calc was refused."""
    r = B.compile_unit(_unit(measures=[{
        "name": "Double Net", "aggregation": "custom", "formula": "[Net] * 2",
        "formula_language": "tableau-calc"}]), rules, "duckdb",
        measures={"net": "SUM([amount]) - SUM([tax])"})
    assert "SUM(t.amount)" in r.sql and "SUM(t.tax)" in r.sql, (r.coverage, r.reason)


def test_the_shelf_aggregation_wraps_a_row_level_calc(rules):
    """Trap 1: a row-level calc on a SUM() shelf is summed by Tableau. Dropped, the statement
    returns one value per row."""
    r = B.compile_unit(_unit(measures=[{
        "name": "Amount K", "aggregation": "sum", "formula": "[amount] / 1000",
        "formula_language": "tableau-calc"}]), rules, "duckdb", columns=COLS)
    assert "SUM(" in r.sql, r.sql


def test_an_exclude_filter_compiles_to_not_in_and_keeps_nulls_out(rules):
    r = B.compile_unit(_unit(
        measures=[{"name": "amount", "aggregation": "sum", "formula": None,
                   "formula_language": None}],
        filters=[{"stage": "dimension", "column": "region", "op": "not_in",
                  "value": "%null%", "scope": "worksheet", "evidence": "x"}]),
        rules, "duckdb", columns=COLS)
    assert "region IS NOT NULL" in r.sql, r.sql


def test_a_filter_on_an_aggregating_calc_is_a_having(rules):
    """SQL refuses an aggregate in WHERE, and Tableau applies such a filter after
    aggregation."""
    r = B.compile_unit(_unit(
        group_by=["region"],
        measures=[{"name": "amount", "aggregation": "sum", "formula": None,
                   "formula_language": None}],
        filters=[{"stage": "dimension", "column": "Big", "op": "in", "value": ["True"],
                  "scope": "worksheet", "evidence": "x"}]),
        rules, "duckdb", columns=COLS, measures={"big": "SUM([amount]) > 100"})
    assert "HAVING (SUM(t.amount) > 100)" in r.sql and "WHERE" not in r.sql, r.sql


def test_string_plus_between_text_expressions_is_concatenation(rules):
    """`IFNULL([a], "") + IFNULL([b], "")` builds a label; neither side is a bare literal, so
    the `+` used to stay arithmetic — SQL no engine runs."""
    sql = calc(rules, 'IFNULL([a], "") + IFNULL([b], "") + IFNULL([c], "")')
    assert "||" in sql and " + " not in sql, sql
    sqlglot.parse_one(f"SELECT {sql} FROM x t", read="duckdb")


def test_numeric_plus_stays_arithmetic(rules):
    assert " + " in calc(rules, "[a] + ([b])")


TWB_SHADOW = '''<?xml version='1.0'?>
<workbook>
  <datasources>
    <datasource name='ds' caption='Sales'>
      <connection class='snowflake' dbname='RETAIL' schema='MERCH'>
        <relation name='FCT_SALES' table='[MERCH].[FCT_SALES]' type='table'/>
      </connection>
      <column name='[year]' datatype='integer' role='dimension' type='ordinal'/>
      <column name='[month]' datatype='integer' role='dimension' type='ordinal'/>
      <column name='[amount]' datatype='real' role='measure' type='quantitative'/>
      <column caption='Month' name='[Calculation_1]' datatype='real' role='dimension'>
        <calculation class='tableau' formula='FLOAT([month])'/>
      </column>
      <column caption='Date' name='[Calculation_2]' datatype='date' role='dimension'>
        <calculation class='tableau' formula='MAKEDATE([year],[month],1)'/>
      </column>
    </datasource>
  </datasources>
  <worksheets>
    <worksheet name='By month'>
      <table><view><datasources><datasource name='ds'/></datasources>
        <datasource-dependencies datasource='ds'/></view>
        <panes><pane><mark class='Bar'/></pane></panes>
        <rows>[ds].[none:Calculation_1:ok]</rows><cols>[ds].[sum:amount:qk]</cols>
      </table>
    </worksheet>
  </worksheets>
</workbook>
'''


def test_a_calc_captioned_like_a_column_does_not_capture_it(tmp_path):
    """A calc captioned "Month" (FLOAT([month])) used to capture every `[month]`, so
    MAKEDATE([year],[month],1) built its date from '7.0'. The calc keeps a readable,
    distinct name and the column stays the column."""
    (tmp_path / "wb.twb").write_text(TWB_SHADOW, encoding="utf-8")
    facts = tableau.parse(tmp_path / "wb.twb")
    cols = {c["name"]: c for t in facts["tables"] for c in t["columns"]}
    assert "Month (calc)" in cols and cols["month"]["source_column"] == "month"
    assert cols["Date"]["formula"] == "MAKEDATE([year],[month],1)"
    ws = next(u for u in facts["usage"] if u["unit_id"] == "tableau::By month")
    assert "Month (calc)" in ws["columns"]


# --------------------------------------------------------------------- A3 / C4, end to end


Tests = pytest.cases(globals())
