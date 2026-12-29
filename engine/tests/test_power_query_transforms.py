"""Power Query row and value steps that were refused by name, now SQL (readers/mquery_steps).

Columns renamed by a function, custom functions, `try ... otherwise`, comparers, pivot and
unpivot, fill down / up, replace values, dates relative to the refresh, division by zero and
the rounding modes. Each statement runs on DuckDB over small synthetic tables whose rows
carry the cases that tell a faithful reading from a wrong one. The semantics were seen live
first (Power BI service, Import from a warehouse): the tests pin them.
"""
from __future__ import annotations

import plain_pytest as pytest

import datetime as dt
import math
from decimal import Decimal

import duckdb

from metrics_agent.plugs.readers import mquery_steps as S

DB = "syn_db"


def nav(table: str) -> str:
    return ('Source = Snowflake.Databases("acct.snowflakecomputing.com", "WH"),\n'
            '    Db = Source{[Name="SYN_DB",Kind="Database"]}[Data],\n'
            '    Sch = Db{[Name="SALES",Kind="Schema"]}[Data],\n'
            f'    T = Sch{{[Name="{table}",Kind="Table"]}}[Data]')


def m(*steps: str, table: str = "ORDERS") -> str:
    last = steps[-1].split("=", 1)[0].strip() if steps else "T"
    body = ",\n    ".join([nav(table), *steps])
    return f"let\n    {body}\nin\n    {last}"


ORDERS = [
    # ORDER_ID, CHANNEL, SEGMENT, AMOUNT, QTY, ORDER_DATE
    (1, "ONLINE", "Retail", Decimal("100.50"), 3, "2024-01-15"),
    (2, "ONLINE", "retail", Decimal("2.50"), 1, "2024-02-29"),
    (3, "STORE", "Retail ", None, 2, "2024-06-30"),
    (4, None, None, Decimal("3.50"), 3, "2025-01-01"),
    (5, "PARTNER", "Online", Decimal("1500.00"), 6, "2025-07-01"),
    (6, "STORE", "Wholesale", Decimal("0.00"), 4, None),
]
OCOLS = [("ORDER_ID", "int64"), ("CHANNEL", "string"), ("SEGMENT", "string"),
         ("AMOUNT", "decimal"), ("QTY", "int64"), ("ORDER_DATE", "dateTime")]
WIDE = [(1, Decimal("1.5"), None, Decimal("3.0")), (2, None, Decimal("2.0"), Decimal("4.0")),
        (3, Decimal("5.0"), Decimal("6.0"), None)]
LONG = [(1, "A", Decimal("1.0")), (1, "A", Decimal("2.0")), (1, "B", None), (2, "B", Decimal("5.0")),
        (2, "D", Decimal("7.0")), (3, "D", Decimal("9.0"))]
FILL = [(1, None, None), (2, None, Decimal("1.5")), (3, "A", None), (4, None, None),
        (5, "B", Decimal("4.0")), (6, None, None)]
DIV = [(1, Decimal("10"), Decimal("2")), (2, Decimal("10"), Decimal("0")),
       (3, Decimal("0"), Decimal("0")), (4, Decimal("-5"), Decimal("0")), (5, None, Decimal("0")),
       (6, Decimal("7"), None)]
ROUND = [(1, Decimal("0.25")), (2, Decimal("0.35")), (3, Decimal("-0.35")),
         (4, Decimal("2.5")), (5, Decimal("-2.5")), (6, Decimal("1.005")), (7, Decimal("-0.05")),
         (8, Decimal("12.345")), (9, Decimal("2.675"))]


