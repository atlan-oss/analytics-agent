"""Native-query tables, CALCULATE, measure inlining — the compiler gap a live model exposed.

On the MCP Adoption model the compiler built SQL against the physical table in each native
query's FROM. Those tables do not have the query's derived columns, so 8 of 9 witnessed
statements failed with `invalid identifier` and most of the rest were refused as "not on" the
table. These tests pin the construction that fixed it, plus the multi-line
measure bodies the TMDL reader was dropping.
"""
from __future__ import annotations

import plain_pytest as pytest

import pathlib

import sqlglot

from engine_steps import READER_DATA
from metrics_agent.plugs.readers import bicompile as B
from metrics_agent.lib import rules as R
from metrics_agent.plugs.readers import powerbi

NATIVE_SQL = ("SELECT account_id, request_period AS period, user_type, requests, "
              "\"Tool Type\"\nFROM ANALYTICS.CX.ACCOUNT_ACTIVITY")
NATIVE = {"logical": "customer_activity", "sql": NATIVE_SQL,
          "columns": {"Account ID": "account_id", "Period": "period",
                      "User Type": "user_type", "Requests": "requests",
                      "Tool Type": "Tool Type"}}
MEASURES = {"requests total": "SUM ( 'customer_activity'[Requests] )",
            "active accounts": "DISTINCTCOUNT ( 'customer_activity'[Account ID] )"}


@pytest.fixture(scope="module")
def rules():
    return R.load(READER_DATA / "bi_compiler_rules.yml")


def _unit(**kw):
    u = {"unit_id": "u", "warehouse_tables": ["analytics.cx.account_activity"],
         "group_by": [], "measures": [], "filters": [], "top_n": None, "join_graph": [],
         "native_source": NATIVE}
    u.update(kw)
    return u


def _m(name, formula):
    return {"name": name, "formula": formula, "formula_language": "dax"}


def test_a_native_query_table_is_read_as_a_derived_table(rules):
    r = B.compile_unit(_unit(group_by=["Period"],
                             measures=[_m("Requests Total", MEASURES["requests total"])]),
                       rules, "snowflake", measures=MEASURES)
    assert r.sql, r.reason
    assert "FROM   (\nSELECT account_id" in r.sql, "must read the query, not the physical table"
    assert "t.period" in r.sql and "SUM(t.requests)" in r.sql
    sqlglot.parse_one(r.sql, read="snowflake")


def test_a_column_that_is_not_a_plain_identifier_is_quoted(rules):
    r = B.compile_unit(_unit(group_by=["Tool Type"],
                             measures=[_m("Requests Total", MEASURES["requests total"])]),
                       rules, "snowflake", measures=MEASURES)
    assert 't."Tool Type"' in r.sql
    sqlglot.parse_one(r.sql, read="snowflake")


def test_a_grouping_column_outside_the_query_is_refused_by_name(rules):
    r = B.compile_unit(_unit(group_by=["Region"],
                             measures=[_m("Requests Total", MEASURES["requests total"])]),
                       rules, "snowflake", measures=MEASURES)
    assert not r.sql and "not columns of the native query" in r.reason


def test_calculate_with_a_column_filter_is_conditional_aggregation(rules):
    f = "CALCULATE ( [Requests Total], 'customer_activity'[User Type] = \"Human\" ) + 0"
    r = B.compile_unit(_unit(measures=[_m("Human Requests", f)]), rules, "snowflake",
                       measures=MEASURES)
    assert r.sql, r.reason
    # DAX compares text without case, and a column without its trailing spaces (seen live).
    assert "SUM(CASE WHEN UPPER(RTRIM(t.user_type)) = 'HUMAN' THEN t.requests END)" in r.sql
    sqlglot.parse_one(r.sql, read="snowflake")


def test_calculate_overrides_the_visuals_grouping_on_its_filter_column(rules):
    """DAX's CALCULATE REPLACES the visual's filter on that column, so every row of the visual
    shows the Human total: one value summed across the visual's rows, not a CASE that would
    intersect it with each row's own value."""
    f = "CALCULATE ( [Requests Total], 'customer_activity'[User Type] = \"Human\" )"
    r = B.compile_unit(_unit(group_by=["User Type"], measures=[_m("Human Requests", f)]),
                       rules, "snowflake", measures=MEASURES)
    assert r.sql, r.reason
    assert ("SUM(SUM(CASE WHEN UPPER(RTRIM(t.user_type)) = 'HUMAN' THEN t.requests END)) "
            "OVER ()") in r.sql


def test_calculate_all_over_the_table_on_a_card_is_the_whole_table(rules):
    """A card filters nothing, so ALL of the table is every row of it."""
    f = "CALCULATE ( [Requests Total], ALL ( 'customer_activity' ) )"
    r = B.compile_unit(_unit(measures=[_m("All Requests", f)]), rules, "snowflake",
                       measures=MEASURES)
    assert r.sql, r.reason
    assert "SUM(t.requests)" in r.sql


def test_a_measure_reference_is_inlined_and_a_cycle_is_refused(rules):
    f = "DIVIDE ( [Requests Total], [Active Accounts] )"
    r = B.compile_unit(_unit(measures=[_m("Requests per Account", f)]), rules, "snowflake",
                       measures=MEASURES)
    # DISTINCTCOUNT counts a blank as one value (seen live).
    assert ("(SUM(t.requests)) / NULLIF((NULLIF(COUNT(DISTINCT t.account_id) + MAX(CASE WHEN "
            "t.account_id IS NULL THEN 1") in r.sql
    loop = {"a": "[B] + 1", "b": "[A] + 1"}
    r = B.compile_unit(_unit(measures=[_m("A", loop["a"])]), rules, "snowflake", measures=loop)
    assert not r.sql and "refers to itself" in r.reason


