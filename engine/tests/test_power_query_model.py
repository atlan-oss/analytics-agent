"""A model whose Power Query changes its tables, from the files to the number.

A synthetic TMDL model and PBIR report are written at test time and run through A1, A2 and A3
as an operator runs them; each statement is run on DuckDB. The fact's M keeps the rows whose
channel is not PARTNER (a NULL channel included: M's `<>` is never null), adds a size band,
renames AMOUNT to `Order Amount` and rounds it to a whole number (half away from zero); the customer
dimension reads its warehouse table through a staging query; a targets table reads an Excel
workbook. Before, every step was ignored: the fact compiled as its bare warehouse table, the
renamed column as a column the warehouse lacks, and the workbook as a warehouse table.

The same model as a `.bim` reads to the same statements (one model, any container).
"""
from __future__ import annotations

import plain_pytest as pytest

import json
import pathlib

import duckdb

from metrics_agent.plugs.readers import powerbi as P
from metrics_agent.plugs.readers import tabular as TB

DB = "syn_pq"
FACT_ROWS = [
    # ORDER_ID, CUSTOMER_KEY, CHANNEL, AMOUNT
    (1, 1, "ONLINE", 100.5),      # rounds to 101 (half away from zero)
    (2, 2, "ONLINE", 2.5),        # rounds to 3
    (3, 3, None, 1500.0),         # a NULL channel is kept by `<> "PARTNER"`
    (4, 1, "PARTNER", 999.0),     # filtered out
    (5, None, "STORE", 3.5),      # rounds to 4
    (6, 2, "STORE", None),
]
CUST_ROWS = [(1, "North"), (2, "South"), (3, "North")]


def _nav(table: str) -> str:
    return ('Source = Snowflake.Databases("acct.snowflakecomputing.com", "WH", '
            '[Role="R", Implementation="2.0"]),\n'
            f'\t\t\t\tDb = Source{{[Name="{DB.upper()}",Kind="Database"]}}[Data],\n'
            '\t\t\t\tSch = Db{[Name="SALES",Kind="Schema"]}[Data],\n'
            f'\t\t\t\tT = Sch{{[Name="{table}",Kind="Table"]}}[Data]')


FACT_M = ("let\n\t\t\t\t" + _nav("ORDERS") + ",\n"
          '\t\t\t\tF = Table.SelectRows(T, each [CHANNEL] <> "PARTNER"),\n'
          '\t\t\t\tA = Table.AddColumn(F, "Size", each if [AMOUNT] >= 1000 then "Large" '
          'else "Small", type text),\n'
          '\t\t\t\tR = Table.RenameColumns(A, {{"AMOUNT", "Order Amount"}}),\n'
          '\t\t\t\tC = Table.TransformColumnTypes(R, {{"Order Amount", Int64.Type}})\n'
          "\t\t\tin\n\t\t\t\tC")
CUST_M = 'let\n\t\t\t\tSource = #"Customer Staging"\n\t\t\tin\n\t\t\t\tSource'
# A shared expression's M sits two levels in (one level is its own properties).
STAGING_M = ("let\n\t\t\t" + _nav("CUSTOMERS").replace("\t\t\t\t", "\t\t\t")
             + "\n\t\tin\n\t\t\tT")
TARGET_M = ('let\n\t\t\t\tS = Excel.Workbook(File.Contents("C:\\\\data\\\\targets.xlsx"), '
            'null, true),\n\t\t\t\tT = S{[Item="Targets",Kind="Table"]}[Data]\n'
            "\t\t\tin\n\t\t\t\tT")

FACT_COLS = [("ORDER_ID", "int64"), ("CUSTOMER_KEY", "int64"), ("CHANNEL", "string"),
             ("Order Amount", "int64"), ("Size", "string")]
CUST_COLS = [("CUSTOMER_KEY", "int64"), ("REGION", "string")]
TARGET_COLS = [("CHANNEL", "string"), ("TARGET", "double")]


