"""Power BI models whose tables have no Power Query of their own.

Two shapes, both `partition … = entity`:

* DIRECT LAKE. The partition names a lakehouse or warehouse table (`entityName`,
  `schemaName`) and a shared expression (`expressionSource`) says which one it is:
  `Sql.Database(<SQL endpoint>, <lakehouse or warehouse>)` or a OneLake path. Without reading
  it the table had no lineage at all, so nothing could bound it or name it physically.
* A COMPOSITE MODEL'S CHAIN. The shared expression is `AnalysisServices.Database(<workspace>,
  <model>)`: the table is ANOTHER semantic model's table, read by DirectQuery, and that model
  may be composite too. The table means what the model at the end of the chain says.

Every model here is synthetic and written at test time.
"""
from __future__ import annotations

import plain_pytest as pytest

import json
import pathlib


from metrics_agent import readers as _readers  # noqa: E402
from metrics_agent.plugs.readers import mquery, powerbi, tabular  # noqa: E402
from metrics_agent.plugs.readers import powerbi_layout as layout  # noqa: E402
from metrics_agent.sockets import ReaderRefused  # noqa: E402

WS_CORE = "aaaaaaaa-0000-4000-8000-000000000001"
WS_DEPT = "aaaaaaaa-0000-4000-8000-000000000002"
CORE = "bbbbbbbb-0000-4000-8000-000000000001"     # import model over the warehouse
MID = "bbbbbbbb-0000-4000-8000-000000000002"      # composite over CORE
TOP = "bbbbbbbb-0000-4000-8000-000000000003"      # composite over MID: a chain two deep
REPORT = "cccccccc-0000-4000-8000-000000000001"

CORE_TMDL = """\
table Orders

\tcolumn order_amount
\t\tdataType: double
\t\tsourceColumn: ORDER_AMOUNT

\tcolumn region_code
\t\tdataType: string
\t\tsourceColumn: REGION_CODE

\tmeasure 'Total Amount' = SUM(Orders[order_amount])
\t\tformatString: #,##0

\tpartition Orders = m
\t\tmode: import
\t\tsource =
\t\t\tlet
\t\t\t    Source = Snowflake.Databases("acct.example.com","WH"),
\t\t\t    DB = Source{[Name="SALESDB"]}[Data],
\t\t\t    SCH = DB{[Name="CORE"]}[Data],
\t\t\t    TBL = SCH{[Name="FCT_ORDERS"]}[Data]
\t\t\tin
\t\t\t    TBL

table Region

\tcolumn region_code
\t\tdataType: string
\t\tsourceColumn: REGION_CODE

\tpartition Region = m
\t\tmode: import
\t\tsource =
\t\t\tlet
\t\t\t    Source = Snowflake.Databases("acct.example.com","WH"),
\t\t\t    DB = Source{[Name="SALESDB"]}[Data],
\t\t\t    SCH = DB{[Name="CORE"]}[Data],
\t\t\t    TBL = SCH{[Name="DIM_REGION"]}[Data]
\t\t\tin
\t\t\t    TBL

relationship orders_region
\tfromColumn: Orders.region_code
\ttoColumn: Region.region_code
"""


def _composite_tmdl(over: str, workspace: str, tables: list[tuple[str, str]],
                    extra: str = "") -> str:
    """A composite model: each (local table, upstream table) read by DirectQuery from the
    semantic model `over` in `workspace`."""
    out = ""
    for local, remote in tables:
        local = f"'{local}'" if " " in local else local
        out += (f"table {local}\n\n"
                f"\tcolumn order_amount\n\t\tdataType: double\n\t\tsourceColumn: order_amount\n\n"
                f"\tcolumn region_code\n\t\tdataType: string\n\t\tsourceColumn: region_code\n\n"
                f"\tpartition {local} = entity\n"
                f"\t\tmode: directQuery\n"
                f"\t\tsource\n"
                f"\t\t\tentityName: {remote}\n"
                f"\t\t\texpressionSource: 'DirectQuery to AS - {over}'\n\n")
    return out + extra


def _expressions(over: str, workspace: str) -> str:
    return (f"expression 'DirectQuery to AS - {over}' =\n"
            f"\t\tlet\n"
            f"\t\t    Source = AnalysisServices.Database(\"powerbi://api.powerbi.com/v1.0/myorg/"
            f"{workspace.replace(' ', '%20')}\", \"{over}\"),\n"
            f"\t\t    Cubes = Table.Combine(Source[Data])\n"
            f"\t\tin\n"
            f"\t\t    Cubes\n"
            f"\tlineageTag: 0000-1111\n\n"
            f"\tannotation PBI_IncludeFutureArtifacts = False\n")