@pytest.fixture(scope="module")
def db():
    con = duckdb.connect()
    con.execute(f"ATTACH ':memory:' AS {DB}")
    con.execute(f"CREATE SCHEMA {DB}.sales")
    con.execute(f"CREATE TABLE {DB}.sales.orders (ORDER_ID INT, CHANNEL VARCHAR, SEGMENT VARCHAR, "
                "AMOUNT DECIMAL(12,2), QTY INT, ORDER_DATE DATE)")
    con.executemany(f"INSERT INTO {DB}.sales.orders VALUES (?, ?, ?, ?, ?, ?)", ORDERS)
    con.execute(f"CREATE TABLE {DB}.sales.wide (ID INT, Q1 DECIMAL(10,2), Q2 DECIMAL(10,2), "
                "Q3 DECIMAL(10,2))")
    con.executemany(f"INSERT INTO {DB}.sales.wide VALUES (?, ?, ?, ?)", WIDE)
    con.execute(f"CREATE TABLE {DB}.sales.long (ID INT, ATTR VARCHAR, VAL DECIMAL(10,2))")
    con.executemany(f"INSERT INTO {DB}.sales.long VALUES (?, ?, ?)", LONG)
    con.execute(f"CREATE TABLE {DB}.sales.fill (SEQ INT, GRP VARCHAR, V DECIMAL(10,2))")
    con.executemany(f"INSERT INTO {DB}.sales.fill VALUES (?, ?, ?)", FILL)
    con.execute(f"CREATE TABLE {DB}.sales.div (ID INT, A DECIMAL(10,2), B DECIMAL(10,2))")
    con.executemany(f"INSERT INTO {DB}.sales.div VALUES (?, ?, ?)", DIV)
    con.execute(f"CREATE TABLE {DB}.sales.rnd (ID INT, X DECIMAL(12,4))")
    con.executemany(f"INSERT INTO {DB}.sales.rnd VALUES (?, ?)", ROUND)
    con.execute(f"CREATE TABLE {DB}.sales.regions (REGION VARCHAR, TARGET INT)")
    con.executemany(f"INSERT INTO {DB}.sales.regions VALUES (?, ?)",
                    [("RETAIL", 1), ("online", 2), (None, 9)])
    yield con
    con.close()


def read(text: str, cols, **kw) -> S.TableSource:
    return S.read_table(text, columns=cols, dialect="duckdb", **kw)


def rows(db, src: S.TableSource, *names: str) -> list[tuple]:
    assert src.kind == "statement", (src.kind, src.reason)
    sel = ", ".join(src.outputs[n] for n in names)
    out = db.execute(f"SELECT {sel} FROM (\n{src.sql}\n) x").fetchall()
    return sorted(out, key=lambda r: tuple((v is None, str(v)) for v in r))


# ------------------------------------------------------------------ names by a function
def test_columns_renamed_by_a_function_read_their_warehouse_columns(db):
    cols = [("Order Id", "int64"), ("Channel", "string"), ("Amount", "decimal")]
    src = read(m('N = Table.TransformColumnNames(T, each Text.Proper(Text.Replace(_, "_", " ")))',
                 'S = Table.SelectColumns(N, {"Order Id", "Channel", "Amount"})'), cols)
    got = rows(db, src, "Order Id", "Amount")
    assert got[0] == (1, Decimal("100.50")) and len(got) == 6
    assert '"ORDER_ID"' in src.sql
    # A bare function name, and a prefix.
    up = read(m("N = Table.TransformColumnNames(T, Text.Lower)"),
              [("order_id", "int64"), ("amount", "decimal")])
    assert rows(db, up, "order_id")[0] == (1,)
    pre = read(m('N = Table.TransformColumnNames(T, each "src_" & _)',
                 'F = Table.SelectRows(N, each [src_QTY] > 2)'),
               [("src_ORDER_ID", "int64"), ("src_QTY", "int64")])
    assert [r[0] for r in rows(db, pre, "src_ORDER_ID")] == [1, 4, 5, 6]


def test_a_name_function_with_no_preimage_is_refused_by_name():
    src = S.read_table(m('N = Table.TransformColumnNames(T, each "Y")'), columns=[("X", "int64")],
                       dialect="duckdb")
    assert src.kind == "refused" and "TransformColumnNames" in src.reason


# ------------------------------------------------------------------ custom functions
def test_a_custom_function_is_inlined_per_row_and_applied_to_a_table(db):
    cols = [("ORDER_ID", "int64"), ("Band", "string"), ("Net", "decimal")]
    src = read(m('Band = (x as nullable number) as text => if x = null then "None" '
                 'else if x >= 100 then "Large" else "Small"',
                 "Net = (a, optional b) => a - (b ?? 0)",
                 "KeepSome = (t as table) as table => Table.SelectRows(t, each [QTY] >= 2)",
                 'A = Table.AddColumn(KeepSome(T), "Band", each Band([AMOUNT]), type text)',
                 'B = Table.AddColumn(A, "Net", each Net([AMOUNT], [QTY]), type number)',
                 'S = Table.SelectColumns(B, {"ORDER_ID", "Band", "Net"})'), cols)
    got = {r[0]: r[1:] for r in rows(db, src, "ORDER_ID", "Band", "Net")}
    assert got == {1: ("Large", Decimal("97.50")), 3: ("None", None), 4: ("Small", Decimal("0.50")),
                   5: ("Large", Decimal("1494.00")), 6: ("Small", Decimal("-4.00"))}


def test_a_shared_query_that_is_a_function():
    exprs = {"fnClean": "(t as table) => Table.SelectRows(t, each [AMOUNT] > 0)"}
    src = read(m("F = fnClean(T)"), OCOLS, expressions=exprs)
    assert src.kind == "statement" and "> 0" in src.sql


