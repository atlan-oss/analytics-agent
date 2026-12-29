"""Power Query steps become the table's SQL, or a refusal by name (readers/mquery_steps).

Every statement is run on DuckDB over a small synthetic table whose rows carry the cases that
tell a faithful reading from a wrong one: a NULL channel, a NULL amount, a status in two cases,
amounts that end in .5 (rounding half to even), a NULL join key. Before, every step was ignored
and each table compiled as its bare warehouse table: silently wrong numbers.
"""
from __future__ import annotations

import plain_pytest as pytest

import datetime as dt
from decimal import Decimal

import duckdb

from metrics_agent.plugs.readers import mquery
from metrics_agent.plugs.readers import mquery_steps as S

DB = "syn_db"
ORDERS = [
    # ORDER_ID, CHANNEL, STATUS, AMOUNT, ORDER_DATE, CUSTOMER_KEY
    (1, "ONLINE", "Complete", Decimal("100.50"), "2024-01-15", 1),
    (2, "ONLINE", "complete", Decimal("2.50"), "2024-02-29", 2),
    (3, "STORE", "Returned", None, "2024-06-30", None),
    (4, None, "Complete", Decimal("3.50"), "2025-01-01", 1),
    (5, "PARTNER", "Cancelled", Decimal("1500.00"), "2025-07-01", 3),
    (6, "STORE", None, Decimal("0.00"), None, 9),
]
CUSTOMERS = [(1, "North"), (2, "south"), (3, None), (None, "Nowhere")]


def nav(table: str, db: str = "SYN_DB", schema: str = "SALES") -> str:
    return (f'Source = Snowflake.Databases("acct.snowflakecomputing.com", "WH"),\n'
            f'    Db = Source{{[Name="{db}",Kind="Database"]}}[Data],\n'
            f'    Sch = Db{{[Name="{schema}",Kind="Schema"]}}[Data],\n'
            f'    T = Sch{{[Name="{table}",Kind="Table"]}}[Data]')


def m(*steps: str, table: str = "ORDERS") -> str:
    last = steps[-1].split("=", 1)[0].strip() if steps else "T"
    body = ",\n    ".join([nav(table), *steps])
    return f"let\n    {body}\nin\n    {last}"


COLS = [("ORDER_ID", "int64"), ("CHANNEL", "string"), ("STATUS", "string"),
        ("AMOUNT", "decimal"), ("ORDER_DATE", "dateTime"), ("CUSTOMER_KEY", "int64")]


@pytest.fixture(scope="module")
def db():
    con = duckdb.connect()
    con.execute(f"ATTACH ':memory:' AS {DB}")
    con.execute(f"CREATE SCHEMA {DB}.sales")
    con.execute(f"CREATE TABLE {DB}.sales.orders (ORDER_ID INT, CHANNEL VARCHAR, STATUS VARCHAR, "
                "AMOUNT DECIMAL(12,2), ORDER_DATE DATE, CUSTOMER_KEY INT)")
    con.executemany(f"INSERT INTO {DB}.sales.orders VALUES (?, ?, ?, ?, ?, ?)", ORDERS)
    con.execute(f"CREATE TABLE {DB}.sales.customers (CUSTOMER_KEY INT, REGION VARCHAR)")
    con.executemany(f"INSERT INTO {DB}.sales.customers VALUES (?, ?)", CUSTOMERS)
    yield con
    con.close()


def read(text: str, cols=COLS, **kw) -> S.TableSource:
    return S.read_table(text, columns=cols, dialect="duckdb", **kw)


def rows(db, src: S.TableSource, *names: str) -> list[tuple]:
    assert src.kind == "statement", (src.kind, src.reason)
    sel = ", ".join(src.outputs[n] for n in names) if names else "*"
    out = db.execute(f"SELECT {sel} FROM (\n{src.sql}\n) x").fetchall()
    return sorted(out, key=lambda r: tuple((v is None, str(v)) for v in r))


# ------------------------------------------------------------------ Table.SelectRows
def test_not_equal_keeps_the_rows_whose_value_is_null(db):
    """M's `<>` is never null: `null <> "PARTNER"` is true, so the NULL channel stays."""
    src = read(m('F = Table.SelectRows(T, each [CHANNEL] <> "PARTNER")'))
    assert [r[0] for r in rows(db, src, "ORDER_ID")] == [1, 2, 3, 4, 6]