def _table_tmdl(name, cols, measures, m):
    out = [f"table {name}", ""]
    for mname, expr in measures:
        out.append(f"\tmeasure '{mname}' = {expr}")
    for c, t in cols:
        q = f"'{c}'" if " " in c else c
        out += [f"\tcolumn {q}", f"\t\tdataType: {t}", f"\t\tsourceColumn: {c}", ""]
    out += [f"\tpartition {name} = m", "\t\tmode: import", "\t\tsource =", "\t\t\t" + m, ""]
    return "\n".join(out)


MEASURES = {"FACT": [("Sales", "SUM(FACT[Order Amount])"), ("Orders", "COUNTROWS(FACT)")],
            "TARGETS": [("Target", "SUM(TARGETS[TARGET])")]}


def _col(table, prop):
    return {"Column": {"Expression": {"SourceRef": {"Entity": table}}, "Property": prop}}


def _meas(table, prop):
    return {"field": {"Measure": {"Expression": {"SourceRef": {"Entity": table}},
                                  "Property": prop}}}


def _in(table, prop, values):
    return {"name": "f", "field": _col(table, prop), "type": "Categorical",
            "filter": {"Version": 2, "From": [{"Name": "x", "Entity": table, "Type": 0}],
                       "Where": [{"Condition": {"In": {
                           "Expressions": [{"Column": {"Expression": {
                               "SourceRef": {"Source": "x"}}, "Property": prop}}],
                           "Values": [[{"Literal": {"Value": f"'{v}'"}}] for v in values]}}}]}}


VISUALS = {
    "card_sales": ("card", {"Values": [_meas("FACT", "Sales"), _meas("FACT", "Orders")]}, []),
    "bar_size": ("clusteredBarChart", {"Category": [{"field": _col("FACT", "Size")}],
                                       "Y": [_meas("FACT", "Sales")]}, []),
    "bar_channel": ("clusteredBarChart", {"Category": [{"field": _col("FACT", "CHANNEL")}],
                                          "Y": [_meas("FACT", "Sales")]}, []),
    "bar_region": ("clusteredBarChart", {"Category": [{"field": _col("CUSTOMERS", "REGION")}],
                                         "Y": [_meas("FACT", "Orders")]}, []),
    "card_small": ("card", {"Values": [_meas("FACT", "Sales")]},
                   [_in("FACT", "Size", ["Small"])]),
    "card_target": ("card", {"Values": [_meas("TARGETS", "Target")]}, []),
}


def write_model(root: pathlib.Path) -> pathlib.Path:
    d = root / "Synthetic PQ.SemanticModel"
    (d / "definition" / "tables").mkdir(parents=True)
    (d / "definition" / "model.tmdl").write_text("model Model\n\tculture: en-US\n", encoding="utf-8")
    (d / "definition" / "expressions.tmdl").write_text(
        "expression 'Customer Staging' =\n\t\t" + STAGING_M + "\n\tlineageTag: x1\n", encoding="utf-8")
    (d / "definition" / "tables" / "FACT.tmdl").write_text(
        _table_tmdl("FACT", FACT_COLS, MEASURES["FACT"], FACT_M), encoding="utf-8")
    (d / "definition" / "tables" / "CUSTOMERS.tmdl").write_text(
        _table_tmdl("CUSTOMERS", CUST_COLS, [], CUST_M), encoding="utf-8")
    (d / "definition" / "tables" / "TARGETS.tmdl").write_text(
        _table_tmdl("TARGETS", TARGET_COLS, MEASURES["TARGETS"], TARGET_M), encoding="utf-8")
    (d / "definition" / "relationships.tmdl").write_text(
        "relationship fact_customer\n\tfromColumn: FACT.CUSTOMER_KEY\n"
        "\ttoColumn: CUSTOMERS.CUSTOMER_KEY\n", encoding="utf-8")
    page = d / "definition" / "pages" / "p1"
    (page / "visuals").mkdir(parents=True)
    (d / "definition" / "pages" / "pages.json").write_text(json.dumps({"pageOrder": ["p1"]}), encoding="utf-8")
    (page / "page.json").write_text(json.dumps({"name": "p1", "displayName": "Overview"}), encoding="utf-8")
    for vid, (vtype, roles, filters) in VISUALS.items():
        doc = {"name": vid, "visual": {"visualType": vtype, "query": {"queryState": {
            role: {"projections": projs} for role, projs in roles.items()}}}}
        if filters:
            doc["filterConfig"] = {"filters": filters}
        (page / "visuals" / vid).mkdir()
        (page / "visuals" / vid / "visual.json").write_text(json.dumps(doc), encoding="utf-8")
    return d


