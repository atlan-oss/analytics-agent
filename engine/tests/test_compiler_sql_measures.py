"""A3 places a `formula_language: sql` measure; it never translates one.

The measure is already SQL. The compiler binds each table qualifier (a ROLE of the model) to a
statement alias and joins every other role along declared relationships that never fan out, on
every key column. These are the properties a declared model relies on, on synthetic units.
"""
from __future__ import annotations

import plain_pytest as pytest


from engine_steps import READER_DATA  # noqa: F401

from metrics_agent import sockets
from metrics_agent.plugs.readers import bicompile as B  # noqa: E402
from metrics_agent.lib import declared as D  # noqa: E402
from metrics_agent.lib import rules as R  # noqa: E402

LOGICAL = {"orders": "RETAIL.SALES.FCT_ORDERS", "customer": "RETAIL.SALES.DIM_CUSTOMER"}
EDGE = {"from_table": "RETAIL.SALES.FCT_ORDERS", "from_column": "CUSTOMER_ID",
        "to_table": "RETAIL.SALES.DIM_CUSTOMER", "to_column": "CUSTOMER_ID",
        "cardinality": "M:1", "kind": "relationship"}


@pytest.fixture(scope="module")
def rules():
    return R.load(READER_DATA / "bi_compiler_rules.yml")


def _unit(formula: str, graph=(EDGE,), home="orders") -> dict:
    return {"unit_id": "u", "warehouse_tables": ["RETAIL.SALES.FCT_ORDERS"], "group_by": [],
            "filters": [], "top_n": None, "join_graph": list(graph),
            "measures": [{"name": "m", "aggregation": None, "formula_language": "sql",
                          "home_table": home, "formula": formula}]}


def test_a_sql_measure_is_placed_not_translated(rules):
    res = B.compile_unit(_unit("SUM(CASE WHEN customer.IS_ACTIVE THEN orders.AMOUNT END)"),
                         rules, "snowflake", logical=LOGICAL)
    assert res.coverage == sockets.TRANSLATED and res.rules_used == []
    assert res.sql == (
        "SELECT SUM(CASE WHEN j1.IS_ACTIVE THEN t.AMOUNT END) AS m\n"
        "FROM   RETAIL.SALES.FCT_ORDERS t\n"
        "LEFT JOIN RETAIL.SALES.DIM_CUSTOMER j1 ON j1.CUSTOMER_ID = t.CUSTOMER_ID")


def test_a_literal_that_looks_like_a_qualifier_is_left_alone(rules):
    res = B.compile_unit(_unit("COUNT(CASE WHEN orders.NOTE = 'customer.x' THEN 1 END)"),
                         rules, "snowflake", logical=LOGICAL)
    assert "t.NOTE = 'customer.x'" in res.sql and "JOIN" not in res.sql


def test_a_formula_table_with_no_relationship_refuses_by_name(rules):
    res = B.compile_unit(_unit("SUM(CASE WHEN customer.IS_ACTIVE THEN orders.AMOUNT END)",
                               graph=()), rules, "snowflake", logical=LOGICAL)
    assert not res.sql and "customer" in res.reason
    assert "no declared many-to-one or one-to-one path" in res.reason


def test_a_qualifier_that_is_not_a_model_table_refuses(rules):
    res = B.compile_unit(_unit("SUM(stray.AMOUNT)"), rules, "snowflake", logical=LOGICAL)
    assert not res.sql and "stray" in res.reason


def test_without_the_logical_map_a_qualified_sql_measure_refuses(rules):
    res = B.compile_unit(_unit("SUM(orders.AMOUNT)"), rules, "snowflake")
    assert not res.sql and "logical tables were not supplied" in res.reason


