"""Tableau filters and data sources that used to be refused by name, from the file to rows.

Each case was first seen live (Tableau Cloud, view data and VizQL Data Service; the specs
under internal/tests/live/scenarios/specs/tableau name them) and is pinned here on DuckDB:

* a hidden member (`kind='hide'`) still counts in a calculation across the view's rows;
* a range of members, an Exclude ticked on a condition;
* a Top N whose count is a parameter, a condition and a calc naming parameters, a date
  parameter (a date literal);
* relative dates anchored (`period-anchor`), "to date" (`include-future='false'`), by week;
* aliases shown as the member's label;
* the user functions of a domain or a group, for the run's viewer; a user name only as a
  bind placeholder;
* Initial SQL that only tags the session; a connection's own database for each table.
"""
from __future__ import annotations

import plain_pytest as pytest

import json
import re


from engine_steps import READER_DATA
from metrics_agent import sockets
from metrics_agent.lib import rules as R
from metrics_agent.plugs.readers import bicompile as B
from metrics_agent.plugs.readers import tableau
from metrics_agent.plugs.readers import tableau_params as TP
from test_tableau_filter_forms import (BY_REGION, REGION, ROWS, _compile, _connection, _ds, _inst,
                                  _relative, _rows, _sheet, _sql, _sum_by, _workbook)
from test_tableau_filter_forms import db  # noqa: F401 - the shared DuckDB fixture

RULES = R.load(READER_DATA / "bi_compiler_rules.yml")


def _member_filter(body: str, kind: str = "") -> str:
    k = f" kind='{kind}'" if kind else ""
    return (f"<filter class='categorical' column='[federated.o].[none:region:nk]'{k}>"
            f"{body}</filter>")


EXCLUDE_EAST = ("<groupfilter function='except' user:ui-enumeration='exclusive'>"
                "<groupfilter function='level-members' level='[none:region:nk]' />"
                "<groupfilter function='member' level='[none:region:nk]' "
                "member='&quot;East&quot;' /></groupfilter>")


# ------------------------------------------------------------- hide, member range, exclude
def test_a_hidden_member_is_left_out_of_the_view_only(tmp_path, db):  # noqa: F811
    """kind='hide': with nothing computed across the rows, the same rows as an exclude."""
    wb = _workbook(_ds(), _sheet("s", rows=BY_REGION, insts=REGION,
                                 filters=_member_filter(EXCLUDE_EAST, "hide")))
    got = _compile(tmp_path, {"w.twb": wb}, "w.twb")
    want = {k: v for k, v in _sum_by(ROWS, lambda r: r[3]).items() if k != "East"}
    assert _rows(db, _sql(got, "s")) == want


def test_a_hidden_member_still_counts_in_a_running_sum(db):  # noqa: F811
    """Seen live: hiding ONLINE leaves PARTNER's running sum with ONLINE in it."""
    unit = {"unit_id": "u", "warehouse_tables": ["shop.sales.orders"], "group_by": ["region"],
            "measures": [{"name": "run", "formula": "RUNNING_SUM(SUM([amount]))",
                          "formula_language": "tableau-calc", "aggregation": "custom",
                          "table_calc": {"addressing": ["region"], "partitioning": []}}],
            "filters": [{"scope": "worksheet", "stage": "display", "column": "region",
                         "op": "not_in", "value": ["East"], "evidence": "t"}],
            "top_n": None, "join_graph": [], "expression_language": "tableau-calc"}
    r = B.compile_unit(unit, RULES, "duckdb",
                       columns={"shop.sales.orders": {"region", "amount"}})
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert re.search(r"\)\s*h\s*WHERE", r.sql)
    got = dict(db.execute(r.sql).fetchall())
    totals = _sum_by(ROWS, lambda r_: r_[3])
    # Regions in order, NULL first; East's amount is in West's running sum, its row is not.
    order = [None, "North", "Test", "West"]
    assert "East" not in got
    assert round(got["West"], 6) == round(sum(totals.values()), 6)
    assert round(got["North"], 6) == round(totals[None] + totals["East"] + totals["North"], 6)
    assert list(got) == order or set(got) == set(order)


