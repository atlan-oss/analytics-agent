"""A relationship naming a LOGICAL table whose physical object has a different leaf still
lands on the unit's join graph."""
from __future__ import annotations

import plain_pytest as pytest

from metrics_agent.stages.a2_question_units import _resolve_edges

FACT = "sales_db.mart.daily_order_summary_vw"
DIM = "sales_db.mart.calendar_vw"
REL = {"from_table": "FACT_ORDERS", "from_column": "ORDER_DATE",
       "to_table": "DIM_DATE", "to_column": "Date", "is_active": True}


def test_logical_names_resolve_through_the_model_map():
    l2p = {"fact_orders": FACT, "dim_date": DIM}
    [edge] = _resolve_edges([REL], [FACT, DIM], l2p)
    assert (edge["from_table"], edge["to_table"]) == (FACT, DIM)


def test_without_the_map_a_different_leaf_resolves_nothing():
    assert _resolve_edges([REL], [FACT, DIM]) == []


def test_a_mapped_table_the_unit_does_not_read_is_not_claimed():
    l2p = {"fact_orders": FACT, "dim_date": DIM}
    [edge] = _resolve_edges([REL], [FACT], l2p)
    assert (edge["from_table"], edge["to_table"]) == (FACT, "DIM_DATE")


def test_matching_leaves_still_resolve_without_a_map():
    rel = dict(REL, from_table="daily_order_summary_vw", to_table="calendar_vw")
    [edge] = _resolve_edges([rel], [FACT, DIM])
    assert (edge["from_table"], edge["to_table"]) == (FACT, DIM)


def test_a_renamed_model_column_is_handed_on_by_its_warehouse_name():
    from metrics_agent.stages.a2_question_units import _to_source_columns
    source_of = {DIM: {"cal-month": "cal_month_key"}}
    assert _to_source_columns(["Cal-Month", "store_code"], [FACT, DIM], source_of) == [
        "cal_month_key", "store_code"]


def test_an_ambiguous_rename_keeps_the_model_name():
    from metrics_agent.stages.a2_question_units import _to_source_columns
    source_of = {FACT: {"period": "fiscal_period"}, DIM: {"period": "calendar_period"}}
    assert _to_source_columns(["Period"], [FACT, DIM], source_of) == ["Period"]


def test_a_native_query_unit_takes_its_own_querys_rename():
    """Two logical tables read one physical table through different native queries, and
    their renames disagree. The unit's own query decides, never the shared physical name:
    keyed by it, one table's map overwrote the other and `Unique Users` became a column that
    exists only inside the other query, refusing 2 of 53 statements on a live model."""
    from metrics_agent.stages.a2_question_units import _unit_source_columns
    native = {"logical": "account_intelligence", "sql": "SELECT ...",
              "columns": {"Unique Users": "total_unique_users", "Account": "account_name"}}
    shared = {"ai.cx.account_data": {"unique users": "unique_users", "account": "account_name"}}
    got = _unit_source_columns(["Unique Users", "Account", "Period"], native,
                               ["ai.cx.account_data"], shared)
    assert got == ["total_unique_users", "account_name", "Period"]


def test_a_unit_without_a_native_query_keeps_the_warehouse_rename():
    from metrics_agent.stages.a2_question_units import _unit_source_columns
    shared = {"retail.fct": {"cal-month": "CAL_MONTH_KEY"}}
    assert _unit_source_columns(["Cal-Month"], None, ["retail.fct"], shared) == ["CAL_MONTH_KEY"]


Tests = pytest.cases(globals())
