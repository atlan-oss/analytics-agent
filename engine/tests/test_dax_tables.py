"""A DAX calculated table as the statement of its rows (readers/daxtables), run on DuckDB:
CALENDAR and GENERATESERIES from the rule table's row series, DATATABLE rows, ADDCOLUMNS
columns, DISTINCT / SUMMARIZE of one table's columns and UNION; anything else is a named
refusal on the table, never a guess. Every name and value here is synthetic."""
from __future__ import annotations

import plain_pytest as pytest

import datetime as dt

import duckdb

from metrics_agent.plugs.readers import daxtables as D


def _rows(sql: str) -> list[tuple]:
    return duckdb.sql(sql).fetchall()


def test_calendar_and_addcolumns():
    sql, cols, reads = D.table_statement(
        'ADDCOLUMNS ( CALENDAR ( DATE ( 2024, 2, 27 ), DATE ( 2024, 3, 2 ) ), "Year", '
        'YEAR ( [Date] ), "Month No", MONTH ( [Date] ) )', "duckdb", {})
    assert cols == ["Date", "Year", "Month No"] and reads == []
    got = _rows(sql)
    assert [r[0] for r in got] == [dt.date(2024, 2, 27) + dt.timedelta(days=i) for i in range(5)]
    assert {(r[1], r[2]) for r in got} == {(2024, 2), (2024, 3)}


def test_generateseries_datatable_and_union():
    sql, cols, _r = D.table_statement("GENERATESERIES ( 0, 1, 0.25 )", "duckdb", {})
    assert cols == ["Value"] and [float(r[0]) for r in _rows(sql)] == [0, 0.25, 0.5, 0.75, 1]
    sql, cols, _r = D.table_statement(
        'UNION ( DATATABLE ( "Band", STRING, "Low", INTEGER, { { "Small", 0 }, { "Big", 100 } } ), '
        'DATATABLE ( "B", STRING, "L", INTEGER, { { "Small", 0 } } ) )', "duckdb", {})
    # UNION keeps duplicates and the first table's names.
    assert cols == ["Band", "Low"] and sorted(_rows(sql)) == [("Big", 100), ("Small", 0),
                                                              ("Small", 0)]


@pytest.mark.parametrize("args,rows,last", [
    ("0, 1, 0.1", 11, 1.0), ("0, 1, 0.05", 20, 0.95), ("0, 0.3, 0.1", 3, 0.2),
    ("0.1, 0.7, 0.2", 4, 0.7), ("1.2, 2.4, 0.4", 4, 2.4), ("1, 10, 3", 4, 10)])
def test_generateseries_counts_its_values_as_dax_adds_the_step(args, rows, last):
    """Seen live (executeQueries, COUNTROWS and MAXX of each series): DAX adds a decimal step
    to a running double, so (0, 1, 0.1) ends at 0.9999999999999999 and keeps it (11 rows) while
    (0, 1, 0.05) and (0, 0.3, 0.1) stop one short of their end (20 and 3 rows). Divided, the
    count was 10, 20, 3, 3: two of them wrong."""
    sql, _c, _r = D.table_statement(f"GENERATESERIES ( {args} )", "duckdb", {})
    got = [float(r[0]) for r in _rows(sql)]
    assert len(got) == rows and got[-1] == pytest.approx(last), got


def test_distinct_and_summarize_read_the_model_table():
    con = duckdb.connect()
    con.execute("CREATE SCHEMA syn")
    con.execute("CREATE TABLE syn.sales (region VARCHAR, channel VARCHAR, amount INT)")
    con.execute("INSERT INTO syn.sales VALUES ('North', 'ONLINE', 1), ('North', 'ONLINE', 2), "
                "('South', 'STORE', 3)")
    tables = {"sales": {"name": "syn.sales", "columns": [
        {"name": "Region", "source_column": "region"}, {"name": "Channel",
                                                         "source_column": "channel"}]}}
    sql, cols, reads = D.table_statement("DISTINCT ( Sales[Region] )", "duckdb", tables)
    assert cols == ["Region"] and reads == ["syn.sales"]
    assert sorted(con.execute(sql).fetchall()) == [("North",), ("South",)]
    sql, cols, _r = D.table_statement("SUMMARIZE ( Sales, Sales[Region], Sales[Channel] )",
                                      "duckdb", tables)
    assert sorted(con.execute(sql).fetchall()) == [("North", "ONLINE"), ("South", "STORE")]


@pytest.mark.parametrize("expr,why", [
    ("CALENDARAUTO ( )", "no date column of a warehouse table"),
    ("CALENDAR ( MIN ( Sales[Day] ), DATE ( 2024, 1, 1 ) )", "not a column of a table"),
    ("FILTER ( Sales, Sales[Amount] > 1 )", "not a table the warehouse holds"),
    ("CROSSJOIN ( Sales, Days )", "is not a CALENDAR")])
def test_another_table_expression_is_refused_by_name(expr, why):
    with pytest.raises(D.NotATable, match=why.replace("(", r"\(").replace(")", r"\)")):
        D.table_statement(expr, "duckdb", {})


def test_a_dialect_without_a_row_series_is_refused_by_name():
    with pytest.raises(D.NotATable, match="no row series for the mysql dialect"):
        D.table_statement("CALENDAR ( DATE ( 2024, 1, 1 ), DATE ( 2024, 1, 2 ) )", "mysql", {})


def test_a_calculated_table_gets_its_statement_and_a_name_no_warehouse_table_has():
    tables = [{"name": "Calendar", "logical_name": "Calendar", "source_lineage": {},
               "_dax_table": "CALENDAR ( DATE ( 2024, 1, 1 ), DATE ( 2024, 1, 3 ) )",
               "columns": [{"name": "Date", "source_column": "[date]"},
                           {"name": "Year", "is_calculated": True, "formula": "YEAR([Date])"}]}]
    assert D.read_calculated_tables(tables, "duckdb") == []
    t = tables[0]
    assert t["name"] == "calculated.dax.calendar__calculated"
    assert t["source_lineage"]["object_kind"] == "statement"
    assert t["columns"][0]["source_column"] == "Date"
    assert len(_rows(t["source_lineage"]["statement"])) == 3


def test_filter_and_selectcolumns_tables_are_their_rows():
    con = duckdb.connect()
    con.execute("CREATE SCHEMA syn")
    con.execute("CREATE TABLE syn.lines (region VARCHAR, amount INT)")
    con.execute("INSERT INTO syn.lines VALUES ('North', 5), ('South', 50), (NULL, 70), "
                "('north', 80)")
    tables = {"lines": {"name": "syn.lines", "columns": [
        {"name": "Region", "source_column": "region"}, {"name": "Amount",
                                                         "source_column": "amount"}]}}
    sql, cols, reads = D.table_statement("FILTER ( Lines, Lines[Amount] > 10 && Lines[Region] "
                                         "<> \"South\" )", "duckdb", tables)
    assert cols == ["Region", "Amount"] and reads == ["syn.lines"]
    # A blank region is not "South" (DAX compares a blank as ""), and text compares without
    # case.
    assert sorted(con.execute(sql).fetchall(), key=str) == sorted([(None, 70), ("north", 80)],
                                                                  key=str)
    sql, cols, _r = D.table_statement("SELECTCOLUMNS ( FILTER ( Lines, Lines[Amount] > 10 ), "
                                      "\"Twice\", Lines[Amount] * 2 )", "duckdb", tables)
    assert cols == ["Twice"] and sorted(con.execute(sql).fetchall()) == [(100,), (140,), (160,)]


Tests = pytest.cases(globals())