def test_a_comparison_with_null_drops_the_row(db):
    """`null > 0` is null and Table.SelectRows keeps only rows whose condition is true."""
    src = read(m("F = Table.SelectRows(T, each [AMOUNT] > 0)"))
    assert [r[0] for r in rows(db, src, "ORDER_ID")] == [1, 2, 4, 5]


def test_equality_is_case_sensitive_and_never_null_under_not(db):
    """`not ([STATUS] = "Complete")` keeps the lowercase status and the NULL status."""
    src = read(m('F = Table.SelectRows(T, each not ([STATUS] = "Complete"))'))
    assert [r[0] for r in rows(db, src, "ORDER_ID")] == [2, 3, 5, 6]


def test_list_contains_and_or_and_null_tests(db):
    src = read(m('F = Table.SelectRows(T, each List.Contains({"Complete", "Returned"}, '
                 '[STATUS]) or [CHANNEL] = null)'))
    assert [r[0] for r in rows(db, src, "ORDER_ID")] == [1, 3, 4]
    src = read(m('F = Table.SelectRows(T, each not List.Contains({"Complete"}, [STATUS]))'))
    assert [r[0] for r in rows(db, src, "ORDER_ID")] == [2, 3, 5, 6]
    src = read(m("F = Table.SelectRows(T, each [STATUS] <> null and [ORDER_DATE] <> null)"))
    assert [r[0] for r in rows(db, src, "ORDER_ID")] == [1, 2, 3, 4, 5]


def test_text_functions_and_a_case_insensitive_comparer(db):
    src = read(m('F = Table.SelectRows(T, each Text.StartsWith([STATUS], "comp", '
                 'Comparer.OrdinalIgnoreCase))'))
    assert [r[0] for r in rows(db, src, "ORDER_ID")] == [1, 2, 4]
    src = read(m('F = Table.SelectRows(T, each Text.Contains([STATUS], "omp"))'))
    assert [r[0] for r in rows(db, src, "ORDER_ID")] == [1, 2, 4]


def test_a_parameter_in_a_row_filter_is_its_value(db):
    exprs = {"MinDate": '#date(2025, 1, 1) meta [IsParameterQuery=true, Type="Date"]',
             "Chan": '"STORE" meta [IsParameterQuery=true, Type="Text"]'}
    src = read(m("F = Table.SelectRows(T, each [ORDER_DATE] >= MinDate or [CHANNEL] = Chan)"),
               expressions=exprs)
    assert [r[0] for r in rows(db, src, "ORDER_ID")] == [3, 4, 5, 6]


def test_each_condition_of_a_filter_is_a_line_of_its_own():
    src = read(m('F = Table.SelectRows(T, each [AMOUNT] > 0 and [CHANNEL] <> "X" '
                 'and [STATUS] <> null)'))
    where = src.sql.split("WHERE", 1)[1]
    assert where.count("\n  AND  ") == 2


# ------------------------------------------------------------------ Table.AddColumn
def test_a_conditional_column_over_a_null_takes_the_else_branch(db):
    """An `if` whose condition is null takes its `else` branch (seen live)."""
    cols = [*COLS, ("Size", "string")]
    src = read(m('A = Table.AddColumn(T, "Size", each if [AMOUNT] >= 1000 then "Large" '
                 'else if [AMOUNT] >= 100 then "Medium" else "Small", type text)'), cols)
    got = dict(rows(db, src, "ORDER_ID", "Size"))
    assert got == {1: "Medium", 2: "Small", 3: "Small", 4: "Small", 5: "Large", 6: "Small"}


def test_arithmetic_dates_concatenation_and_coalesce(db):
    cols = [*COLS, ("Net", "decimal"), ("Year", "int64"), ("Key", "string"),
            ("Amount Or Zero", "decimal")]
    src = read(m('A = Table.AddColumn(T, "Net", each [AMOUNT] * 0.5 - 1)',
                 'B = Table.AddColumn(A, "Year", each Date.Year([ORDER_DATE]), Int64.Type)',
                 'C = Table.AddColumn(B, "Key", each Text.Upper([CHANNEL]) & "-" & [STATUS])',
                 'D = Table.AddColumn(C, "Amount Or Zero", each [AMOUNT] ?? 0)'), cols)
    got = {r[0]: r[1:] for r in rows(db, src, "ORDER_ID", "Net", "Year", "Key",
                                    "Amount Or Zero")}
    assert got[1] == (Decimal("49.25"), 2024, "ONLINE-Complete", Decimal("100.50"))
    # A null amount and a null date stay null; `&` with null is null.
    assert got[3][:2] == (None, 2024) and got[3][3] == 0
    assert got[4][2] is None and got[6][1] is None
    # A column name that is no SQL identifier is output under a slug the compiler can name.
    assert src.outputs["Amount Or Zero"] == "Amount_Or_Zero"