def test_a_measure_with_no_formula_is_a_named_refusal_not_invalid_sql(rules):
    r = B.compile_unit(_unit(measures=[{"name": "New Accounts (Latest)", "formula": None,
                                        "formula_language": None}]), rules, "snowflake")
    assert not r.sql and "has no formula" in r.reason


def test_round_has_a_rule(rules):
    r = B.compile_unit(_unit(measures=[_m("Avg", "ROUND ( AVERAGE ( 'customer_activity'"
                                               "[Requests] ), 1 )")]), rules, "snowflake")
    assert "ROUND(AVG(t.requests), 1)" in r.sql


def test_a_physical_table_compiles_exactly_as_before(rules):
    r = B.compile_unit(_unit(native_source=None, warehouse_tables=["retail.fct_sales"],
                             measures=[_m("Units", "SUM ( 'fct'[units_sold] )")]),
                       rules, "snowflake")
    assert r.sql == "SELECT SUM(t.units_sold) AS units\nFROM   retail.fct_sales t"


def test_a_multi_line_measure_body_is_read(tmp_path: pathlib.Path):
    """13 of 53 measures on the MCP model came through with an empty formula."""
    model = tmp_path / "definition" / "tables"
    model.mkdir(parents=True)
    (tmp_path / "definition" / "model.tmdl").write_text("model Model\n", encoding="utf-8")
    (model / "t.tmdl").write_text(
        "table t\n"
        "\tmeasure 'Plain' = SUM ( t[x] )\n"
        "\t\tformatString: 0\n"
        "\tmeasure 'Latest' =\n"
        "\t\t\tVAR latest = MAX ( t[period] )\n"
        "\t\t\tRETURN CALCULATE ( [Plain], t[period] = latest )\n"
        "\t\tformatString: #,0\n"
        "\t\tlineageTag: abc\n"
        "\tmeasure 'Last' =\n"
        "\t\t\tSUM ( t[y] )\n", encoding="utf-8")
    facts = powerbi.parse(tmp_path)
    by = {m["name"]: m for m in facts["measures"]}
    assert by["Plain"]["formula"] == "SUM ( t[x] )"
    assert by["Latest"]["formula"].startswith("VAR latest = MAX ( t[period] )\nRETURN")
    assert by["Latest"]["format_string"] == "#,0", "the property after the body still lands"
    assert by["Last"]["formula"] == "SUM ( t[y] )", "a body at end of file is kept"


def test_a_quoted_mixed_case_alias_is_emitted_quoted(rules):
    """A query that aliases `AS "Pod"` has no column POD; a bare `Pod` folds to POD."""
    ns = {**NATIVE, "columns": {**NATIVE["columns"], "Pod": "Pod"}}
    r = B.compile_unit(_unit(native_source=ns, group_by=["Pod"],
                             measures=[_m("Requests Total", MEASURES["requests total"])]),
                       rules, "snowflake", measures=MEASURES)
    assert 't."Pod"' in r.sql and "t.Pod" not in r.sql.replace('t."Pod"', "")


def test_a_renamed_column_resolves_by_the_query_output_name(rules):
    """A2 reverses a Power Query rename, so a unit can name the query's own output column
    (`user_type`) rather than the model caption (`User Type`). Both resolve to the same column;
    refusing the output name dropped 22 of 53 statements on a live model."""
    by_caption = B.compile_unit(_unit(group_by=["User Type"],
                                      measures=[_m("Requests Total", MEASURES["requests total"])]),
                                rules, "snowflake", measures=MEASURES)
    by_output = B.compile_unit(_unit(group_by=["user_type"],
                                     measures=[_m("Requests Total", MEASURES["requests total"])]),
                               rules, "snowflake", measures=MEASURES)
    assert by_output.sql, by_output.reason
    assert by_output.sql == by_caption.sql
    sqlglot.parse_one(by_output.sql, read="snowflake")


def test_a_renamed_filter_column_resolves_by_the_query_output_name(rules):
    f = {"column": "user_type", "operator": "eq", "value": "Human"}
    r = B.compile_unit(_unit(group_by=["period"], filters=[f],
                             measures=[_m("Requests Total", MEASURES["requests total"])]),
                       rules, "snowflake", measures=MEASURES)
    assert r.sql, r.reason
    assert "t.user_type" in r.sql and "t.period" in r.sql


def test_a_caption_wins_when_it_collides_with_another_output_column(rules):
    """`Account` is the caption of `account_name`; an output column literally named `account`
    must not take the caption's place."""
    ns = {**NATIVE, "columns": {**NATIVE["columns"], "Account": "account_name",
                                "Account Code": "account"}}
    r = B.compile_unit(_unit(native_source=ns, group_by=["Account"],
                             measures=[_m("Requests Total", MEASURES["requests total"])]),
                       rules, "snowflake", measures=MEASURES)
    assert "t.account_name" in r.sql


def test_a_column_in_neither_spelling_is_still_refused(rules):
    r = B.compile_unit(_unit(group_by=["region_code"],
                             measures=[_m("Requests Total", MEASURES["requests total"])]),
                       rules, "snowflake", measures=MEASURES)
    assert not r.sql and "not columns of the native query" in r.reason


Tests = pytest.cases(globals())