def test_a_recursive_function_is_refused_by_name():
    src = read(m("F = (n) => if n = 0 then 0 else @F(n - 1)",
                 'A = Table.AddColumn(T, "Z", each F([QTY]))'), [*OCOLS, ("Z", "int64")])
    assert src.kind == "refused" and "recursive" in src.reason


# ------------------------------------------------------------------ try ... otherwise
def test_try_otherwise_takes_the_fallback_where_the_body_raises(db):
    cols = [("ORDER_ID", "int64"), ("Chk", "decimal"), ("Div", "decimal"), ("Err", "bool"),
            ("Big", "int64")]
    src = read(m('A = Table.AddColumn(T, "Chk", each try (if [AMOUNT] = null then error "none" '
                 'else [AMOUNT]) otherwise -1)',
                 'B = Table.AddColumn(A, "Div", each try Number.IntegerDivide([QTY], [QTY] - 3) '
                 'otherwise -99)',
                 'C = Table.AddColumn(B, "Err", each (try Comparer.OrdinalIgnoreCase([SEGMENT], '
                 '"retail"))[HasError])',
                 # Inside a try, an if over null raises (Power Query evaluates it itself).
                 'D = Table.AddColumn(C, "Big", each try (if [AMOUNT] > 100 then 1 else 0) '
                 'otherwise -1)'), [*OCOLS, *cols[1:]])
    got = {r[0]: r[1:] for r in rows(db, src, *[c for c, _ in cols])}
    assert got[3][0] == Decimal("-1") and got[1][0] == Decimal("100.50")
    # IntegerDivide by zero is NaN in M, not an error (seen live).
    assert math.isnan(got[1][1]) and got[5][1] == 2 and got[2][1] == 0
    assert got[4][2] is True and got[1][2] is False
    assert got[3][3] == -1 and got[5][3] == 1 and got[2][3] == 0


def test_a_body_that_cannot_raise_is_itself(db):
    src = read(m('A = Table.AddColumn(T, "X", each try [AMOUNT] * 2 otherwise 0)'),
               [*OCOLS, ("X", "decimal")])
    assert "CASE" not in src.sql.split("AS", 1)[0] and "otherwise" not in src.sql


# ------------------------------------------------------------------ comparers
def test_comparers_in_columns_and_filters(db):
    cols = [("ORDER_ID", "int64"), ("Cmp", "int64"), ("In", "bool"), ("Eq", "bool")]
    src = read(m('A = Table.AddColumn(T, "Cmp", each try Comparer.OrdinalIgnoreCase([SEGMENT], '
                 '"retail") otherwise -9)',
                 'B = Table.AddColumn(A, "In", each List.Contains({"RETAIL", "online"}, '
                 '[SEGMENT], Comparer.OrdinalIgnoreCase))',
                 'C = Table.AddColumn(B, "Eq", each Comparer.Equals(Comparer.OrdinalIgnoreCase, '
                 '[SEGMENT], "WHOLESALE"))'), [*OCOLS, *cols[1:]])
    got = {r[0]: r[1:] for r in rows(db, src, *[c for c, _ in cols])}
    # A trailing space is a character; null against text raises (seen live); null is in no
    # list and equals no text.
    assert got[1] == (0, True, False) and got[2] == (0, True, False)
    assert got[3] == (1, False, False) and got[4] == (-9, False, False)
    assert got[5] == (-1, True, False) and got[6] == (1, False, True)
    flt = read(m('F = Table.SelectRows(T, each [SEGMENT] <> null and '
                 'Comparer.OrdinalIgnoreCase([SEGMENT], "retail") = 0)'), OCOLS)
    assert [r[0] for r in rows(db, flt, "ORDER_ID")] == [1, 2]


def test_distinct_and_group_with_a_comparer_keep_the_first_row_in_the_sort(db):
    src = read(m('S0 = Table.SelectColumns(T, {"SEGMENT", "ORDER_ID"})',
                 'So = Table.Sort(S0, {{"ORDER_ID", Order.Descending}})',
                 'D = Table.Distinct(So, {"SEGMENT", Comparer.OrdinalIgnoreCase})'),
               [("SEGMENT", "string"), ("ORDER_ID", "int64")])
    assert rows(db, src, "ORDER_ID", "SEGMENT") == [
        (2, "retail"), (3, "Retail "), (4, None), (5, "Online"), (6, "Wholesale")]
    grp = read(m('So = Table.Sort(T, {{"ORDER_ID", Order.Ascending}})',
                 'G = Table.Group(So, {"SEGMENT"}, {{"n", each Table.RowCount(_), Int64.Type}}, '
                 'GroupKind.Global, Comparer.OrdinalIgnoreCase)'),
               [("SEGMENT", "string"), ("n", "int64")])
    assert rows(db, grp, "SEGMENT", "n") == [("Online", 1), ("Retail", 2), ("Retail ", 1),
                                             ("Wholesale", 1), (None, 1)]
    # On some columns, with no sort: which row is kept is not fixed.
    loose = read(m('D = Table.Distinct(T, {"SEGMENT"})'), OCOLS)
    assert loose.kind == "refused" and "which row" in loose.reason