def test_a_function_with_no_sql_is_refused_by_name():
    src = read(m('A = Table.AddColumn(T, "X", each Text.Proper([CHANNEL]))'),
               [*COLS, ("X", "string")])
    assert src.kind == "refused" and "Text.Proper" in src.reason


def test_division_by_a_column_divides_as_m_does(db):
    """By zero M gives infinity (NaN for 0 / 0), where SQL raises: seen live."""
    src = read(m('A = Table.AddColumn(T, "R", each [AMOUNT] / [ORDER_ID])'),
               [*COLS, ("R", "decimal")])
    assert dict(rows(db, src, "ORDER_ID", "R"))[2] == Decimal("1.25")
    assert "CAST('inf' AS DOUBLE)" in src.sql


# ------------------------------------------------------------------ types
def test_a_whole_number_rounds_half_away_from_zero_and_a_date_drops_its_time(db):
    """As the warehouse's own cast does, which is where the folded step runs (seen live); an
    explicit Number.Round keeps its documented default, half to even."""
    src = read(m('C = Table.TransformColumnTypes(T, {{"AMOUNT", Int64.Type}, '
                 '{"ORDER_DATE", type date}})'))
    got = dict(rows(db, src, "ORDER_ID", "AMOUNT"))
    assert got == {1: 101, 2: 3, 3: None, 4: 4, 5: 1500, 6: 0}
    even = read(m('A = Table.AddColumn(T, "R", each Number.Round([AMOUNT]))'),
                [*COLS, ("R", "decimal")])
    assert dict(rows(db, even, "ORDER_ID", "R"))[2] == 2
    snow = S.read_table(m('A = Table.AddColumn(T, "R", each Number.Round([AMOUNT]))'),
                        columns=[*COLS, ("R", "decimal")])
    assert "ROUND(q1.\"AMOUNT\", 0, 'HALF_TO_EVEN')" in snow.sql


def test_a_type_that_keeps_the_value_leaves_the_table_as_it_is():
    src = read(m('C = Table.TransformColumnTypes(T, {{"CHANNEL", type text}, '
                 '{"AMOUNT", type number}})'))
    assert src.kind == "plain"


def test_a_conversion_by_culture_is_refused():
    src = read(m('C = Table.TransformColumnTypes(T, {{"ORDER_DATE", type date}}, "en-GB")'))
    assert src.kind == "refused" and "culture" in src.reason


# ------------------------------------------------------------------ renames
def test_renames_alone_map_back_to_the_warehouse_columns():
    src = read(m('R = Table.RenameColumns(T, {{"AMOUNT", "Order Amount"}})',
                 'R2 = Table.RenameColumns(R, {{"Order Amount", "Order Amt"}})'))
    assert src.kind == "plain" and src.renames == {"Order Amt": "AMOUNT"}


def test_a_rename_then_a_filter_reads_the_original_column(db):
    cols = [(c if c != "AMOUNT" else "Amt", t) for c, t in COLS]
    src = read(m('R = Table.RenameColumns(T, {{"AMOUNT", "Amt"}})',
                 "F = Table.SelectRows(R, each [Amt] >= 3.5)"), cols)
    assert dict(rows(db, src, "ORDER_ID", "Amt")) == {1: Decimal("100.50"),
                                                      4: Decimal("3.50"),
                                                      5: Decimal("1500.00")}


def test_renames_by_a_function_read_the_column_the_function_renames(db):
    """The model names the columns the function made (`Order_Id` from ORDER_ID); a model
    column the function cannot make is refused by name."""
    cols = [("Order_Id", "int64"), ("Amount", "decimal")]
    src = read(m("R = Table.TransformColumnNames(T, Text.Proper)"), cols)
    assert dict(rows(db, src, "Order_Id", "Amount"))[1] == Decimal("100.50")
    src = read(m("R = Table.TransformColumnNames(T, Text.Proper)"))
    assert src.kind == "refused" and "TransformColumnNames" in src.reason


