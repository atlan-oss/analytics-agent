"""A TMDL column's `formatString` / `displayFolder` land where the contract has a home for
them — found on the first real extract, which the synthetic fixture never exercised."""
from __future__ import annotations

import plain_pytest as pytest

import pathlib


from metrics_agent.lib import artifacts  # noqa: E402
from metrics_agent.plugs.readers import powerbi  # noqa: E402

TMDL = """model Model
\tculture: en-US

table FCT_ORDERS
\tlineageTag: 11111111-1111-1111-1111-111111111111

\tcolumn order_amount
\t\tdataType: double
\t\tformatString: \\$#,0.00
\t\tdisplayFolder: Amounts
\t\tlineageTag: 22222222-2222-2222-2222-222222222222
\t\tsummarizeBy: sum
\t\tsourceColumn: ORDER_AMOUNT

\tmeasure 'Total Orders' = SUM(FCT_ORDERS[order_amount])
\t\tformatString: #,0
\t\tdisplayFolder: KPIs
\t\tlineageTag: 33333333-3333-3333-3333-333333333333

\tpartition FCT_ORDERS = m
\t\tmode: import
\t\tsource =
\t\t\t\tlet
\t\t\t\t    Source = Snowflake.Databases("acct.snowflakecomputing.com","WH"),
\t\t\t\t    DB = Source{[Name="SALES",Kind="Database"]}[Data],
\t\t\t\t    SCH = DB{[Name="MARTS",Kind="Schema"]}[Data],
\t\t\t\t    TBL = SCH{[Name="FCT_ORDERS",Kind="Table"]}[Data]
\t\t\t\tin
\t\t\t\t    TBL
"""


def _model(tmp_path: pathlib.Path) -> pathlib.Path:
    root = tmp_path / "model"
    (root / "definition").mkdir(parents=True)
    (root / "definition" / "model.tmdl").write_text(TMDL, encoding="utf-8")
    return root


def test_a_columns_format_string_is_its_default_format_and_the_artifact_validates(tmp_path):
    facts = powerbi.parse(_model(tmp_path))
    table = next(t for t in facts["tables"] if t["name"].lower().endswith("fct_orders"))
    col = next(c for c in table["columns"] if c["name"] == "order_amount")
    assert col["default_format"] == "\\$#,0.00"
    assert "format_string" not in col
    # A column's display folder has its own home now (`folder`, step 31), the measure's key.
    assert col["folder"] == "Amounts"
    measure = next(m for m in facts["measures"] if m["name"] == "Total Orders")
    assert measure["format_string"] == "#,0"
    assert measure["folder"] == "KPIs"
    # the contract is the point: this is what a1 refused on the first real extract. a1 pops
    # the parser's side channel before it validates, so the test does too.
    facts.pop("_unresolved_published")
    artifacts.validate(facts, "bi_facts.schema.json", what="bi_facts")


CALC = TMDL.replace(
    "\tmeasure 'Total Orders'",
    "\tcolumn Margin = FCT_ORDERS[order_amount] * 0.1\n"
    "\t\tdataType: decimal\n"
    "\t\tformatString: 0.0%\n\n"
    "\tcolumn 'Net Margin' =\n"
    "\t\t\tVAR a = FCT_ORDERS[order_amount]\n"
    "\t\t\tRETURN a * 0.2\n"
    "\t\tdataType: decimal\n\n"
    "\tmeasure 'Total Orders'")


def test_a_calculated_column_is_its_own_column_and_never_rewrites_the_one_above(tmp_path):
    root = tmp_path / "model"
    (root / "definition").mkdir(parents=True)
    (root / "definition" / "model.tmdl").write_text(CALC, encoding="utf-8")
    facts = powerbi.parse(root)
    table = next(t for t in facts["tables"] if t["name"].lower().endswith("fct_orders"))
    cols = {c["name"]: c for c in table["columns"]}
    # The real column above keeps its own type and format.
    assert cols["order_amount"]["data_type"] == "double"
    assert cols["order_amount"]["default_format"] == "\\$#,0.00"
    assert not cols["order_amount"]["is_calculated"]
    margin = cols["Margin"]
    assert margin["is_calculated"] and margin["formula_language"] == "dax"
    assert margin["formula"] == "FCT_ORDERS[order_amount] * 0.1"
    assert margin["data_type"] == "decimal" and margin["default_format"] == "0.0%"
    net = cols["Net Margin"]
    assert net["is_calculated"] and "RETURN a * 0.2" in net["formula"]
    assert net["data_type"] == "decimal"
    facts.pop("_unresolved_published")
    artifacts.validate(facts, "bi_facts.schema.json", what="bi_facts")


Tests = pytest.cases(globals())