def test_a_merge_with_a_key_comparer(db):
    exprs = {"Regions": m(table="REGIONS")}
    src = read(m('J = Table.NestedJoin(T, {"SEGMENT"}, Regions, {"REGION"}, "R", '
                 'JoinKind.LeftOuter, {Comparer.OrdinalIgnoreCase})',
                 'X = Table.ExpandTableColumn(J, "R", {"TARGET"}, {"TARGET"})'),
               [("ORDER_ID", "int64"), ("TARGET", "int64")], expressions=exprs)
    assert dict(rows(db, src, "ORDER_ID", "TARGET")) == {1: 1, 2: 1, 3: None, 4: 9, 5: 2,
                                                          6: None}


# ------------------------------------------------------------------ replace, fill
def test_replace_values_and_text(db):
    cols = [("ORDER_ID", "int64"), ("CHANNEL", "string"), ("AMOUNT", "decimal"),
            ("QTY", "int64"), ("SEGMENT", "string")]
    src = read(m('A = Table.ReplaceValue(T, null, "NONE", Replacer.ReplaceValue, {"CHANNEL"})',
                 'B = Table.ReplaceValue(A, "ON", "0n", Replacer.ReplaceText, {"CHANNEL"})',
                 'C = Table.ReplaceValue(B, null, 0, Replacer.ReplaceValue, {"AMOUNT"})',
                 'D = Table.ReplaceValue(C, each [ORDER_ID], 0, Replacer.ReplaceValue, {"QTY"})',
                 'E = Table.ReplaceValue(D, "Retail", "R", Replacer.ReplaceValue, {"SEGMENT"})'),
               [*OCOLS])
    got = {r[0]: r[1:] for r in rows(db, src, *[c for c, _ in cols])}
    assert got[1] == ("0nLINE", Decimal("100.50"), 3, "R")
    assert got[4] == ("N0nE", Decimal("3.50"), 3, None)
    assert got[3] == ("STORE", Decimal("0"), 2, "Retail ")
    assert got[6][2] == 4 and got[2][2] == 1 and got[2][3] == "retail"


def test_replace_with_a_custom_replacer(db):
    src = read(m('R = (v, o, n) => if v = o then n else v',
                 'A = Table.ReplaceValue(T, "STORE", "SHOP", R, {"CHANNEL"})'), OCOLS)
    assert {r[1] for r in rows(db, src, "ORDER_ID", "CHANNEL")} == {"ONLINE", "SHOP",
                                                                     "PARTNER", None}


def test_fill_down_and_up_along_the_sort(db):
    cols = [("SEQ", "int64"), ("GRP", "string"), ("V", "decimal")]
    src = read(m('S = Table.Sort(T, {{"SEQ", Order.Ascending}})', 'F = Table.FillDown(S, {"GRP"})',
                 'U = Table.FillUp(F, {"V"})', table="FILL"), cols)
    assert rows(db, src, "SEQ", "GRP", "V") == [
        (1, None, Decimal("1.5")), (2, None, Decimal("1.5")), (3, "A", Decimal("4.0")),
        (4, "A", Decimal("4.0")), (5, "B", Decimal("4.0")), (6, "B", None)]
    bare = read(m('F = Table.FillDown(T, {"GRP"})', table="FILL"), cols)
    assert bare.kind == "refused" and "order" in bare.reason


# ------------------------------------------------------------------ pivot, unpivot
def test_unpivot_drops_null_values(db):
    cols = [("ID", "int64"), ("Quarter", "string"), ("Value", "decimal")]
    src = read(m('U = Table.Unpivot(T, {"Q1", "Q2", "Q3"}, "Quarter", "Value")', table="WIDE"),
               cols)
    got = rows(db, src, "ID", "Quarter", "Value")
    assert len(got) == 6 and (1, "Q2", None) not in got and (2, "Q2", Decimal("2.00")) in got