# ------------------------------------------------------------------ group, distinct, merge, append
def test_group_is_a_pre_aggregated_table(db):
    cols = [("CHANNEL", "string"), ("Total", "decimal"), ("N", "int64"),
            ("Customers", "int64")]
    src = read(m('G = Table.Group(T, {"CHANNEL"}, {{"Total", each List.Sum([AMOUNT]), '
                 'type number}, {"N", each Table.RowCount(_), Int64.Type}, '
                 '{"Customers", each List.Count(List.Distinct([CUSTOMER_KEY])), Int64.Type}})'),
               cols)
    got = {r[0]: r[1:] for r in rows(db, src, "CHANNEL", "Total", "N", "Customers")}
    assert got["ONLINE"] == (Decimal("103.00"), 2, 2)
    # STORE: a NULL amount ignored by the sum; a NULL key is a distinct value of its own.
    assert got["STORE"] == (Decimal("0.00"), 2, 2)
    assert got[None] == (Decimal("3.50"), 1, 1)


def test_a_filter_after_a_group_reads_the_groups(db):
    cols = [("CHANNEL", "string"), ("N", "int64")]
    src = read(m('G = Table.Group(T, {"CHANNEL"}, {{"N", each Table.RowCount(_), Int64.Type}})',
                 "F = Table.SelectRows(G, each [N] > 1)"), cols)
    assert rows(db, src, "CHANNEL", "N") == [("ONLINE", 2), ("STORE", 2)]


def test_distinct_over_the_whole_row(db):
    cols = [("CHANNEL", "string")]
    src = read(m('S = Table.SelectColumns(T, {"CHANNEL"})', "D = Table.Distinct(S)"), cols)
    assert rows(db, src, "CHANNEL") == [("ONLINE",), ("PARTNER",), ("STORE",), (None,)]
    src = read(m('D = Table.Distinct(T, {"CHANNEL"})'))
    assert src.kind == "refused" and "which row" in src.reason


def test_a_merge_with_an_expanded_column(db):
    """Left outer keeps every order; a NULL key matches the customer whose key is NULL."""
    cols = [*COLS, ("Region", "string")]
    exprs = {"Customers": m(table="CUSTOMERS")}
    src = read(m('J = Table.NestedJoin(T, {"CUSTOMER_KEY"}, Customers, {"CUSTOMER_KEY"}, '
                 '"C", JoinKind.LeftOuter)',
                 'X = Table.ExpandTableColumn(J, "C", {"REGION"}, {"Region"})'), cols,
               expressions=exprs)
    got = dict(rows(db, src, "ORDER_ID", "Region"))
    assert got == {1: "North", 2: "south", 3: "Nowhere", 4: "North", 5: None, 6: None}
    assert sorted(src.reads) == ["syn_db.sales.customers", "syn_db.sales.orders"]
    inner = read(m('J = Table.NestedJoin(T, {"CUSTOMER_KEY"}, Customers, {"CUSTOMER_KEY"}, '
                   '"C", JoinKind.Inner)',
                   'X = Table.ExpandTableColumn(J, "C", {"REGION"}, {"Region"})'), cols,
                 expressions=exprs)
    assert sorted(dict(rows(db, inner, "ORDER_ID", "Region"))) == [1, 2, 3, 4, 5]
    anti = read(m('J = Table.NestedJoin(T, {"CUSTOMER_KEY"}, Customers, {"CUSTOMER_KEY"}, '
                  '"C", JoinKind.LeftAnti)', 'R = Table.RemoveColumns(J, {"C"})'),
                expressions=exprs)
    assert [r[0] for r in rows(db, anti, "ORDER_ID")] == [6]


def test_an_append_aligns_columns_by_name(db):
    exprs = {"Big": m("F = Table.SelectRows(T, each [AMOUNT] >= 100)",
                      'S = Table.SelectColumns(F, {"ORDER_ID", "AMOUNT"})'),
             "Small": m("F = Table.SelectRows(T, each [AMOUNT] < 100)",
                        'S = Table.SelectColumns(F, {"ORDER_ID", "CHANNEL"})')}
    src = read("let\n    C = Table.Combine({Big, Small})\nin\n    C",
               [("ORDER_ID", "int64"), ("AMOUNT", "decimal"), ("CHANNEL", "string")],
               expressions=exprs)
    got = rows(db, src, "ORDER_ID", "AMOUNT", "CHANNEL")
    assert got == [(1, Decimal("100.50"), None), (2, None, "ONLINE"), (4, None, None),
                   (5, Decimal("1500.00"), None), (6, None, "STORE")]


