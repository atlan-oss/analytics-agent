"""A `.pbix` table named through an M parameter (`Name=@param`) resolves to the parameter's
text literal, and the model's parameters are carried on `bi_facts`."""
from __future__ import annotations

import plain_pytest as pytest


pd = pytest.importorskip("pandas")

from metrics_agent.plugs.readers import mquery  # noqa: E402
from metrics_agent.plugs.readers import pbix  # noqa: E402

M_EXPR = (
    'let\n    Source = Snowflake.Databases(@Account,@Wh,[Role=@Role]),\n'
    '    DB = Source{[Name="SALES_DB",Kind="Database"]}[Data],\n'
    '    SCH = DB{[Name="MART",Kind="Schema"]}[Data],\n'
    '    V = SCH{[Name=@param_orders,Kind="View"]}[Data]\nin\n    V'
)


class _Model:
    def __init__(self, params: list[tuple[str, str]]):
        self.m_parameters = pd.DataFrame(
            [{"ParameterName": n, "Description": None, "Expression": e} for n, e in params])


def test_a_text_parameter_names_the_object():
    model = _Model([
        ("param_orders", '"ORDERS_VW" meta [IsParameterQuery=true, Type="Text"]'),
        ("RangeStart", '#datetime(2025, 1, 1, 0, 0, 0) meta [IsParameterQuery=true]'),
    ])
    lineage = pbix._resolve_object_param(mquery.source_lineage(M_EXPR),
                                         pbix._text_parameters(model))
    assert lineage["object"] == "ORDERS_VW"
    assert (lineage["database"], lineage["schema"]) == ("SALES_DB", "MART")


def test_an_undeclared_parameter_keeps_its_token():
    lineage = pbix._resolve_object_param(mquery.source_lineage(M_EXPR), {})
    assert lineage["object"] == "@param_orders"


def test_only_text_literals_are_substitutable():
    model = _Model([("RangeStart", '#datetime(2025, 1, 1, 0, 0, 0) meta [IsParameterQuery=true]'),
                    ("Limit", '100 meta [IsParameterQuery=true, Type="Number"]')])
    assert pbix._text_parameters(model) == {}


def test_parameters_are_declared_in_the_tmdl_shape():
    model = _Model([("param_orders", '"ORDERS_VW" meta [IsParameterQuery=true, Type="Text"]')])
    assert pbix._parameters(model) == [
        {"name": "param_orders", "value": '"ORDERS_VW"', "kind": "parameter"}]


RENAMED = (
    'let\n    V = SCH{[Name="CAL_VW",Kind="View"]}[Data],\n'
    '    #"Renamed Columns" = Table.RenameColumns(V, {{"DATE", "Date"}, '
    '{"CAL_MONTH_KEY", "Cal-Month"}}),\n'
    '    #"Again" = Table.RenameColumns(#"Renamed Columns", {{"Date", "Calendar Date"}})\n'
    'in\n    #"Again"'
)


def test_renamed_columns_map_back_to_the_warehouse_name():
    assert mquery.column_renames(RENAMED) == {
        "Cal-Month": "CAL_MONTH_KEY", "Calendar Date": "DATE"}


MERGED = (
    'let\n    V = SCH{[Name="ORDERS_VW",Kind="View"]}[Data],\n'
    '    J = Table.NestedJoin(V, {"CUST_ID"}, Customers, {"ID"}, "Customers", JoinKind.LeftOuter),\n'
    '    X = Table.ExpandTableColumn(J, "Customers", {"NAME", "REGION"}, '
    '{"Customers.NAME", "Customers.REGION"}),\n'
    '    A = Table.AddColumn(X, "Net, after tax", each [AMOUNT] * 0.8),\n'
    '    R = Table.RenameColumns(A, {{"Customers.NAME", "Customer"}, {"AMOUNT", "Amount"}, '
    '{"Net, after tax", "Net"}})\nin\n    R'
)


def test_a_rename_of_a_merged_or_added_column_is_not_a_warehouse_rename():
    """Only `AMOUNT` is a column of ORDERS_VW. `Customers.NAME` came from another query and
    `Net, after tax` was computed, so mapping them back would name columns the table lacks."""
    assert mquery.column_renames(MERGED) == {"Amount": "AMOUNT"}


def test_no_rename_step_means_no_renames():
    assert mquery.column_renames(M_EXPR) == {}


def test_unit_ids_do_not_depend_on_the_temp_directory(monkeypatch, tmp_path):
    """The report layer is unpacked under the file's stem, never the temp dir's random name."""
    seen = []
    monkeypatch.setattr(pbix, "_unpack_report", lambda src, dest: seen.append(dest.name) or False)

    class _Empty:
        power_query = dax_columns = dax_measures = relationships = m_parameters = None
        tables = []
        schema = None

    import sys, types
    fake = types.ModuleType("pbixray")
    fake.PBIXRay = lambda path: _Empty()
    monkeypatch.setitem(sys.modules, "pbixray", fake)
    f = tmp_path / "Sales Report.pbix"
    f.write_bytes(b"")
    pbix.parse(f)
    pbix.parse(f)
    assert seen == ["Sales Report", "Sales Report"]