def write_bim(root: pathlib.Path) -> pathlib.Path:
    """The same model as TMSL."""
    def table(name, cols, measures, m):
        return {"name": name,
                "columns": [{"name": c, "dataType": t, "sourceColumn": c} for c, t in cols],
                "measures": [{"name": n, "expression": e} for n, e in measures],
                "partitions": [{"name": name, "mode": "import",
                                "source": {"type": "m", "expression": m.replace("\t", "")}}]}
    doc = {"name": "Synthetic PQ", "model": {
        "tables": [table("FACT", FACT_COLS, MEASURES["FACT"], FACT_M),
                   table("CUSTOMERS", CUST_COLS, [], CUST_M),
                   table("TARGETS", TARGET_COLS, MEASURES["TARGETS"], TARGET_M)],
        "relationships": [{"name": "fact_customer", "fromTable": "FACT",
                           "fromColumn": "CUSTOMER_KEY", "toTable": "CUSTOMERS",
                           "toColumn": "CUSTOMER_KEY"}],
        "expressions": [{"name": "Customer Staging", "kind": "m",
                         "expression": STAGING_M.replace("\t", "")}]}}
    p = root / "synthetic_pq.bim"
    p.write_text(json.dumps(doc), encoding="utf-8")
    return p


@pytest.fixture(scope="module")
def db():
    con = duckdb.connect()
    con.execute(f"ATTACH ':memory:' AS {DB}")
    con.execute(f"CREATE SCHEMA {DB}.sales")
    con.execute(f"CREATE TABLE {DB}.sales.orders (ORDER_ID INT, CUSTOMER_KEY INT, "
                "CHANNEL VARCHAR, AMOUNT DECIMAL(12,2))")
    con.executemany(f"INSERT INTO {DB}.sales.orders VALUES (?, ?, ?, ?)", FACT_ROWS)
    con.execute(f"CREATE TABLE {DB}.sales.customers (CUSTOMER_KEY INT, REGION VARCHAR)")
    con.executemany(f"INSERT INTO {DB}.sales.customers VALUES (?, ?)", CUST_ROWS)
    yield con
    con.close()


@pytest.fixture(scope="module")
def compiled(tmp_path_factory):
    from engine_steps import Runner  # noqa: PLC0415
    tmp = tmp_path_factory.mktemp("pq_model")
    model = write_model(tmp)
    tables = tmp / "tables.txt"
    tables.write_text(f"{DB}.sales.orders\n{DB}.sales.customers\n", encoding="utf-8")
    r = Runner(tmp / "run", {"METRICS_AGENT_WAREHOUSE_KIND": "duckdb",
                             "METRICS_AGENT_WAREHOUSE_DSN": str(tmp / "none.duckdb")})
    r.stage("s0_inputs.py", "--scope", "s", "--dialect", "duckdb", "--bi", str(model),
            "--bi-vendor", "powerbi", "--tables-file", str(tables), "--witness-mode", "parse")
    for s in ("a1_parse_bi.py", "a2_question_units.py", "a3_translate.py"):
        r.stage(s)
    units = {u["unit_id"].split("::")[-1]: u for u in r.read("question_units.json")["units"]}
    cands = {c["provenance"]["bi"]["visual"]: c
             for c in r.read("bi_candidates.json")["candidates"] if c.get("sql")}
    return {"units": units, "cands": cands, "facts": r.read("bi_facts.json"),
            "report": r.read("a3_compile_report.json"), "model": model, "tmp": tmp}