def _model(root: pathlib.Path, ws: str, guid: str, name: str, tmdl: str,
           expressions: str | None = None, ws_name: str | None = None) -> pathlib.Path:
    d = root / "semanticModels" / ws / guid
    (d / "definition").mkdir(parents=True)
    (d / "definition" / "model.tmdl").write_text(tmdl, encoding="utf-8")
    if expressions:
        (d / "definition" / "expressions.tmdl").write_text(expressions, encoding="utf-8")
    (d / ".platform").write_text(json.dumps({"metadata": {"type": "SemanticModel",
                                                          "displayName": name}}), encoding="utf-8")
    if ws_name:
        (d / "envelope.json").write_text(json.dumps({"workspaceId": ws, "itemId": guid,
                                                     "workspaceName": ws_name}), encoding="utf-8")
    return d


def _report(root: pathlib.Path, ws: str, guid: str, model: str) -> None:
    rep = root / "reports" / ws / guid
    (rep / "definition").mkdir(parents=True)
    (rep / "definition.pbir").write_text(json.dumps({"datasetReference": {"byConnection": {
        "connectionString": f"Data Source=powerbi://x;semanticmodelid={model}"}}}), encoding="utf-8")


@pytest.fixture
def chain(tmp_path) -> pathlib.Path:
    """An extract: a report on TOP, TOP over MID, MID over CORE, CORE over the warehouse."""
    root = tmp_path / "extract"
    _model(root, WS_CORE, CORE, "Sales Core", CORE_TMDL, ws_name="Core Data")
    _model(root, WS_CORE, MID, "Sales Mid",
           _composite_tmdl("Sales Core", "Core Data", [("Orders", "Orders"),
                                                       ("Region", "Region")]),
           _expressions("Sales Core", "Core Data"), ws_name="Core Data")
    _model(root, WS_DEPT, TOP, "Dept Sales",
           _composite_tmdl("Sales Mid", "Core Data", [("Dept Orders", "Orders"),
                                                      ("Region", "Region")],
                           extra="table Targets\n\n\tmeasure 'Target' = 100\n"),
           _expressions("Sales Mid", "Core Data"), ws_name="Dept")
    _report(root, WS_DEPT, REPORT, TOP)
    return root


def _table(facts: dict, logical: str) -> dict:
    return next(t for t in facts["tables"] if t.get("logical_name") == logical)


# ── composite models ─────────────────────────────────────────────────────────────────────
def test_a_shared_expression_names_the_model_it_reads_by_directquery():
    ref = mquery.remote_model('let S = AnalysisServices.Database("powerbi://api.powerbi.com/'
                              'v1.0/myorg/Core%20Data", "Sales Core") in S')
    assert ref == {"server": "powerbi://api.powerbi.com/v1.0/myorg/Core%20Data",
                   "workspace": "Core Data", "model": "Sales Core"}
    assert mquery.remote_model('// S = AnalysisServices.Database("a", "b")\nS = 1') is None


def test_a_chain_two_deep_resolves_to_the_warehouse_table_at_its_end(chain):
    facts = powerbi.parse(chain / "semanticModels" / WS_DEPT / TOP)
    orders = _table(facts, "Dept Orders")
    assert orders["name"] == "salesdb.core.fct_orders"
    assert orders["source_lineage"]["object"] == "fct_orders"
    assert {c["name"]: c["source_column"] for c in orders["columns"]} == {
        "order_amount": "order_amount", "region_code": "region_code"}
    # The measure declared at the end of the chain, homed on THIS model's table name.
    total = next(m for m in facts["measures"] if m["name"] == "Total Amount")
    assert total["home_table"] == "Dept Orders"
    assert total["formula"] == "SUM(Orders[order_amount])"
    # A relationship declared upstream, under this model's names.
    assert {(r["from_table"], r["to_table"]) for r in facts["relationships"]} == {
        ("Dept Orders", "Region")}
    assert any("Sales Mid" in n for n in facts["_reader_notes"])


def test_a_missing_link_is_refused_by_name(chain):
    import shutil
    shutil.rmtree(chain / "semanticModels" / WS_CORE / CORE)
    with pytest.raises(ReaderRefused) as e:
        powerbi.parse(chain / "semanticModels" / WS_DEPT / TOP)
    assert "'Sales Core'" in str(e.value) and "was not supplied" in str(e.value)
    assert "with_model" in str(e.value)