NATIVE = (
    'let\n    Source = Snowflake.Databases("acct.snowflakecomputing.com", "WH"),\n'
    '    Db = Source{[Name="SALES_DB",Kind="Database"]}[Data],\n'
    '    Query = Value.NativeQuery(Db, "SELECT region_code, order_total AS ""Order Total"" '
    'FROM MART.ORDERS", null, [EnableFolding = false])\nin\n    Query'
)


class _NativeModel:
    """A native-query table two of whose columns were renamed in the model view: the model
    keeps the delivered name as `SourceColumn` and adds no Power Query step."""
    m_parameters = dax_columns = None
    tables = ["orders"]

    def __init__(self, source_columns: bool = True):
        self.power_query = pd.DataFrame([{"TableName": "orders", "Expression": NATIVE}])
        self.schema = pd.DataFrame([
            {"TableName": "orders", "ColumnName": "Region", "PandasDataType": "object"},
            {"TableName": "orders", "ColumnName": "Revenue", "PandasDataType": "float64"}])
        self._cols = pd.DataFrame([
            {"TableName": "orders", "Name": "Region", "SourceColumn": "REGION_CODE"},
            {"TableName": "orders", "Name": "Revenue", "SourceColumn": "Order Total"}])
        self._has = source_columns

    @property
    def tmschema_columns(self):
        if not self._has:
            raise KeyError("Column")
        return self._cols


def test_calendar_mark_is_known_only_when_the_file_records_it():
    model = _NativeModel()
    assert "date_table_column" not in pbix._tables(model)[0][0]
    model.tmschema_tables = pd.DataFrame([{"Name": "orders", "DataCategory": "Time"}])
    model._cols["IsKey"] = [1, 0]
    assert pbix._tables(model)[0][0]["date_table_column"] == "Region"
    model.tmschema_tables["DataCategory"] = None
    assert pbix._tables(model)[0][0]["date_table_column"] is None


def test_several_saved_partition_queries_are_refused():
    model = _NativeModel()
    model.power_query = pd.concat([model.power_query, model.power_query], ignore_index=True)
    entry = pbix._tables(model)[0][0]
    assert "several parts" in entry["source_lineage"]["refusal"]


def test_a_column_renamed_in_the_model_is_read_by_its_source_column():
    """The outer query must name what the native query returns, not the model's caption."""
    (orders,) = mquery.attach_native_statements(pbix._tables(_NativeModel())[0])
    assert {c["name"]: c["source_column"] for c in orders["columns"]} == {
        "Region": "src_region_code", "Revenue": "src_order_total"}
    import duckdb
    con = duckdb.connect()
    con.execute("ATTACH ':memory:' AS sales_db; CREATE SCHEMA sales_db.mart; CREATE TABLE sales_db.mart.orders AS SELECT 'N' AS region_code, 3 AS order_total")
    assert con.execute("SELECT src_region_code, src_order_total FROM ("
                       + orders["source_lineage"]["statement"] + ") t").fetchall() == [("N", 3)]


def test_a_file_without_source_columns_keeps_the_model_name():
    (orders,) = pbix._tables(_NativeModel(source_columns=False))[0]
    assert [c["source_column"] for c in orders["columns"]] == ["region", "revenue"]


ADDRESS_THEN_QUERY = (
    'let Source = Databricks.Catalogs("https://adb-1.example.net", "/sql/1.0/warehouses/w"), '
    'Q = Value.NativeQuery(Source{[Name="main"]}[Data], '
    '"SELECT o.amount FROM sales.mart.orders o") in Q  // the live step'
)


def test_a_double_slash_inside_a_string_is_not_a_comment():
    """`https://` is an address, not a comment: the native query after it on the same line
    is still found, and a real trailing comment is still blanked."""
    clean = mquery.strip_m_comments(ADDRESS_THEN_QUERY)
    assert '"https://adb-1.example.net"' in clean and "the live step" not in clean
    assert len(clean) == len(ADDRESS_THEN_QUERY)
    (t,) = mquery.attach_native_statements([{
        "name": "orders", "logical_name": "orders",
        "columns": [{"name": "Amount", "source_column": "amount"}],
        "source_lineage": {"object_kind": "native_query", "raw_expression": ADDRESS_THEN_QUERY}}])
    assert t["source_lineage"]["native_sql"] == "SELECT o.amount FROM sales.mart.orders o"


Tests = pytest.cases(globals())