def test_unpivot_other_columns_with_and_without_a_column_list(db):
    cols = [("ID", "int64"), ("Attribute", "string"), ("Value", "decimal")]
    listed = read(m('S = Table.SelectColumns(T, {"ID", "Q1", "Q3"})',
                    'U = Table.UnpivotOtherColumns(S, {"ID"}, "Attribute", "Value")',
                    table="WIDE"), cols)
    assert len(rows(db, listed, "ID", "Attribute", "Value")) == 4
    dyn = read(m('R = Table.RemoveColumns(T, {"Q2"})',
                 'U = Table.UnpivotOtherColumns(R, {"ID"}, "Attribute", "Value")', table="WIDE"),
               cols)
    got = rows(db, dyn, "ID", "Attribute", "Value")
    assert got == rows(db, listed, "ID", "Attribute", "Value")
    snow = S.read_table(m('U = Table.UnpivotOtherColumns(T, {"ID"}, "Attribute", "Value")',
                          table="WIDE"), columns=cols)
    assert "LATERAL FLATTEN" in snow.sql and "OBJECT_CONSTRUCT(*)" in snow.sql


def test_pivot_with_a_list_and_with_the_data_s_values(db):
    cols = [("ID", "int64"), ("A", "decimal"), ("B", "decimal")]
    src = read(m('P = Table.Pivot(T, {"A", "B"}, "ATTR", "VAL", List.Sum)', table="LONG"), cols)
    # Every id is a row (a row whose attribute is not pivoted still makes its group).
    assert rows(db, src, "ID", "A", "B") == [(1, Decimal("3.00"), None), (2, None, Decimal("5.00")),
                                            (3, None, None)]
    cnt = read(m('S = Table.SelectColumns(T, {"ID", "ATTR", "VAL"})',
                 'P = Table.Pivot(S, List.Distinct(S[ATTR]), "ATTR", "VAL", List.Count)',
                 table="LONG"), [("ID", "int64"), ("A", "int64"), ("B", "int64"), ("D", "int64")])
    assert rows(db, cnt, "ID", "A", "B", "D") == [(1, 2, 1, 0), (2, 0, 1, 1), (3, 0, 0, 1)]
    unknown = read(m('P = Table.Pivot(T, List.Distinct(T[ATTR]), "ATTR", "VAL", List.Sum)',
                     table="LONG"), [("ID", "int64"), ("A", "decimal")])
    assert unknown.kind == "refused" and "other columns" in unknown.reason


# ------------------------------------------------------------------ division, rounding
def test_division_by_zero_is_infinity_or_nan_as_m_divides(db):
    src = read(m('D = Table.AddColumn(T, "Q", each [A] / [B], type number)', table="DIV"),
               [("ID", "int64"), ("Q", "double")])
    got = dict(rows(db, src, "ID", "Q"))
    assert got[1] == 5 and got[2] == math.inf and got[4] == -math.inf and math.isnan(got[3])
    assert got[5] is None and got[6] is None


def test_rounding_modes(db):
    cols = [("ID", "int64"), *[(c, "double") for c in ("E", "A", "U", "D", "T", "RU", "AZ")]]
    src = read(m('A1 = Table.AddColumn(T, "E", each Number.Round([X], 1))',
                 'A2 = Table.AddColumn(A1, "A", each Number.Round([X], 1, RoundingMode.AwayFromZero))',
                 'A3 = Table.AddColumn(A2, "U", each Number.Round([X], 1, RoundingMode.Up))',
                 'A4 = Table.AddColumn(A3, "D", each Number.Round([X], 1, RoundingMode.Down))',
                 'A5 = Table.AddColumn(A4, "T", each Number.Round([X], 1, RoundingMode.TowardZero))',
                 'A6 = Table.AddColumn(A5, "RU", each Number.RoundUp([X], 1))',
                 'A7 = Table.AddColumn(A6, "AZ", each Number.RoundAwayFromZero([X], 1))',
                 table="RND"), cols)
    got = {r[0]: tuple(float(v) for v in r[1:]) for r in rows(db, src, *[c for c, _ in cols])}
    # Seen live (decimal values): a RoundingMode says which way a tie goes (ToEven,
    # AwayFromZero, Up, Down, TowardZero); RoundUp is the ceiling and RoundAwayFromZero
    # rounds the magnitude up whatever the digit.
    assert got[1] == (0.2, 0.3, 0.3, 0.2, 0.2, 0.3, 0.3)
    assert got[3] == (-0.4, -0.4, -0.3, -0.4, -0.3, -0.3, -0.4)
    assert got[6] == (1.0, 1.0, 1.0, 1.0, 1.0, 1.1, 1.1)
    assert got[7] == (0.0, -0.1, 0.0, -0.1, 0.0, 0.0, -0.1)
    # Not a tie: every mode goes to the nearest value.
    assert got[8][:5] == (12.3,) * 5 and got[9][:5] == (2.7,) * 5