def _rows(db, sql):
    return sorted(db.execute(sql).fetchall(), key=lambda r: tuple((x is None, str(x)) for x in r))


def _sql(compiled, vid):
    c = compiled["cands"].get(vid)
    assert c is not None, (vid, json.dumps(compiled["report"], default=str)[:1500])
    return c["sql"]


def test_the_fact_is_a_statement_and_its_columns_are_named_by_it(compiled):
    fact = next(t for t in compiled["facts"]["tables"] if t.get("logical_name") == "FACT")
    lin = fact["source_lineage"]
    assert lin["object_kind"] == "statement" and lin["object"] is None
    assert lin["reads"] == [f"{DB}.sales.orders"]
    assert fact["name"] == f"{DB}.sales.fact__power_query"
    assert {c["name"]: c["source_column"] for c in fact["columns"]}["Order Amount"] == \
        "order_amount"


def test_a_card_reads_the_rows_the_power_query_keeps(compiled, db):
    # Kept: 1, 2, 3, 5, 6. Whole numbers half away from zero: 101 + 3 + 1500 + 4.
    cur = db.execute(_sql(compiled, "card_sales"))
    got = dict(zip([d[0] for d in cur.description], cur.fetchone()))
    assert got == {"sales": 1608, "orders": 5}


def test_an_added_column_groups_and_filters(compiled, db):
    # The NULL amount takes the else branch (seen live).
    assert _rows(db, _sql(compiled, "bar_size")) == [("Large", 1500), ("Small", 108)]
    assert _rows(db, _sql(compiled, "card_small")) == [(108,)]


def test_the_null_channel_is_kept(compiled, db):
    assert _rows(db, _sql(compiled, "bar_channel")) == [("ONLINE", 104), ("STORE", 4),
                                                        (None, 1500)]


def test_a_dimension_read_through_a_staging_query_joins_the_statement(compiled, db):
    sql = _sql(compiled, "bar_region")
    assert f"{DB}.sales.customers" in sql and "__power_query" not in sql
    # Kept rows: customers 1, 2, 3, NULL, 2 -> North 2 (1, 3), South 2, blank 1.
    assert _rows(db, sql) == [("North", 2), ("South", 2), (None, 1)]


def test_a_workbook_table_is_refused_by_name(compiled):
    u = compiled["units"]["card_target"]
    assert u["status"] == "unresolved"
    assert "an Excel workbook (Excel.Workbook)" in u["unresolved_reason"]
    assert "card_target" not in compiled["cands"]


def test_the_same_model_as_a_bim_reads_the_same(compiled, tmp_path):
    with P._mquery.run_dialect("duckdb"):
        bim = TB.parse(write_bim(tmp_path))
    def key(facts):
        return sorted((t.get("logical_name") or t["name"], t["name"],
                       (t.get("source_lineage") or {}).get("statement"),
                       (t.get("source_lineage") or {}).get("refusal"),
                       tuple(sorted((c["name"], c["source_column"]) for c in t["columns"])))
                      for t in facts["tables"])
    assert key(bim) == key(compiled["facts"])


def test_the_warehouse_tables_of_a_statement_table_are_the_tables_it_reads():
    """A table the reader made a statement of carries the reader's own name, which no
    warehouse table has: the run scopes the warehouse to what the statement reads, never to
    that name."""
    from metrics_agent.lib import bi_scope  # noqa: PLC0415

    facts = {"tables": [
        {"name": "syn.sales.fct_orders__power_query", "logical_name": "ORDERS",
         "source_lineage": {"object_kind": "statement", "object": "",
                            "statement": "SELECT q1.*\nFROM   syn.sales.fct_orders q1",
                            "reads": ["syn.sales.fct_orders"]}},
        {"name": "syn.sales.dim_customer", "logical_name": "CUSTOMER",
         "source_lineage": {"object_kind": "table", "object": "DIM_CUSTOMER"}}]}
    assert bi_scope.warehouse_tables(facts) == ["SYN.SALES.DIM_CUSTOMER",
                                                "SYN.SALES.FCT_ORDERS"]


Tests = pytest.cases(globals())