def test_the_first_rows_of_a_sorted_table_are_its_order_and_limit(db):
    """Table.Sort then Table.FirstN folds to ORDER BY ... LIMIT n (the warehouse's own NULL
    order, as the connector folds it); LastN is the reversed order."""
    src = read(m('S = Table.Sort(T, {{"AMOUNT", Order.Descending}})', "F = Table.FirstN(S, 2)"))
    assert src.kind == "statement", src.reason
    assert "ORDER BY" in src.sql and "LIMIT 2" in src.sql
    db.execute("SET default_null_order = 'nulls_first'")
    try:
        top = rows(db, src, "ORDER_ID", "AMOUNT")
    finally:
        db.execute("SET default_null_order = 'nulls_last'")
    # Descending with NULLS FIRST (Snowflake's default for DESC): the NULL amount, then 1500.
    assert sorted(r[0] for r in top) == [3, 5]
    last = read(m('S = Table.Sort(T, {{"ORDER_ID", Order.Ascending}})', "F = Table.LastN(S, 2)"))
    assert [r[0] for r in rows(db, last, "ORDER_ID")] == sorted(r[0] for r in ORDERS)[-2:]


def test_skip_remove_range_and_max_min_keep_rows_by_their_sorted_position(db):
    """Skip / RemoveFirstN drop the first n rows of the sorted table (1 with no count),
    RemoveLastN the last n, Range keeps `count` rows from `offset`; MaxN / MinN sort by their
    own column. Before, RemoveLastN was read as LastN (it ENDS in "LastN") and kept the very
    rows it removes; the others were refused by name."""
    by_id = sorted(r[0] for r in ORDERS)
    asc = 'S = Table.Sort(T, {{"ORDER_ID", Order.Ascending}})'
    for step, want in (("F = Table.Skip(S, 2)", by_id[2:]),
                       ("F = Table.RemoveFirstN(S)", by_id[1:]),
                       ("F = Table.RemoveLastN(S, 2)", by_id[:-2]),
                       ("F = Table.Range(S, 1, 3)", by_id[1:4]),
                       ("F = Table.Range(S, 4)", by_id[4:])):
        src = read(m(asc, step))
        assert src.kind == "statement", (step, src.reason)
        assert [r[0] for r in rows(db, src, "ORDER_ID")] == want, step
    top = read(m('F = Table.MaxN(T, "ORDER_ID", 2)'))
    assert [r[0] for r in rows(db, top, "ORDER_ID")] == by_id[-2:]
    low = read(m('F = Table.MinN(T, {"ORDER_ID"}, 2)'))
    assert [r[0] for r in rows(db, low, "ORDER_ID")] == by_id[:2]
    cond = read(m('F = Table.MaxN(T, "ORDER_ID", each [AMOUNT] > 5)'))
    assert cond.kind == "refused" and "Table.MaxN" in cond.reason


def test_keeping_rows_by_position_without_a_sort_is_refused():
    src = read(m("F = Table.FirstN(T, 3)"))
    assert src.kind == "refused" and "Table.FirstN" in src.reason
    src = read(m('S = Table.Sort(T, {{"AMOUNT", Order.Descending}})',
                 "F = Table.FirstN(S, each [AMOUNT] > 5)"))
    assert src.kind == "refused"


# ------------------------------------------------------------------ references
def test_a_table_read_through_another_query_two_hops(db):
    exprs = {"Base": m(), "Staging": 'let\n    S = Base,\n    F = Table.SelectRows(S, each '
                                     '[AMOUNT] > 0)\nin\n    F'}
    src = read('let\n    Source = #"Staging",\n    R = Table.RenameColumns(Source, '
               '{{"AMOUNT", "Amount"}})\nin\n    R',
               [(c if c != "AMOUNT" else "Amount", t) for c, t in COLS], expressions=exprs)
    assert [r[0] for r in rows(db, src, "ORDER_ID")] == [1, 2, 4, 5]
    plain = read('let\n    Source = Base\nin\n    Source', expressions=exprs)
    assert plain.kind == "plain" and plain.base_object == "ORDERS"


def test_a_cycle_is_refused_and_a_custom_function_applied():
    exprs = {"A": "let S = B in S", "B": "let S = A in S"}
    src = read("let S = A in S", expressions=exprs)
    assert src.kind == "refused" and "cycle" in src.reason
    exprs = {"fnClean": "(t as table) => Table.SelectRows(t, each [AMOUNT] > 0)"}
    src = read(m("F = fnClean(T)"), expressions=exprs)
    assert src.kind == "statement" and "> 0" in src.sql


# ------------------------------------------------------------------ native SQL
NATIVE_DB = ('Source = Snowflake.Databases("acct.snowflakecomputing.com", "WH"),\n'
             '    Db = Source{[Name="SYN_DB"]}[Data]')