# ------------------------------------------------------------------ relative dates
def test_dates_relative_to_the_refresh_read_the_current_date(db):
    today = db.execute("SELECT CAST(timezone('UTC', current_timestamp) AS DATE)").fetchone()[0]
    db.execute(f"CREATE TABLE {DB}.sales.days AS SELECT CAST(? AS DATE) + CAST(i AS INTEGER) AS D, "
               "CAST(i AS INTEGER) AS I "
               "FROM range(-400, 40) t(i)", [today])
    cols = [("I", "int64"), ("P", "bool"), ("M", "bool"), ("Y", "bool"), ("W", "bool"),
            ("N", "bool"), ("Q", "bool")]
    src = read(m('A = Table.AddColumn(T, "P", each Date.IsInPreviousNDays([D], 10))',
                 'B = Table.AddColumn(A, "M", each Date.IsInPreviousNMonths([D], 2))',
                 'C = Table.AddColumn(B, "Y", each Date.IsInYearToDate([D]))',
                 'E = Table.AddColumn(C, "W", each Date.IsInPreviousNWeeks([D], 1))',
                 'F = Table.AddColumn(E, "N", each Date.IsInNextNDays([D], 3))',
                 'G = Table.AddColumn(F, "Q", each [D] >= Date.AddDays(DateTime.Date('
                 'DateTime.LocalNow()), -2))', table="DAYS"), cols)
    got = dict(sorted((r[0], r[1:]) for r in rows(db, src, *[c for c, _ in cols])))
    assert [i for i in got if got[i][0]] == list(range(-10, 0))
    assert [i for i in got if got[i][4]] == [1, 2, 3]
    assert [i for i in got if got[i][5]] == list(range(-2, 40))
    first = today.replace(day=1)
    two_back = (first - dt.timedelta(days=1)).replace(day=1)
    two_back = (two_back - dt.timedelta(days=1)).replace(day=1)
    months = [i for i in got if got[i][1]]
    assert today + dt.timedelta(days=months[0]) == two_back
    assert today + dt.timedelta(days=months[-1]) == first - dt.timedelta(days=1)
    ytd = [i for i in got if got[i][2]]
    assert today + dt.timedelta(days=ytd[0]) == today.replace(month=1, day=1) and ytd[-1] == 0
    # The previous week: Sunday to Saturday before this week's Sunday (the en-US start).
    week = [today + dt.timedelta(days=i) for i in got if got[i][3]]
    assert len(week) == 7 and week[0].weekday() == 6


# ------------------------------------------------------------------ rows by position
def test_skip_over_a_step_power_query_evaluates_itself(db):
    """Table.Skip of a folded sort breaks the Snowflake refresh (an OFFSET it cannot parse);
    after Table.StopFolding / Table.Buffer Power Query skips the rows itself (seen live)."""
    src = read(m('S = Table.Sort(T, {{"ORDER_ID", Order.Ascending}})', "B = Table.StopFolding(S)",
                 "K = Table.Skip(B, 4)"), OCOLS)
    assert [r[0] for r in rows(db, src, "ORDER_ID")] == [5, 6]


# ------------------------------------------------------------------ index, errors
def test_an_index_column_numbers_the_rows_in_their_sort(db):
    src = read(m('S = Table.Sort(T, {{"AMOUNT", Order.Descending}, {"ORDER_ID", Order.Ascending}})',
                 'I = Table.AddIndexColumn(S, "Index", 1, 1, Int64.Type)'),
               [*OCOLS, ("Index", "int64")])
    got = dict(rows(db, src, "ORDER_ID", "Index"))
    assert got[5] == 1 and got[1] == 2 and got[6] == 5
    bare = read(m('I = Table.AddIndexColumn(T, "Index", 0, 1)'), [*OCOLS, ("Index", "int64")])
    assert bare.kind == "refused" and "order" in bare.reason


def test_error_values_replaced_or_their_rows_removed(db):
    cols = [("ORDER_ID", "int64"), ("Cmp", "int64"), ("Plus", "int64")]
    base = ('A = Table.AddColumn(T, "Cmp", each Comparer.OrdinalIgnoreCase([SEGMENT], "retail"))',
            'B = Table.AddColumn(A, "Plus", each [Cmp] + 1)')
    rep = read(m(*base, 'R = Table.ReplaceErrorValues(B, {{"Cmp", -9}, {"Plus", -8}})'),
               [*OCOLS, *cols[1:]])
    got = {r[0]: r[1:] for r in rows(db, rep, "ORDER_ID", "Cmp", "Plus")}
    # SEGMENT is null on order 4: the comparison raises, and so does every value read from it.
    assert got[4] == (-9, -8) and got[1] == (0, 1) and got[5] == (-1, 0)
    rem = read(m(*base, 'R = Table.RemoveRowsWithErrors(B, {"Plus"})'), [*OCOLS, *cols[1:]])
    assert [r[0] for r in rows(db, rem, "ORDER_ID")] == [1, 2, 3, 5, 6]
    # A column no step makes an error is left as it is.
    same = read(m('R = Table.ReplaceErrorValues(T, {{"AMOUNT", 0}})'), OCOLS)
    assert same.kind in ("plain", "statement")