def test_a_table_in_two_roles_is_two_joins_never_one(rules):
    """Bug 1. The old planner bound both roles to the first join on the shared table, so
    `dep.X <> arr.X` compiled to `j1.X <> j1.X`, which is never true, and was marked
    translated."""
    logical = {"leg": "TRAVEL.OPS.FCT_LEG", "dep": "TRAVEL.OPS.DIM_PORT",
               "arr": "TRAVEL.OPS.DIM_PORT"}
    graph = [{"from_table": "TRAVEL.OPS.FCT_LEG", "from_column": c,
              "to_table": "TRAVEL.OPS.DIM_PORT", "to_column": "CODE", "cardinality": "M:1",
              "from_role": "leg", "to_role": role, "name": f"leg_{role}"}
             for role, c in (("dep", "DEP_CODE"), ("arr", "ARR_CODE"))]
    unit = {**_unit("COUNT_IF(dep.COUNTRY <> arr.COUNTRY)", graph=graph, home="leg"),
            "warehouse_tables": ["TRAVEL.OPS.FCT_LEG"]}
    res = B.compile_unit(unit, rules, "snowflake", logical=logical)
    assert res.sql.splitlines()[0] == "SELECT COUNT_IF(j1.COUNTRY <> j2.COUNTRY) AS m"
    assert res.sql.count("LEFT JOIN TRAVEL.OPS.DIM_PORT") == 2


def test_a_composite_key_joins_on_every_column(rules):
    """Bug 2. A composite key joined on its first column only fans out and inflates SUM."""
    edge = {**EDGE, "columns": [{"from_column": "CUSTOMER_ID", "to_column": "CUSTOMER_ID"},
                                {"from_column": "REGION_ID", "to_column": "REGION_ID"}]}
    res = B.compile_unit(_unit("SUM(CASE WHEN customer.IS_ACTIVE THEN orders.AMOUNT END)",
                               graph=(edge,)), rules, "snowflake", logical=LOGICAL)
    assert res.sql.endswith("ON j1.CUSTOMER_ID = t.CUSTOMER_ID AND j1.REGION_ID = t.REGION_ID")


def test_a_fact_the_formula_names_is_expanded_before_it_is_placed(rules):
    """Bug 4. `SUM(orders.fare)` with the fact `orders.fare AS orders.FARE_USD` reads
    FARE_USD; the old compile emitted `SUM(t.fare)`, a column that does not exist."""
    facts = {"tables": [{"name": "RETAIL.SALES.FCT_ORDERS", "logical_name": "orders",
                         "columns": [{"name": "fare", "source_column": "FARE_USD",
                                      "role": "measure"}]}],
             "measures": [{"name": "m", "home_table": "orders", "formula_language": "sql",
                           "formula": "SUM(orders.fare)"}],
             "relationships": []}
    res = B.compile_unit(_unit("SUM(orders.fare)", graph=()), rules, "snowflake",
                         model=D.Model.of(facts))
    assert res.sql.splitlines()[0] == "SELECT SUM(t.FARE_USD) AS m"


def test_a_range_relationship_is_refused_by_name_never_read_as_columns(rules):
    """Bug 5."""
    edge = {**EDGE, "kind": "range", "name": "orders_fx",
            "condition": "BETWEEN VALID_FROM AND VALID_TO EXCLUSIVE"}
    res = B.compile_unit(_unit("SUM(orders.AMOUNT * customer.RATE)", graph=(edge,)),
                         rules, "snowflake", logical=LOGICAL)
    assert not res.sql and "range relationship 'orders_fx'" in res.reason
    # ...and a grouping column is never reached through one either.
    unit = {**_unit("SUM(orders.AMOUNT)", graph=(edge,)), "group_by": ["REGION"],
            "warehouse_tables": ["RETAIL.SALES.FCT_ORDERS", "RETAIL.SALES.DIM_CUSTOMER"]}
    res = B.compile_unit(unit, rules, "snowflake", logical=LOGICAL,
                         columns={"RETAIL.SALES.DIM_CUSTOMER": {"region"},
                                  "RETAIL.SALES.FCT_ORDERS": {"amount"}})
    assert not res.sql and "no declared relationship reaches them" in res.reason


def test_the_corpus_still_compiles_byte_identically(rules):
    assert R.run_corpus(R.load_corpus(READER_DATA / "compiler_corpus"), rules, B.compile_unit) == []


Tests = pytest.cases(globals())