def test_native_sql_built_from_parameters_is_written_with_their_values():
    exprs = {"Region": '"EAST" meta [IsParameterQuery=true, Type="Text"]',
             "Start": '#date(2025, 1, 1) meta [IsParameterQuery=true, Type="Date"]',
             "Lim": '5 meta [IsParameterQuery=true, Type="Number"]'}
    text = (f"let\n    {NATIVE_DB},\n    Q = Value.NativeQuery(Db, \"SELECT * FROM "
            "SALES.ORDERS WHERE REGION = '\" & Region & \"' AND D >= '\" & "
            "Date.ToText(Start, \"yyyy-MM-dd\") & \"' AND N > \" & Number.ToText(Lim), null, "
            "[EnableFolding=true])\nin\n    Q")
    src = S.read_table(text, expressions=exprs)
    assert src.kind == "plain"
    assert "REGION = 'EAST'" in src.native_sql and "D >= '2025-01-01'" in src.native_sql
    assert "N > 5" in src.native_sql
    # Two-part names are qualified from the navigated database.
    assert "SYN_DB.SALES.ORDERS" in src.native_sql


def test_native_sql_from_an_expression_the_reader_cannot_evaluate_is_refused():
    text = (f"let\n    {NATIVE_DB},\n    Q = Value.NativeQuery(Db, \"SELECT * FROM SALES.X "
            "WHERE D > '\" & DateTime.ToText(DateTime.LocalNow()) & \"'\")\nin\n    Q")
    src = S.read_table(text)
    assert src.kind == "refused" and "native SQL" in src.reason


def test_native_sql_names_are_qualified_but_ctes_and_three_part_names_are_not():
    sql = ("WITH recent AS (SELECT * FROM SALES.ORDERS) SELECT r.* FROM recent r "
           "JOIN OTHER_DB.REF.REGIONS g ON g.k = r.k")
    out = S.qualify_native(sql, "snowflake", "SYN_DB", None)
    assert "SYN_DB.SALES.ORDERS" in out and "OTHER_DB.REF.REGIONS" in out
    assert "SYN_DB.SALES.RECENT" not in out.upper().replace(" ", "")
    with pytest.raises(S.Refused, match="no schema"):
        S.qualify_native("SELECT * FROM ORDERS", "snowflake", "SYN_DB", None)
    assert S.qualify_native("SELECT * FROM A.B.C", "snowflake", "SYN_DB", None) == \
        "SELECT * FROM A.B.C"


def test_native_query_then_a_folded_step(db):
    text = (f"let\n    {NATIVE_DB},\n    Q = Value.NativeQuery(Db, \"SELECT ORDER_ID, AMOUNT "
            "FROM syn_db.sales.orders\"),\n    F = Table.SelectRows(Q, each [AMOUNT] > 50)"
            "\nin\n    F")
    src = read(text, [("ORDER_ID", "int64"), ("AMOUNT", "decimal")])
    assert [r[0] for r in rows(db, src, "ORDER_ID")] == [1, 5]


# ------------------------------------------------------------------ sources
@pytest.mark.parametrize("text, label", [
    ('let S = Excel.Workbook(File.Contents("C:\\\\data\\\\targets.xlsx"), null, true), '
     'T = S{[Item="Targets",Kind="Table"]}[Data] in T', "an Excel workbook"),
    ('let S = Excel.Workbook(File.Contents("C:\\\\data\\\\targets.xlsx"), null, true), '
     'T = S{[Item="Sheet1",Kind="Sheet"]}[Data], P = Table.PromoteHeaders(T) in P',
     "an Excel workbook"),
    ('let S = Excel.Workbook(File.Contents("x.xlsx")), T = S{[Item="Rng",Kind="DefinedName"]}'
     '[Data] in T', "an Excel workbook"),
    ('let S = Excel.Workbook(Web.Contents("https://example.sharepoint.com/sites/s/Shared%20'
     'Documents/budget.xlsx"), null, true), T = S{[Item="Budget",Kind="Sheet"]}[Data] in T',
     "a file on SharePoint or OneDrive"),
    ('let S = SharePoint.Files("https://example.sharepoint.com/sites/s", [ApiVersion=15]), '
     'F = S{[Name="budget.csv",#"Folder Path"="x"]}[Content], C = Csv.Document(F) in C',
     "a file on SharePoint or OneDrive"),
    ('let S = Csv.Document(File.Contents("C:\\\\data\\\\x.csv"),[Delimiter=","]) in S',
     "a file"),
    ('let S = Json.Document(Web.Contents("https://api.example.net/v1/x")) in S',
     "a web address"),
    ('let S = OData.Feed("https://example.net/odata") in S', "an OData feed"),
    ('let S = Table.FromValue(42) in S', "data entered in the model"),
])
def test_a_source_that_is_no_warehouse_is_refused_by_name(text, label):
    src = S.read_table(text)
    assert src.kind == "refused" and label in src.reason, src.reason
    assert "not a warehouse table" in src.reason