def test_a_chain_that_loops_is_refused(tmp_path):
    root = tmp_path / "extract"
    _model(root, WS_CORE, CORE, "Loop A", _composite_tmdl("Loop B", "W", [("T", "T")]),
           _expressions("Loop B", "W"))
    _model(root, WS_CORE, MID, "Loop B", _composite_tmdl("Loop A", "W", [("T", "T")]),
           _expressions("Loop A", "W"))
    with pytest.raises(ReaderRefused) as e:
        powerbi.parse(root / "semanticModels" / WS_CORE / CORE)
    assert "loops" in str(e.value)


def test_an_upstream_table_that_does_not_exist_is_refused(chain):
    top = chain / "semanticModels" / WS_DEPT / TOP / "definition" / "model.tmdl"
    top.write_text(_composite_tmdl("Sales Mid", "Core Data", [("X", "Nowhere")]), encoding="utf-8")
    with pytest.raises(ReaderRefused) as e:
        powerbi.parse(top.parent.parent)
    assert "'Nowhere'" in str(e.value)


def test_two_models_of_one_name_are_told_apart_by_workspace(chain):
    # A copy of the core model in another workspace, under the same name.
    _model(chain, WS_DEPT, "bbbbbbbb-0000-4000-8000-000000000009", "Sales Core",
           CORE_TMDL.replace("FCT_ORDERS", "FCT_ORDERS_DEV"), ws_name="Dev")
    facts = powerbi.parse(chain / "semanticModels" / WS_DEPT / TOP)
    assert _table(facts, "Dept Orders")["name"] == "salesdb.core.fct_orders"


def test_pbip_folders_side_by_side_resolve_a_chain(tmp_path):
    """Outside an extract the upstream model is a folder beside this one."""
    core = tmp_path / "Sales Core.SemanticModel"
    (core / "definition").mkdir(parents=True)
    (core / "definition" / "model.tmdl").write_text(CORE_TMDL, encoding="utf-8")
    top = tmp_path / "Dept.SemanticModel"
    (top / "definition").mkdir(parents=True)
    (top / "definition" / "model.tmdl").write_text(
        _composite_tmdl("Sales Core", "Core Data", [("Orders", "Orders")]), encoding="utf-8")
    (top / "definition" / "expressions.tmdl").write_text(_expressions("Sales Core", "Core Data"), encoding="utf-8")
    facts = powerbi.parse(top)
    assert _table(facts, "Orders")["name"] == "salesdb.core.fct_orders"


def test_a_bim_composite_model_resolves_its_chain_to_a_bim_beside_it(tmp_path):
    def bim(name, tables, expressions=()):
        return json.dumps({"name": name, "model": {"name": name, "tables": tables,
                                                   "expressions": list(expressions)}})
    (tmp_path / "core.bim").write_text(bim("Sales Core", [{
        "name": "Orders", "columns": [{"name": "amount", "sourceColumn": "AMT"}],
        "measures": [{"name": "Total", "expression": "SUM(Orders[amount])"}],
        "partitions": [{"source": {"type": "m", "expression": [
            'let S = Snowflake.Databases("a","W"), D = S{[Name="DB"]}[Data],',
            'C = D{[Name="SC"]}[Data], T = C{[Name="ORDERS"]}[Data] in T']}}]}]), encoding="utf-8")
    (tmp_path / "top.bim").write_text(bim("Top", [{
        "name": "Orders", "columns": [{"name": "amount", "sourceColumn": "amount"}],
        "partitions": [{"source": {"type": "entity", "entityName": "Orders",
                                   "expressionSource": "DQ"}}]}],
        [{"name": "DQ", "kind": "m",
          "expression": 'let S = AnalysisServices.Database("powerbi://x/myorg/W", "Sales Core")'
                        ' in S'}]), encoding="utf-8")
    facts = tabular.parse(tmp_path / "top.bim")
    t = facts["tables"][0]
    assert t["name"] == "db.sc.orders" and t["logical_name"] == "Orders"
    assert t["columns"][0]["source_column"] == "amt"
    assert [m["name"] for m in facts["measures"]] == ["Total"]


# ── Direct Lake ──────────────────────────────────────────────────────────────────────────
DIRECT_LAKE = """\
table Sales

\tcolumn amount
\t\tdataType: double
\t\tsourceColumn: amount

\tpartition Sales = entity
\t\tmode: directLake
\t\tsource
\t\t\tentityName: fact_sales
\t\t\tschemaName: gold
\t\t\texpressionSource: DatabaseQuery

table Customer

\tcolumn customer_id
\t\tdataType: int64
\t\tsourceColumn: customer_id

\tpartition Customer = entity
\t\tmode: directLake
\t\tsource
\t\t\tentityName: dim_customer
\t\t\texpressionSource: DatabaseQuery
"""