# ------------------------------------------------------------------ native SQL parameters
def test_native_query_parameters_are_written_as_literals():
    text = ('let\n    Source = Snowflake.Databases("acct.snowflakecomputing.com", "WH"),\n'
            '    Db = Source{[Name="SYN_DB"]}[Data],\n'
            '    Q = Value.NativeQuery(Db, "SELECT ORDER_ID FROM SALES.ORDERS WHERE CHANNEL = @ch '
            "AND NOTE <> '@ch' AND QTY > @n\", [ch = \"O'N\", n = 2])\nin\n    Q")
    src = S.read_table(text, columns=[("ORDER_ID", "int64")])
    assert src.kind == "plain" and src.native_sql is not None
    assert "@ch'" in src.native_sql and "> 2" in src.native_sql and "@n" not in src.native_sql
    pos = S.bind_parameters("SELECT * FROM T WHERE A = ? AND B = ?", ["x", None], "snowflake")
    assert pos == "SELECT * FROM T WHERE A = 'x' AND B = NULL"
    with pytest.raises(S.Refused):
        S.bind_parameters("SELECT @missing", {"other": 1}, "snowflake")


def test_an_output_name_that_is_a_sql_word_is_renamed(db):
    src = read(m('A = Table.AddColumn(T, "Order", each [QTY] * 2)'), [*OCOLS, ("Order", "int64")])
    assert src.outputs["Order"] == "Order_col"
    assert dict(rows(db, src, "ORDER_ID", "Order"))[5] == 12


# ------------------------------------------------------------------ errors through closed steps
_ERR_BASE = ('A = Table.AddColumn(T, "Cmp", each Comparer.OrdinalIgnoreCase([SEGMENT], "retail"))',)


def test_an_error_passes_through_a_group(db):
    """An aggregate over a column holding an M error is an error (its list holds one): the
    grouped row is replaced or removed after the group, as M does."""
    g = 'G = Table.Group(A, {"CHANNEL"}, {{"Sum Cmp", each List.Sum([Cmp]), type number}})'
    rep = read(m(*_ERR_BASE, g, 'R = Table.ReplaceErrorValues(G, {{"Sum Cmp", -99}})'),
               [("CHANNEL", "string"), ("Sum Cmp", "int64")])
    got = dict(rows(db, rep, "CHANNEL", "Sum Cmp"))
    # Order 4 (no SEGMENT, the comparison raises) is the null channel's only row.
    assert got[None] == -99 and got["ONLINE"] == 0 + 0 and got["PARTNER"] == -1
    rem = read(m(*_ERR_BASE, g, 'R = Table.RemoveRowsWithErrors(G, {"Sum Cmp"})'),
               [("CHANNEL", "string"), ("Sum Cmp", "int64")])
    assert None not in dict(rows(db, rem, "CHANNEL", "Sum Cmp"))


def test_an_error_passes_through_a_union_and_a_merge(db):
    u = ('B = Table.SelectRows(T, each [ORDER_ID] > 4)',
         'C = Table.AddColumn(B, "Cmp", each 7)',
         'U = Table.Combine({A, C})')
    rem = read(m(*_ERR_BASE, *u, 'R = Table.RemoveRowsWithErrors(U, {"Cmp"})'),
               [*OCOLS, ("Cmp", "int64")])
    ids = [r[0] for r in rows(db, rem, "ORDER_ID")]
    assert 4 not in ids and ids.count(5) == 2
    j = ('O = Table.SelectColumns(T, {"ORDER_ID"})',
         'J = Table.NestedJoin(O, {"ORDER_ID"}, A, {"ORDER_ID"}, "X", JoinKind.LeftOuter)',
         'E = Table.ExpandTableColumn(J, "X", {"Cmp"}, {"Cmp"})',
         'R = Table.ReplaceErrorValues(E, {{"Cmp", -5}})')
    got = dict(rows(db, read(m(*_ERR_BASE, *j), [("ORDER_ID", "int64"), ("Cmp", "int64")]),
                    "ORDER_ID", "Cmp"))
    assert got[4] == -5 and got[1] == 0


