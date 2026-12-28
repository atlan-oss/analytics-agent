"""A DAX measure that reads a column of ANOTHER warehouse table is never bound to the
statement's own alias. Bound, `DIVIDE(SUM(A[amt]), SUM(B[amt]))` compiled to a sum divided by
itself: valid SQL that always answers 1. A measure that reads only another table is a statement
over that table; one that mixes two tables in one expression is refused by name."""
from __future__ import annotations

import plain_pytest as pytest


from engine_steps import READER_DATA
from metrics_agent import sockets
from metrics_agent.plugs.readers import bicompile as B
from metrics_agent.lib import rules as R

ORDERS, PROMO = "shop.mart.daily_order_summary_vw", "shop.mart.daily_promo_purchase_vw"
COLS = {ORDERS: {"total_sales_amount", "total_order_count"},
        PROMO: {"total_sales_amount", "total_order_count"}}
TABLE_OF = {"fact_orders": ORDERS, "fact_promo_purchase": PROMO}


@pytest.fixture(scope="module")
def rules():
    return R.load(READER_DATA / "bi_compiler_rules.yml")


def _m(name, formula):
    return {"name": name, "formula": formula, "formula_language": "dax"}


def _unit(*measures, source=PROMO):
    return {"unit_id": "u", "warehouse_tables": [source], "group_by": [], "measures": list(measures),
            "filters": [], "top_n": None, "join_graph": []}


SHARE = _m("Promo Share of Sales",
           "DIVIDE(SUM(FACT_PROMO_PURCHASE[TOTAL_SALES_AMOUNT]), SUM(FACT_ORDERS[TOTAL_SALES_AMOUNT]))")


def test_a_ratio_across_two_tables_is_refused(rules):
    r = B.compile_unit(_unit(SHARE), rules, "snowflake", columns=COLS, table_of=TABLE_OF)
    assert r.coverage == sockets.REFUSED
    assert ORDERS in r.reason and "one aggregate per table" in r.reason


def test_without_the_map_behaviour_is_unchanged(rules):
    r = B.compile_unit(_unit(SHARE), rules, "snowflake", columns=COLS)
    assert r.sql and "NULLIF" in r.sql


def test_a_measure_of_another_table_is_a_statement_of_its_own(rules):
    """Each measure reads its own table: two statements, one row each on a card, side by side
    (the tables filter nothing of each other)."""
    own = _m("Promo Sales", "SUM(FACT_PROMO_PURCHASE[TOTAL_SALES_AMOUNT])")
    other = _m("All Orders", "SUM(FACT_ORDERS[TOTAL_ORDER_COUNT])")
    r = B.compile_unit(_unit(own, other), rules, "snowflake", columns=COLS, table_of=TABLE_OF)
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert f"FROM   {PROMO} t" in r.sql and f"FROM   {ORDERS} t" in r.sql
    assert "CROSS JOIN" in r.sql and "engine.statements_per_relationship" in r.rules_used


def test_a_reference_through_another_measure_reads_its_table(rules):
    base = "sum(FACT_ORDERS[TOTAL_SALES_AMOUNT])"
    wrapper = _m("Wrapped", "[Order Sales] + 0")
    r = B.compile_unit(_unit(wrapper), rules, "snowflake", columns=COLS, table_of=TABLE_OF,
                       measures={"order sales": base, "wrapped": "[Order Sales] + 0"})
    assert r.coverage == sockets.TRANSLATED and f"FROM   {ORDERS} t" in r.sql


def test_a_calculate_filter_on_another_table_is_refused(rules):
    m = _m("Filtered", 'CALCULATE(SUM(FACT_PROMO_PURCHASE[TOTAL_ORDER_COUNT]), '
                       'FACT_ORDERS[TOTAL_ORDER_COUNT] = 1)')
    r = B.compile_unit(_unit(m), rules, "snowflake", columns=COLS, table_of=TABLE_OF)
    assert r.coverage == sockets.REFUSED and ORDERS in r.reason


def test_the_statements_own_table_compiles(rules):
    r = B.compile_unit(_unit(_m("Order Sales", "SUM(FACT_ORDERS[TOTAL_SALES_AMOUNT])"),
                             source=ORDERS), rules, "snowflake", columns=COLS, table_of=TABLE_OF)
    assert r.coverage == sockets.TRANSLATED and "SUM(t.TOTAL_SALES_AMOUNT)" in r.sql


Tests = pytest.cases(globals())