def test_a_range_of_members_keeps_both_ends(tmp_path, db):  # noqa: F811
    rng = ("<groupfilter from='&quot;East&quot;' function='range' level='[none:region:nk]' "
           "to='&quot;Test&quot;' />")
    wb = _workbook(_ds(), _sheet("s", rows=BY_REGION, insts=REGION, filters=_member_filter(rng)))
    got = _compile(tmp_path, {"w.twb": wb}, "w.twb")
    want = {k: v for k, v in _sum_by(ROWS, lambda r: r[3]).items()
            if k is not None and "East" <= k <= "Test"}
    assert _rows(db, _sql(got, "s")) == want


def test_an_excluded_condition_keeps_the_members_that_fail_it(tmp_path, db):  # noqa: F811
    cond = ("<groupfilter function='except' user:ui-enumeration='exclusive'>"
            "<groupfilter function='level-members' level='[none:region:nk]' />"
            "<groupfilter expression='SUM([amount]) &gt; 100' function='filter'>"
            "<groupfilter function='level-members' level='[none:region:nk]' />"
            "</groupfilter></groupfilter>")
    wb = _workbook(_ds(), _sheet("s", rows=BY_REGION, insts=REGION, filters=_member_filter(cond)))
    got = _compile(tmp_path, {"w.twb": wb}, "w.twb")
    want = {k: v for k, v in _sum_by(ROWS, lambda r: r[3]).items() if v <= 100}
    assert _rows(db, _sql(got, "s")) == want


# ------------------------------------------------------------------------ parameters
PARAMS = """
      <column caption='Top N' datatype='integer' name='[Parameter 1]' param-domain-type='range'
              role='measure' type='quantitative' value='2'>
        <calculation class='tableau' formula='2' />
      </column>
      <column caption='Floor' datatype='real' name='[Parameter 2]' param-domain-type='any'
              role='measure' type='quantitative' value='100'>
        <calculation class='tableau' formula='100' />
      </column>
      <column caption='Since' datatype='date' name='[Parameter 3]' param-domain-type='any'
              role='measure' type='quantitative' value='#2025-01-01#'>
        <calculation class='tableau' formula='#2025-01-01#' />
      </column>"""


def test_a_top_n_counts_from_its_parameters_current_value(tmp_path, db):  # noqa: F811
    top = _member_filter(
        "<groupfilter count='[Parameters].[Parameter 1]' end='top' function='end' "
        "units='records'><groupfilter direction='DESC' expression='SUM([amount])' "
        "function='order'><groupfilter function='level-members' level='[none:region:nk]' />"
        "</groupfilter></groupfilter>")
    cond = _member_filter("<groupfilter expression='SUM([amount]) &gt; [Parameters].[Parameter 2]'"
                          " function='filter'><groupfilter function='level-members' "
                          "level='[none:region:nk]' /></groupfilter>")
    wb = _workbook(_ds(), _sheet("top", rows=BY_REGION, insts=REGION, filters=top),
                   _sheet("cond", rows=BY_REGION, insts=REGION, filters=cond), params=PARAMS)
    got = _compile(tmp_path, {"w.twb": wb}, "w.twb")
    totals = _sum_by(ROWS, lambda r: r[3])
    best = dict(sorted(totals.items(), key=lambda kv: -kv[1])[:2])
    assert _rows(db, _sql(got, "top")) == best
    assert _rows(db, _sql(got, "cond")) == {k: v for k, v in totals.items() if v > 100}