def test_rows_written_in_the_m_are_their_literal_statement():
    """#table / Table.FromList / FromRecords / FromRows of values the M holds (literals, or a
    list List.Generate makes while the model is read): the statement of those rows."""
    import duckdb
    src = S.read_table('let S = #table({"A", "B"}, {{1, "x"}, {2, null}}) in S',
                       columns=[("A", "int64"), ("B", "string")], dialect="duckdb")
    assert src.kind == "statement" and src.reads == []
    assert duckdb.sql(src.sql).fetchall() == [(1, "x"), (2, None)]


def _entered(rows: list, columns: str) -> str:
    """The M Desktop's Enter Data saves: the rows as JSON, deflated, written as base64."""
    import base64
    import json
    import zlib
    c = zlib.compressobj(9, zlib.DEFLATED, -15)
    text = base64.b64encode(c.compress(json.dumps(rows).encode()) + c.flush()).decode()
    return ('let\n    Source = Table.FromRows(Json.Document(Binary.Decompress(Binary.FromText('
            f'"{text}", BinaryEncoding.Base64), Compression.Deflate)), let _t = ((type nullable '
            f'text) meta [Serialized.Text = true]) in type table [{columns}]),\n'
            '    #"Changed Type" = Table.TransformColumnTypes(Source,{{"Region", type text}, '
            '{"Target Amount", Int64.Type}})\nin\n    #"Changed Type"')


def test_enter_data_rows_are_decoded_while_the_model_is_read():
    """Enter Data: the rows the M holds compressed, as text, then typed (a whole number
    rounded half to even, as M rounds), under a column name with a space."""
    import duckdb
    text = _entered([["North", "1200"], ["South", "2.5"], [None, "3.5"], ['Ea"st', None]],
                    'Region = _t, #"Target Amount" = _t')
    for dialect in ("duckdb", "snowflake"):
        src = S.read_table(text, columns=[("Region", "string"), ("Target Amount", "int64")],
                           dialect=dialect)
        assert src.kind == "statement" and src.reads == [], src.reason
    src = S.read_table(text, columns=[("Region", "string"), ("Target Amount", "int64")],
                       dialect="duckdb")
    assert duckdb.sql(src.sql).fetchall() == [("North", 1200), ("South", 2), (None, 4),
                                              ('Ea"st', None)]


def test_entered_text_that_is_no_plain_number_is_named():
    text = _entered([["North", "1,200"]], 'Region = _t, #"Target Amount" = _t')
    src = S.read_table(text, columns=[("Region", "string"), ("Target Amount", "int64")],
                       dialect="duckdb")
    assert src.kind == "refused" and "culture" in src.reason


def test_table_from_columns_and_a_typed_table_are_their_rows():
    import duckdb
    src = S.read_table('let S = Table.FromColumns({{1, 2, 3}, {"a", "b"}}, {"N", "L"}) in S',
                       columns=[("N", "int64"), ("L", "string")], dialect="duckdb")
    assert duckdb.sql(src.sql).fetchall() == [(1, "a"), (2, "b"), (3, None)]
    src = S.read_table('let S = #table(type table [N = number, #"Long Name" = text], '
                       '{{1, "x"}}) in S', columns=[("N", "int64"), ("Long Name", "string")],
                       dialect="duckdb")
    assert duckdb.sql(src.sql).fetchall() == [(1, "x")]


def test_a_warehouse_table_merged_with_a_workbook_is_refused():
    exprs = {"Targets": 'let S = Excel.Workbook(File.Contents("t.xlsx")), '
                        'T = S{[Item="T",Kind="Table"]}[Data] in T'}
    src = read(m('J = Table.NestedJoin(T, {"CHANNEL"}, Targets, {"CHANNEL"}, "X", '
                 'JoinKind.LeftOuter)'), expressions=exprs)
    assert src.kind == "refused" and "an Excel workbook" in src.reason