def test_an_error_passes_through_a_fill_an_unpivot_a_pivot_and_a_distinct(db):
    """An M error in a cell stays an error through FillDown (it is no null, and fills the
    nulls below it), Unpivot (its value row) and Pivot (an aggregate over a cell holding it):
    replaced after them as M does (seen live)."""
    fill = ('S2 = Table.Sort(A, {{"ORDER_ID", Order.Ascending}})',
            'F = Table.FillDown(S2, {"Cmp"})', 'R = Table.ReplaceErrorValues(F, {{"Cmp", -9}})')
    got = dict(rows(db, read(m(*_ERR_BASE, *fill), [*OCOLS, ("Cmp", "int64")]),
                    "ORDER_ID", "Cmp"))
    assert got[4] == -9 and got[1] == 0 and got[5] == -1
    unp = ('U = Table.Unpivot(Table.SelectColumns(A, {"ORDER_ID", "Cmp", "QTY"}), {"Cmp", "QTY"}, '
           '"Attr", "Val")', 'R = Table.ReplaceErrorValues(U, {{"Val", -9}})')
    got = rows(db, read(m(*_ERR_BASE, *unp), [("ORDER_ID", "int64"), ("Attr", "string"),
                                                ("Val", "int64")]), "ORDER_ID", "Attr", "Val")
    assert (4, "Cmp", -9) in got and (4, "QTY", 3) in got
    piv = ('P0 = Table.SelectColumns(A, {"SEGMENT", "CHANNEL", "Cmp"})',
           'P = Table.Pivot(P0, {"ONLINE", "STORE"}, "CHANNEL", "Cmp", List.Sum)',
           'R = Table.ReplaceErrorValues(P, {{"ONLINE", -9}, {"STORE", -8}})')
    got = rows(db, read(m(*_ERR_BASE, *piv), [("SEGMENT", "string"), ("ONLINE", "int64"),
                                                ("STORE", "int64")]), "SEGMENT", "ONLINE",
               "STORE")
    assert got and all(v not in (-9, -8) for r in got for v in r[1:])
    # Distinct compares the error and raises it: the refresh fails (seen live), so the table
    # is refused by name, never given a value.
    dis = ('D = Table.Distinct(Table.SelectColumns(A, {"CHANNEL", "Cmp"}))',
           'R = Table.ReplaceErrorValues(D, {{"Cmp", -9}})')
    src = read(m(*_ERR_BASE, *dis), [("CHANNEL", "string"), ("Cmp", "int64")])
    assert src.kind == "refused" and "refresh fails" in src.reason
    # Distinct by a column that holds no error carries the error of another along.
    srt = ('S2 = Table.Sort(A, {{"ORDER_ID", Order.Ascending}})',
           'D = Table.Distinct(S2, {"CHANNEL"})', 'R = Table.ReplaceErrorValues(D, {{"Cmp", -9}})')
    got = dict(rows(db, read(m(*_ERR_BASE, *srt), [*OCOLS, ("Cmp", "int64")]), "CHANNEL", "Cmp"))
    assert got[None] == -9


# ------------------------------------------------------------------ List.Generate
def test_list_generate_makes_a_table_of_its_values(db):
    text = ('let\n'
            '    Source = List.Generate(() => [i = 1, v = 2], each [i] <= 5, '
            'each [i = [i] + 1, v = [v] * 2], each [v]),\n'
            '    T = Table.FromList(Source, Splitter.SplitByNothing(), {"Value"}),\n'
            '    F = Table.SelectRows(T, each [Value] > 4)\n'
            'in\n    F')
    src = read(text, [("Value", "int64")])
    assert sorted(r[0] for r in rows(db, src, "Value")) == [8, 16, 32]
    simple = read('let\n    L = List.Generate(() => 0, each _ < 3, each _ + 1),\n'
                  '    T = Table.FromList(L, Splitter.SplitByNothing(), {"N"})\nin\n    T',
                  [("N", "int64")])
    # With no step after it the table is its rows' statement, under the model's names.
    assert simple.kind == "statement" and simple.reads == []
    assert [r[0] for r in db.execute(simple.sql).fetchall()] == [0, 1, 2]
    rec = read('let\n    T = Table.FromRecords({[K = 1, L = "a"], [K = 2, L = "b"]})\nin\n    T',
               [("K", "int64"), ("L", "string")])
    assert db.execute(rec.sql).fetchall() == [(1, "a"), (2, "b")]


def test_list_generate_that_never_stops_is_refused_by_name(monkeypatch):
    monkeypatch.setattr(S, "_MAX_GENERATED", 50)
    src = read('let\n    L = List.Generate(() => 0, each true, each _ + 1),\n'
               '    T = Table.FromList(L, Splitter.SplitByNothing(), {"N"})\nin\n    T',
               [("N", "int64")])
    assert src.kind == "refused" and "more than 50 values" in src.reason


Tests = pytest.cases(globals())