def test_a_date_parameter_is_a_date(tmp_path, db):  # noqa: F811
    calc = ("<column caption='Since Amount' datatype='real' name='[Calculation_1]' "
            "role='measure' type='quantitative'><calculation class='tableau' "
            "formula='SUM(IIF([order_date] &gt;= [Parameters].[Parameter 3], [amount], 0))' />"
            "</column>")
    wb = _workbook(_ds(calc), _sheet("s", rows=BY_REGION, insts=REGION
                                     + _inst("Calculation_1", "User", "usr:Calculation_1:qk"),
                                     measure="usr:Calculation_1:qk"), params=PARAMS)
    got = _compile(tmp_path, {"w.twb": wb}, "w.twb")
    assert "CAST('2025-01-01' AS DATE)" in _sql(got, "s")
    want = _sum_by([r for r in ROWS if r[0] and r[0] >= "2025-01-01"], lambda r: r[3])
    rows = _rows(db, _sql(got, "s"))
    assert {k: v for k, v in rows.items() if v} == want


def test_a_bin_whose_size_a_parameter_sets_is_that_parameters_value(tmp_path, db):  # noqa: F811
    """`size-parameter='[Parameters].[Parameter 2]'` (Floor, 100) wins over `size` (seen live:
    the view's bins were the parameter's width): each amount's bin is FLOOR(x / 100) * 100.
    Before, a bin sized by a parameter was refused by name."""
    binned = ("<column caption='Amount Bin' datatype='integer' name='[amount (bin)]' "
              "role='dimension' type='ordinal'><calculation class='bin' decimals='0' "
              "formula='[amount]' peg='0' size='7' "
              "size-parameter='[Parameters].[Parameter 2]' /></column>")
    wb = _workbook(_ds(binned),
                   _sheet("s", rows="[federated.o].[none:amount (bin):ok]",
                          insts=_inst("amount (bin)", "None", "none:amount (bin):ok")),
                   params=PARAMS)
    got = _compile(tmp_path, {"w.twb": wb}, "w.twb")
    sql = _sql(got, "s")
    assert "/ 100" in sql, sql
    want = _sum_by(ROWS, lambda r: None if r[1] is None else (r[1] // 100) * 100)
    assert _rows(db, sql) == want


# -------------------------------------------------------------------- relative dates
def test_an_anchored_relative_date_counts_from_its_period_anchor(tmp_path, db):  # noqa: F811
    flt = _relative("month", -2, 0, "period-anchor='#2025-04-15#' ")
    wb = _workbook(_ds(), _sheet("s", rows=BY_REGION, filters=flt,
                                 insts=REGION + _inst("order_date", "None", "none:order_date:qk")))
    got = _compile(tmp_path, {"w.twb": wb}, "w.twb")
    want = _sum_by([r for r in ROWS if r[0] and "2025-02-01" <= r[0] < "2025-05-01"],
                   lambda r: r[3])
    assert _rows(db, _sql(got, "s")) == want


def test_to_date_ends_at_the_anchor_day(tmp_path, db):  # noqa: F811
    flt = _relative("year", 0, 0, "period-anchor='#2025-04-01#' ").replace(
        "include-future='true'", "include-future='false'")
    wb = _workbook(_ds(), _sheet("s", rows=BY_REGION, filters=flt,
                                 insts=REGION + _inst("order_date", "None", "none:order_date:qk")))
    got = _compile(tmp_path, {"w.twb": wb}, "w.twb")
    want = _sum_by([r for r in ROWS if r[0] and "2025-01-01" <= r[0] <= "2025-04-01"],
                   lambda r: r[3])
    assert _rows(db, _sql(got, "s")) == want


def test_to_date_from_today_ends_now(tmp_path):
    flt = _relative("month", 0, 0).replace("include-future='true'", "include-future='false'")
    wb = _workbook(_ds(), _sheet("s", rows=BY_REGION, filters=flt,
                                 insts=REGION + _inst("order_date", "None", "none:order_date:qk")))
    sql = _sql(_compile(tmp_path, {"w.twb": wb}, "w.twb"), "s")
    assert "<= CAST(current_localtimestamp() AS TIMESTAMP)" in sql


def test_to_date_ends_now_in_the_time_zone_the_viewer_file_states(tmp_path, db):  # noqa: F811
    """"to date" on a date and time ends at the current moment where the BI tool
    reads it (Tableau Cloud: the site's local time, seen live), which the viewer file states
    (`time_zone`, the Tableau plug's setting); the zoned clock is the dialect's rule row."""
    flt = _relative("month", 0, 0).replace("include-future='true'", "include-future='false'")
    wb = _workbook(_ds(), _sheet("s", rows=BY_REGION, filters=flt,
                                 insts=REGION + _inst("order_date", "None", "none:order_date:qk")))
    viewer = json.dumps({"contract_version": "1.0", "time_zone": "Asia/Tokyo"})
    sql = _sql(_compile(tmp_path, {"w.twb": wb, "viewer.json": viewer}, "w.twb"), "s")
    assert "<= CAST(timezone('Asia/Tokyo', current_timestamp) AS TIMESTAMP)" in sql
    db.execute(sql).fetchall()


def test_a_relative_date_counts_its_periods_from_today_in_the_viewers_time_zone(tmp_path, db):  # noqa: F811,E501
    """With a time zone stated, "today" is read there too, not from the session's date: near
    the session's midnight the two dates differ, and "this month to date" from the session's
    date would start a month the zone has not reached (no row) while the tool shows the zone's
    month. The same holds for a window that is not to date."""
    zone = "CAST(CAST(timezone('Pacific/Kiritimati', current_timestamp) AS TIMESTAMP) AS DATE)"
    viewer = json.dumps({"contract_version": "1.0", "time_zone": "Pacific/Kiritimati"})
    for future in ("true", "false"):
        flt = _relative("month", -1, 0).replace("include-future='true'",
                                                f"include-future='{future}'")
        wb = _workbook(_ds(), _sheet("s", rows=BY_REGION, filters=flt,
                                     insts=REGION + _inst("order_date", "None",
                                                          "none:order_date:qk")))
        sql = _sql(_compile(tmp_path / future, {"w.twb": wb, "viewer.json": viewer}, "w.twb"),
                   "s")
        assert sql.count(zone) >= 2 and "CURRENT_DATE" not in sql, sql
        db.execute(sql).fetchall()


def test_a_relative_week_counts_from_the_stated_start_of_week(tmp_path):
    opts = ("<overridable-settings><date-options fiscal-year-start='january' "
            "start-of-week='monday' /></overridable-settings>")
    wb = _workbook(_ds(date_options=opts),
                   _sheet("s", rows=BY_REGION, filters=_relative("week", 0, 0),
                          insts=REGION + _inst("order_date", "None", "none:order_date:qk")))
    assert "- 1 + 7, 7)" in _sql(_compile(tmp_path, {"w.twb": wb}, "w.twb"), "s")


# ------------------------------------------------------------------------- aliases
def test_an_alias_is_the_label_its_row_shows(tmp_path, db):  # noqa: F811
    cols = ("<column caption='Region' datatype='string' name='[region]' role='dimension' "
            "type='nominal'><aliases><alias key='&quot;East&quot;' value='Eastern' />"
            "<alias key='%null%' value='No region' /></aliases></column>")
    ds = _ds().replace("<column name='[region]' datatype='string' role='dimension' "
                       "type='nominal' />", cols)
    wb = _workbook(ds, _sheet("s", rows=BY_REGION, insts=REGION))
    got = _compile(tmp_path, {"w.twb": wb}, "w.twb")
    totals = _sum_by(ROWS, lambda r: r[3])
    want = {{"East": "Eastern", None: "No region"}.get(k, k): v for k, v in totals.items()}
    assert _rows(db, _sql(got, "s")) == want


# ------------------------------------------------------------------- user functions
def _with_viewer(tmp_path, viewer: dict | None, calc: str):
    col = (f"<column caption='Mine' datatype='real' name='[Calculation_1]' role='measure' "
           f"type='quantitative'><calculation class='tableau' formula={calc} /></column>")
    wb = _workbook(_ds(col), _sheet("s", rows=BY_REGION, insts=REGION
                                    + _inst("Calculation_1", "User", "usr:Calculation_1:qk"),
                                    measure="usr:Calculation_1:qk"))
    files = {"w.twb": wb}
    if viewer is not None:
        files["viewer.json"] = json.dumps({"contract_version": "1.0", **viewer})
    return _compile(tmp_path, files, "w.twb")["s"]


def test_a_group_test_is_compiled_for_the_runs_viewer(tmp_path, db):  # noqa: F811
    unit = _with_viewer(tmp_path, {"groups": ["Sales"], "source": "test"},
                        "'SUM(IIF(ISMEMBEROF(&quot;Sales&quot;), [amount], 0))'")
    assert unit.get("sql") and not unit.get("refusal"), unit
    assert _rows(db, unit["sql"]) == _sum_by(ROWS, lambda r: r[3])


def test_a_group_test_with_no_viewer_is_refused_by_name(tmp_path):
    unit = _with_viewer(tmp_path, None, "'SUM(IIF(ISMEMBEROF(&quot;Sales&quot;), [amount], 0))'")
    assert "names no viewer" in unit["refusal"]


def test_a_user_name_is_a_bind_placeholder_never_a_value(tmp_path):
    """The statement is filtered to whoever runs it (tests/test_viewer_bind.py binds it)."""
    unit = _with_viewer(tmp_path, {"groups": [], "domain": "corp"},
                        "'SUM(IIF(USERNAME() = &quot;x&quot;, [amount], 0))'")
    assert not unit.get("refusal"), unit
    assert "$viewer_user_name = 'x'" in unit["sql"], unit["sql"]


def test_a_comparison_with_a_scrubbed_address_reads_it_as_a_bind_placeholder(tmp_path):
    """A1 scrubs an e-mail literal in a formula (guardrail 8) into a numbered marker. Compiled
    as it is left, the statement would compare with the marker and be silently 0 for every
    region; A3 reads it as a bind placeholder instead, never the value (lib/withheld)."""
    unit = _with_viewer(tmp_path, {"groups": []},
                        "'SUM(IIF([owner] = &quot;a.b@example.test&quot;, [amount], 0))'")
    assert unit.get("sql") and not unit.get("refusal"), unit
    assert "withheld_1" in unit["sql"] and "<redacted" not in unit["sql"]
    assert "a.b@example.test" not in unit["sql"]


def test_viewer_fix_keeps_strings_and_names_as_they_are():
    v = {"groups": ["A"], "domain": "corp"}
    assert TP.viewer_fix('ISMEMBEROF("a") AND "ISMEMBEROF(\'b\')"', v) == \
        'TRUE AND "ISMEMBEROF(\'b\')"'
    assert TP.viewer_fix("USERDOMAIN() + USERNAME()", v) == '"corp" + USERNAME()'
    assert TP.viewer_fix("ISMEMBEROF('A')", {"domain": "corp"}) == "ISMEMBEROF('A')"


def test_a_viewer_file_holding_a_name_is_refused(tmp_path):
    (tmp_path / "viewer.json").write_text(json.dumps({"contract_version": "1.0",
                                                      "name": "someone"}), encoding="utf-8")
    with pytest.raises(tableau.TableauError, match="not a viewer file"):
        tableau._viewer(tmp_path / "w.twb")


# ----------------------------------------------------------------------- Initial SQL
@pytest.mark.parametrize("sql,why", [
    ("ALTER SESSION SET QUERY_TAG = 'bi'; USE WAREHOUSE wh", None),
    ("alter session set statement_timeout_in_seconds = 60", None),
    ("ALTER SESSION SET TIMEZONE = 'UTC'", "it sets TIMEZONE"),
    ("CREATE TEMPORARY TABLE t AS SELECT 1", "it runs CREATE TEMPORARY"),
    ("USE ROLE analyst", "it runs USE ROLE"),
    ("ALTER SESSION SET QUERY_TAG = [TableauServerUser]", "Tableau parameter"),
], ids=["tag-and-warehouse", "timeout", "timezone", "temp-table", "role", "parameter"])
def test_initial_sql_is_read_without_it_only_when_it_cannot_change_a_result(sql, why):
    got = tableau._initial_sql_effect(sql, "snowflake")
    assert got == why if why is None else why in got


def test_initial_sql_on_another_dialect_is_refused_by_name():
    assert "no list of settings" in tableau._initial_sql_effect("SET x = 1", "duckdb")


# ----------------------------------------------------------- connections and tables
def test_each_table_is_read_through_its_own_named_connection():
    """A leaf names its own connection: the element's truth value (False with no children)
    once sent every leaf through the first connection."""
    conn = """
      <connection class='federated'>
        <named-connections>
          <named-connection name='a'><connection class='snowflake' dbname='DB_A' schema='S' /></named-connection>
          <named-connection name='b'><connection class='snowflake' dbname='DB_B' schema='S' /></named-connection>
        </named-connections>
        <relation type='collection'>
          <relation connection='a' name='T1' table='[S].[T1]' type='table' />
          <relation connection='b' name='T2' table='[S].[T2]' type='table' />
        </relation>
      </connection>"""
    ds = tableau.ET.fromstring(f"<datasource name='d'>{conn}</datasource>")
    assert tableau._reads(ds, "snowflake") == ["db_a.s.t1", "db_b.s.t2"]


def test_a_blend_links_on_the_fields_both_data_sources_hold(tmp_path):
    second = _ds(name="federated.t", caption="Targets",
                 connection=_connection("<relation connection='duck.1' name='targets' "
                                        "table='[sales].[targets]' type='table' />"))
    second = re.sub(r"<column name='\[(order_date|amount|discount|customer)\]'[^>]*/>", "",
                    second)
    wb = _workbook(_ds() + second, _sheet("s", rows=BY_REGION, insts=REGION).replace(
        "<datasource-dependencies datasource='federated.o'>",
        "<datasource-dependencies datasource='federated.o'>", 1).replace(
        "</datasource-dependencies>", "</datasource-dependencies>"
        "<datasource-dependencies datasource='federated.t'>"
        "<column datatype='string' name='[region]' role='dimension' type='nominal' />"
        "</datasource-dependencies>", 1))
    (tmp_path / "w.twb").write_text(wb, encoding="utf-8")
    facts = tableau.parse(tmp_path / "w.twb", dialect="duckdb")
    blends = [r for r in facts["relationships"] if r["kind"] == "blend"]
    assert [(r["from_column"], r["to_column"]) for r in blends] == [("region", "region")]


def _custom_link_workbook(source: str, target: str, key: str, value: str,
                          caption: str | None = None) -> str:
    second = _ds(name="federated.t", caption="Targets",
                 connection=_connection("<relation connection='duck.1' name='targets' "
                                        "table='[sales].[targets]' type='table' />"))
    second = re.sub(r"<column name='\[(order_date|amount|discount|customer)\]'[^>]*/>", "",
                    second).replace("name='[region]'", "name='[area]'")
    if caption:
        second = second.replace("name='[area]'", f"caption='{caption}' name='[area]'", 1)
    maps = (f"<datasource-relationships><datasource-relationship source='{source}' "
            f"target='{target}'><column-mapping><map key='{key}' value='{value}' />"
            "</column-mapping></datasource-relationship></datasource-relationships>"
            if source else "")
    return _workbook(_ds() + second, _sheet("s", rows=BY_REGION, insts=REGION).replace(
        "</datasource-dependencies>", "</datasource-dependencies>"
        "<datasource-dependencies datasource='federated.t'>"
        "<column datatype='string' name='[area]' role='dimension' type='nominal' />"
        "</datasource-dependencies>", 1)).replace("</datasources>", "</datasources>" + maps, 1)


@pytest.mark.parametrize("source,target,key,value,linked", [
    # The editor's form: bare data source names, each end qualified, either way round.
    ("federated.o", "federated.t", "[federated.o].[region]", "[federated.t].[area]", True),
    ("federated.o", "federated.t", "[federated.t].[area]", "[federated.o].[region]", True),
    ("federated.t", "federated.o", "[federated.o].[region]", "[federated.t].[area]", True),
    # Forms Tableau keeps in the file but links nothing on (probed live, step 39): the data
    # sources in brackets, or the map's ends unqualified.
    ("[federated.o]", "[federated.t]", "[federated.o].[region]", "[federated.t].[area]", False),
    ("federated.o", "federated.t", "[region]", "[area]", False),
])
def test_a_blend_links_on_a_custom_mapping_of_two_differently_named_fields(
        tmp_path, source, target, key, value, linked):
    """Edit Blend Relationships maps a primary field to a secondary field of
    another name (`<datasource-relationships>`, after the data sources). Tableau links on it
    only in the form the editor saves; any other renders the secondary's total on every row,
    so the reader links nothing there either."""
    (tmp_path / "w.twb").write_text(_custom_link_workbook(source, target, key, value), encoding="utf-8")
    facts = tableau.parse(tmp_path / "w.twb", dialect="duckdb")
    blends = [r for r in facts["relationships"] if r["kind"] == "blend"]
    assert [(r["from_column"], r["to_column"]) for r in blends] == (
        [("region", "area")] if linked else [])


def test_a_blend_links_on_a_secondary_field_renamed_to_the_primary_fields_name(tmp_path):
    """A secondary field renamed in the workbook to the primary field's name links on it
    (Tableau links fields of the same name; checked live: the renamed field links)."""
    (tmp_path / "w.twb").write_text(_custom_link_workbook("", "", "", "", caption="region"), encoding="utf-8")
    facts = tableau.parse(tmp_path / "w.twb", dialect="duckdb")
    blends = [r for r in facts["relationships"] if r["kind"] == "blend"]
    assert [(r["from_column"], r["to_column"]) for r in blends] == [("region", "area")]


@pytest.mark.parametrize("attrs,why", [
    ("count='1000' units='records'", "its first 1000 rows"),
    ("count='10' units='percent'", "a sample"),
], ids=["top-rows", "sample"])
def test_an_extract_of_some_rows_is_refused_by_name(tmp_path, attrs, why):
    """Tableau keeps the source's first rows (or a random draw) at refresh; no
    statement states which. An extract of every row (count -1) is read as the live table."""
    ext = f"<extract enabled='true' {attrs}><connection class='hyper' /></extract>"
    wb = _workbook(_ds(ext), _sheet("s", rows=BY_REGION, insts=REGION))
    got = _compile(tmp_path, {"w.twb": wb}, "w.twb")
    assert why in got["s"]["refusal"]


class _Session:
    """The REST calls the fetch's viewer lookup makes, answered from memory."""
    user_id = "0f0e0d0c-0b0a-4908-8706-050403020100"
    site_id = "1a1b1c1d-1e1f-4a2b-8c2d-2e2f30313233"
    route = "personal-access-token"

    def get_json(self, path, query=None):
        return {"user": {"name": "someone@example.com", "fullName": "Some One",
                         "domain": {"name": "external"}}}

    def paged(self, path, outer, inner, query=None, *, max_pages=1000):
        yield from [{"name": "All Users"}, {"name": "Sales"}]


def test_the_fetch_records_a_viewer_only_when_asked_and_never_its_name():
    from metrics_agent_tableau import fetch as F
    off = F.Fetcher(_Session(), max_depth=1, max_bytes=1)
    assert off.viewer() is None
    on = F.Fetcher(_Session(), max_depth=1, max_bytes=1, record_viewer=True)
    v = on.viewer()
    assert v == {"contract_version": "1.0", "domain": "external",
                 "groups": ["All Users", "Sales"], "source": "the fetch's sign-in "
                 "(personal-access-token)", "user_name_bindable": True}
    zoned = F.Fetcher(_Session(), max_depth=1, max_bytes=1, record_viewer=True,
                      time_zone="America/Los_Angeles").viewer()
    assert zoned["time_zone"] == "America/Los_Angeles"
    assert "someone" not in json.dumps(v) and "Some One" not in json.dumps(v)


Tests = pytest.cases(globals())