# ------------------------------------------------------------------ navigation options
@pytest.mark.parametrize("options", ['', ', [Role="R"]', ', [Implementation="2.0"]',
                                     ', [Role="R", Implementation="2.0", '
                                     'CreateNavigationProperties=false]',
                                     ',\n        [\n            Role = "R"\n        ]'])
def test_snowflake_options_do_not_change_the_lineage(options):
    text = (f'let\n    Source = Snowflake.Databases("acct.snowflakecomputing.com", "WH"'
            f'{options}),\n    Db = Source{{[Name="SYN_DB",Kind="Database"]}}[Data],\n'
            '    Sch = Db{[Name="SALES",Kind="Schema"]}[Data],\n'
            '    T = Sch{[Name="ORDERS",Kind="Table"]}[Data]\nin\n    T')
    lin = mquery.source_lineage(text)
    assert (lin["connection"], lin["database"], lin["schema"], lin["object"]) == (
        "acct.snowflakecomputing.com", "SYN_DB", "SALES", "orders")
    assert S.read_table(text).kind == "plain"
    bare = text.replace(',Kind="Database"', "").replace(',Kind="Schema"', "").replace(
        ',Kind="Table"', "")
    assert S.read_table(bare).base_object == "ORDERS"


def test_parameters_in_the_connector_and_the_navigation_name_the_object():
    params = {"SfServer": "acct.snowflakecomputing.com", "SfWh": "WH", "DbName": "SYN_DB",
              "Schema Name": "SALES"}
    text = ('let\n    Source = Snowflake.Databases(SfServer, SfWh),\n'
            '    Db = Source{[Name=DbName,Kind="Database"]}[Data],\n'
            '    Sch = Db{[Name=#"Schema Name",Kind="Schema"]}[Data],\n'
            '    T = Sch{[Name="ORDERS",Kind="Table"]}[Data]\nin\n    T')
    lin = mquery.source_lineage(mquery.substitute_parameters(text, params))
    assert (lin["connection"], lin["database"], lin["schema"], lin["object"]) == (
        "acct.snowflakecomputing.com", "SYN_DB", "SALES", "orders")
    exprs = {k: f'"{v}" meta [IsParameterQuery=true, Type="Text"]' for k, v in params.items()}
    src = S.read_table(text, expressions=exprs)
    assert src.kind == "plain" and (src.db, src.schema, src.base_object) == (
        "SYN_DB", "SALES", "ORDERS")


def test_parameter_values_of_each_kind():
    vals = S.parameter_values({
        "T": '"x" meta [IsParameterQuery=true, Type="Text"]',
        "N": '5 meta [IsParameterQuery=true, Type="Number"]',
        "D": '#date(2025, 2, 28) meta [IsParameterQuery=true, Type="Date"]',
        "L": '{"a", "b"} meta [IsParameterQuery=true, Type="List"]',
        "Q": 'let S = 1 in S'})
    assert vals == {"T": "x", "N": 5, "D": dt.date(2025, 2, 28), "L": ["a", "b"]}


def test_group_kind_local_groups_runs_of_adjacent_rows_along_the_sort():
    """GroupKind.Local: one group per run of adjacent rows with one key (a null key is one),
    along the Table.Sort before it (proven live)."""
    import duckdb
    m_text = ('let S = #table({"D", "K", "V"}, {{4, "a", 7}, {1, "a", 1}, {3, "b", 5}, '
              '{2, "a", 2}, {6, null, 2}, {5, null, 1}}),\n'
              ' T = Table.Sort(S, {{"D", Order.Ascending}}),\n'
              ' G = Table.Group(T, {"K"}, {{"Total", each List.Sum([V]), type number}, '
              '{"N", each Table.RowCount(_), Int64.Type}}, GroupKind.Local)\nin G')
    src = S.read_table(m_text, columns=[("K", "string"), ("Total", "double"), ("N", "int64")],
                       dialect="duckdb")
    assert src.kind == "statement", src.reason
    assert sorted(duckdb.sql(src.sql).fetchall(), key=str) == [
        ("a", 3, 2), ("a", 7, 1), ("b", 5, 1), (None, 3, 2)]
    # Without a sort the rows have no order, so which are adjacent is not fixed.
    src = S.read_table(m_text.replace('T = Table.Sort(S, {{"D", Order.Ascending}})', "T = S"),
                       columns=[("K", "string"), ("Total", "double"), ("N", "int64")],
                       dialect="duckdb")
    assert src.kind == "refused" and "no fixed order" in src.reason


Tests = pytest.cases(globals())