SQL_ENDPOINT = """\
expression DatabaseQuery =
\t\tlet
\t\t    database = Sql.Database("xyz.datawarehouse.fabric.microsoft.com", "SalesLakehouse")
\t\tin
\t\t    database
\tlineageTag: 1234
"""

ONELAKE = """\
expression 'DirectLake - Sales' =
\t\tlet
\t\t    Source = AzureStorage.DataLake("https://onelake.dfs.fabric.microsoft.com/ws-1/lake-1",
\t\t        [HierarchicalNavigation=true])
\t\tin
\t\t    Source
"""


def _direct_lake(tmp_path, expressions, tmdl=DIRECT_LAKE) -> dict:
    d = tmp_path / "Lake.SemanticModel"
    (d / "definition").mkdir(parents=True)
    (d / "definition" / "model.tmdl").write_text(tmdl, encoding="utf-8")
    (d / "definition" / "expressions.tmdl").write_text(expressions, encoding="utf-8")
    return powerbi.parse(d)


def test_direct_lake_records_the_lakehouse_table_in_lineage(tmp_path):
    facts = _direct_lake(tmp_path, SQL_ENDPOINT)
    sales = _table(facts, "Sales")
    lin = sales["source_lineage"]
    assert (lin["connection"], lin["database"], lin["schema"], lin["object"]) == (
        "xyz.datawarehouse.fabric.microsoft.com", "SalesLakehouse", "gold", "fact_sales")
    assert lin["object_kind"] == "table"
    assert sales["name"] == "saleslakehouse.gold.fact_sales"
    # No schemaName on a SQL endpoint: the endpoint's own schema, dbo.
    assert _table(facts, "Customer")["name"] == "saleslakehouse.dbo.dim_customer"


def test_direct_lake_on_onelake_names_the_item_and_assumes_no_schema(tmp_path):
    tmdl = DIRECT_LAKE.replace("DatabaseQuery", "'DirectLake - Sales'")
    facts = _direct_lake(tmp_path, ONELAKE, tmdl)
    lin = _table(facts, "Customer")["source_lineage"]
    assert lin["database"] == "lake-1" and lin["schema"] is None
    assert lin["connection"].startswith("https://onelake.")
    assert _table(facts, "Sales")["name"] == "lake-1.gold.fact_sales"


def test_direct_lake_in_a_bim(tmp_path):
    p = tmp_path / "lake.bim"
    p.write_text(json.dumps({"model": {"name": "Lake", "tables": [{
        "name": "Sales", "columns": [{"name": "amount"}],
        "partitions": [{"mode": "directLake", "source": {
            "type": "entity", "entityName": "fact_sales", "schemaName": "gold",
            "expressionSource": "DatabaseQuery"}}]}],
        "expressions": [{"name": "DatabaseQuery", "kind": "m", "expression": [
            "let", 'database = Sql.Database("ep.example.com", "WH1")', "in", "database"]}]}}), encoding="utf-8")
    t = tabular.parse(p)["tables"][0]
    assert t["name"] == "wh1.gold.fact_sales" and t["logical_name"] == "Sales"


# ── an extract root holding one model a run can read ─────────────────────────────────────
def test_an_extract_root_with_one_model_is_read_as_that_model(tmp_path):
    root = tmp_path / "extract"
    model = _model(root, WS_CORE, CORE, "Sales Core", CORE_TMDL)
    reader = _readers.load("powerbi")
    assert reader.refuse(root) is None
    assert reader.one_model(root) == model
    assert powerbi.parse(root)["model_name"] == "Sales Core"


def test_an_extract_root_with_several_models_is_still_refused(tmp_path):
    root = tmp_path / "extract"
    _model(root, WS_CORE, CORE, "Sales Core", CORE_TMDL)
    _model(root, WS_DEPT, MID, "Other", CORE_TMDL)
    reader = _readers.load("powerbi")
    assert "ONE model" in (reader.refuse(root) or "")
    assert reader.one_model(root) is None
    with pytest.raises(layout.ExtractError):
        powerbi.parse(root)


def test_the_upstream_models_of_a_chain_are_no_choice(chain):
    """A report's model and the models it chains to are ONE thing to read."""
    assert powerbi.readable_models(chain) == [chain / "semanticModels" / WS_DEPT / TOP]
    assert _readers.load("powerbi").one_model(chain) == chain / "semanticModels" / WS_DEPT / TOP


Tests = pytest.cases(globals())
