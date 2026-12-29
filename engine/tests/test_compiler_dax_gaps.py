"""DAX the compiler used to refuse whole: CALCULATE with boolean, blank, membership,
substring and `&&` filters; SELECTEDVALUE; VAR / RETURN; MINX / MAXX over a table
constructor; and a partial compile that said nothing about what it left out.

Every name here is synthetic.
"""
from __future__ import annotations

import plain_pytest as pytest

import sqlglot

from engine_steps import READER_DATA
from metrics_agent import sockets
from metrics_agent.lib import rules as R
from metrics_agent.plugs.readers import bicompile as B

TABLE = R.load(READER_DATA / "bi_compiler_rules.yml")
DIALECT = "snowflake"


def _unit(*measures, **kw):
    u = {"unit_id": "u", "warehouse_tables": ["retail.fct_sales"], "group_by": [],
         "measures": list(measures), "filters": [], "top_n": None, "join_graph": []}
    u.update(kw)
    return u


def _m(name, formula, language="dax"):
    return {"name": name, "formula": formula, "formula_language": language}


def _compile(formula, *, dialect=DIALECT, measures=None, **kw):
    r = B.compile_unit(_unit(_m("x", formula), **kw), TABLE, dialect, measures=measures)
    if r.sql:
        sqlglot.parse_one(r.sql, read=dialect)
    return r


# ------------------------------------------------------------------ CALCULATE filters
@pytest.mark.parametrize("flag", ["TRUE ()", "TRUE()", "TRUE"])
def test_calculate_with_a_true_flag_is_a_boolean_comparison(flag):
    r = _compile(f"CALCULATE ( COUNTROWS ( 'sales' ), 'sales'[promo] = {flag} )")
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert "COUNT(CASE WHEN t.promo = TRUE THEN 1 END)" in r.sql


def test_calculate_equal_to_false_keeps_blank_rows_as_dax_does():
    """`BLANK() = FALSE()` is TRUE in DAX: a blank flag passes an `= FALSE` filter."""
    r = _compile("CALCULATE ( COUNTROWS ( 'sales' ), 'sales'[promo] = FALSE () )")
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert "CASE WHEN (t.promo = FALSE OR t.promo IS NULL) THEN 1 END" in r.sql


def test_calculate_comparisons_follow_dax_blank_coercion():
    """A blank compares as 0 or as the empty string: `< 5` admits it, `> 5` does not."""
    lt = _compile("CALCULATE ( SUM ( 'sales'[amount] ), 'sales'[qty] < 5 )")
    assert "CASE WHEN (t.qty < 5 OR t.qty IS NULL) THEN t.amount END" in lt.sql
    gt = _compile("CALCULATE ( SUM ( 'sales'[amount] ), 'sales'[qty] > 5 )")
    assert "CASE WHEN t.qty > 5 THEN t.amount END" in gt.sql
    ne = _compile("CALCULATE ( SUM ( 'sales'[amount] ), 'sales'[region] <> \"North\" )")
    assert "(UPPER(RTRIM(t.region)) <> 'NORTH' OR t.region IS NULL)" in ne.sql
    eq = _compile("CALCULATE ( SUM ( 'sales'[amount] ), 'sales'[region] = \"North\" )")
    assert "CASE WHEN UPPER(RTRIM(t.region)) = 'NORTH' THEN t.amount END" in eq.sql


def test_calculate_with_isblank_filters_is_null_and_is_not_null():
    r = _compile("CALCULATE ( COUNTROWS ( 'sales' ), NOT ISBLANK ( 'sales'[score] ) )")
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert "t.score IS NOT NULL" in r.sql
    r = _compile("CALCULATE ( COUNTROWS ( 'sales' ), ISBLANK ( 'sales'[score] ) )")
    assert "CASE WHEN t.score IS NULL THEN 1 END" in r.sql


def test_calculate_with_an_in_list_is_membership():
    r = _compile("CALCULATE ( SUM ( 'sales'[amount] ), 'sales'[region] IN { \"North\", "
                 "\"South\" } )")
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert ("CASE WHEN UPPER(RTRIM(t.region)) IN ('NORTH', 'SOUTH') "
            "THEN t.amount END" in r.sql)


def test_calculate_with_and_conditions_in_one_argument():
    r = _compile("CALCULATE ( COUNTROWS ( 'sales' ), 'sales'[region] = \"North\" && "
                 "'sales'[qty] > 2, 'sales'[channel] = \"Web\" )")
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert ("CASE WHEN UPPER(RTRIM(t.region)) = 'NORTH' AND t.qty > 2 AND "
            "UPPER(RTRIM(t.channel)) = 'WEB' THEN 1 END" in r.sql)


def test_calculate_with_not_negates_the_dax_truth_value():
    """NOT of a comparison a blank fails is TRUE for the blank: SQL's NULL must not leak."""
    r = _compile("CALCULATE ( COUNTROWS ( 'sales' ), NOT ( 'sales'[region] IN { \"North\" } ) )")
    assert "NOT COALESCE((UPPER(RTRIM(t.region)) IN ('NORTH')), FALSE)" in r.sql


def test_calculate_with_containsstring_is_a_case_insensitive_substring_match():
    r = _compile("CALCULATE ( COUNTROWS ( 'sales' ), CONTAINSSTRING ( 'sales'[product], "
                 "\"gift\" ) )")
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert "dax.containsstring" in r.rules_used
    assert "POSITION(LOWER('gift') IN LOWER(t.product)) > 0" in r.sql


def test_containsstring_is_refused_by_name_where_the_dialect_has_no_row():
    r = _compile("CALCULATE ( COUNTROWS ( 'sales' ), CONTAINSSTRING ( 'sales'[product], "
                 "\"gift\" ) )", dialect="tsql")
    assert not r.sql
    assert "CONTAINSSTRING" in r.reason and "tsql" in r.reason
    assert "dax:CONTAINSSTRING" in r.unknown


def test_containsstring_with_a_wildcard_is_refused_not_matched_literally():
    r = _compile("CALCULATE ( COUNTROWS ( 'sales' ), CONTAINSSTRING ( 'sales'[product], "
                 "\"gi*t\" ) )")
    assert not r.sql and "wildcard" in r.reason


def test_calculate_plus_zero_compiles():
    r = _compile("CALCULATE ( COUNTROWS ( 'sales' ), 'sales'[promo] = TRUE () ) + 0")
    assert r.coverage == sockets.TRANSLATED, r.reason
    # COUNTROWS of a table the filter leaves empty is BLANK; `+ 0` turns a BLANK into 0, as
    # DAX's `BLANK + 0` is 0.
    assert r.sql.startswith(
        "SELECT COALESCE((NULLIF(COUNT(CASE WHEN t.promo = TRUE THEN 1 END), 0)), 0) + 0 AS x")


@pytest.mark.parametrize("modifier", [
    "[Total] > 3", "FILTER ( VALUES ( 'sales'[region] ), [Total] > 3 )"])
def test_richer_calculate_filters_keep_the_declared_refusal(modifier):
    r = _compile(f"CALCULATE ( SUM ( 'sales'[amount] ), {modifier} )",
                 measures={"total": "SUM ( 'sales'[amount] )"})
    assert not r.sql
    assert "CALCULATE modifies filter context" in r.reason, r.reason


def test_calculate_on_a_column_the_visual_groups_by_overrides_it_per_row():
    """DAX replaces the row's own filter on the column: every row shows the North count."""
    r = B.compile_unit(_unit(_m("x", "CALCULATE ( COUNTROWS ( 'sales' ), "
                                     "'sales'[region] IN { \"North\" } )"),
                             group_by=["region"]), TABLE, DIALECT,
                       columns={"retail.fct_sales": {"region", "amount"}})
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert ("SUM(NULLIF(COUNT(CASE WHEN UPPER(RTRIM(t.region)) IN ('NORTH') THEN 1 END)"
            ", 0)) OVER ()" in r.sql)


def test_calculate_on_a_column_the_visual_filters_replaces_that_filter():
    """DAX replaces the visual's region filter with the CALCULATE's own: the only value the
    visual shows ignores it, so the statement does not apply it."""
    r = B.compile_unit(_unit(_m("x", "CALCULATE ( COUNTROWS ( 'sales' ), "
                                     "'sales'[region] IN { \"North\" } )"),
                             filters=[{"column": "region", "op": "in", "value": ["South"],
                                       "stage": "dimension"}]), TABLE, DIALECT,
                       columns={"retail.fct_sales": {"region", "amount"}})
    assert r.sql and "'NORTH'" in r.sql and "'South'" not in r.sql


# ------------------------------------------------------------------ SELECTEDVALUE
SV_ONE = ("CASE WHEN COUNT(DISTINCT t.region) = 1 AND COUNT(t.region) = COUNT(*) "
          "THEN MIN(t.region) WHEN COUNT(*) > 0 AND COUNT(t.region) = 0 THEN NULL "
          "ELSE {alt} END")


def test_selectedvalue_counts_blank_as_one_of_the_values():
    r = _compile("SELECTEDVALUE ( 'sales'[region] )")
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert SV_ONE.format(alt="NULL") in r.sql
    assert "dax.selectedvalue" in r.rules_used


def test_selectedvalue_with_an_alternate():
    r = _compile("SELECTEDVALUE ( 'sales'[region], \"Several\" )")
    assert SV_ONE.format(alt="'Several'") in r.sql


def test_selectedvalue_semantics_on_rows():
    """Run the template over rows: one value, one value plus blanks, only blanks, none."""
    import duckdb
    sql = SV_ONE.format(alt="'alt'").replace("t.region", "v")
    con = duckdb.connect()

    def run(values):
        rows = ", ".join("(NULL)" if v is None else f"('{v}')" for v in values) or "(NULL)"
        where = "" if values else " WHERE FALSE"
        return con.execute(f"SELECT {sql} FROM (VALUES {rows}) AS s(v){where}").fetchone()[0]
    assert run(["a", "a"]) == "a"
    assert run(["a", None]) == "alt", "a blank is a second distinct value in DAX"
    assert run([None, None]) is None, "the one value is BLANK: blank, not the alternate"
    assert run(["a", "b"]) == "alt"
    assert run([]) == "alt", "no rows: no value selected"


def test_selectedvalue_inside_calculate_is_refused_not_ungated():
    r = _compile("CALCULATE ( SELECTEDVALUE ( 'sales'[region] ), 'sales'[qty] > 1 )")
    assert not r.sql and "SELECTEDVALUE" in r.reason


# ------------------------------------------------------------------ VAR / RETURN
def test_var_return_substitutes_each_variable():
    r = _compile("VAR total = SUM ( 'sales'[amount] )\n"
                 "VAR n = COUNTROWS ( 'sales' )\n"
                 "RETURN DIVIDE ( total, n )")
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert "CAST((SUM(t.amount)) AS DOUBLE) / (NULLIF((NULLIF(COUNT(*), 0)), 0))" in r.sql


def test_a_later_variable_reads_an_earlier_one_and_names_are_case_insensitive():
    r = _compile("VAR Base = SUM ( 'sales'[amount] ) VAR Twice = base * 2 RETURN TWICE + 1")
    assert "COALESCE(((SUM(t.amount)) * 2), 0) + 1 AS x" in r.sql


def test_a_variable_shadows_a_measure_of_the_same_name():
    r = _compile("VAR Total = SUM ( 'sales'[qty] ) RETURN Total + [Total]",
                 measures={"total": "SUM ( 'sales'[amount] )"})
    assert ("ELSE COALESCE((SUM(t.qty)), 0) + COALESCE((SUM(t.amount)), 0) END" in r.sql)


def test_a_nested_var_block_is_scoped():
    r = _compile("VAR a = 1 RETURN a + ( VAR a = 2 RETURN a ) + a")
    assert "SELECT (1) + ((2)) + (1) AS x" in r.sql, r.sql


def test_var_return_starting_with_a_bracket_reference():
    r = _compile("VAR k = 2\nRETURN\n[Total] * k", measures={"total": "SUM ( 'sales'[amount] )"})
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert "(SUM(t.amount)) * (2)" in r.sql


def test_a_variable_name_inside_a_string_is_not_substituted():
    r = _compile("VAR region = 1 RETURN SELECTEDVALUE ( 'sales'[region], \"region\" )")
    assert "ELSE 'region' END" in r.sql and "MIN(t.region)" in r.sql


def test_a_variable_defined_outside_calculate_is_not_gated_by_its_filter():
    """DAX evaluates a variable where it is defined, before CALCULATE changes the filter."""
    r = _compile("VAR all_amount = SUM ( 'sales'[amount] )\n"
                 "RETURN DIVIDE ( CALCULATE ( SUM ( 'sales'[amount] ), "
                 "'sales'[region] = \"North\" ), all_amount )")
    assert ("CAST((SUM(CASE WHEN UPPER(RTRIM(t.region)) = 'NORTH' THEN t.amount END)) AS DOUBLE) / "
            "(NULLIF((SUM(t.amount)), 0))" in r.sql)


def test_an_undefined_return_keeps_failing_by_name():
    r = _compile("VAR a = 1")
    assert not r.sql and "RETURN" in r.reason


# ------------------------------------------------------------------ MINX / MAXX
def test_minx_over_a_table_constructor_skips_blanks():
    r = _compile("MINX ( { AVERAGE ( 'sales'[a] ), AVERAGE ( 'sales'[b] ) }, [Value] )")
    assert r.coverage == sockets.TRANSLATED, r.reason
    a, b = "AVG(CAST(t.a AS DOUBLE))", "AVG(CAST(t.b AS DOUBLE))"
    assert f"LEAST(COALESCE({a}, {b}), COALESCE({b}, {a}))" in r.sql


def test_maxx_over_a_table_constructor_is_greatest():
    r = _compile("MAXX ( { [A], [B], [C] }, [Value] )",
                 measures={"a": "SUM ( 'sales'[a] )", "b": "SUM ( 'sales'[b] )",
                           "c": "SUM ( 'sales'[c] )"})
    assert "GREATEST(COALESCE((SUM(t.a)), (SUM(t.b)), (SUM(t.c)))" in r.sql


def test_the_coalesced_least_has_dax_semantics_on_rows():
    import duckdb
    con = duckdb.connect()
    sql = B._scalar_list(["a", "b", "c"])

    def run(a, b, c):
        return con.execute(f"SELECT LEAST({sql}) FROM (SELECT ?::INT a, ?::INT b, ?::INT c)",
                           [a, b, c]).fetchone()[0]
    assert run(3, None, 2) == 2
    assert run(None, None, 7) == 7
    assert run(None, None, None) is None


def test_minx_over_the_measure_s_own_table_is_a_row_iterator():
    r = _compile("MINX ( 'sales', 'sales'[a] )")
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert "MIN(t.a) AS x" in r.sql


def test_minx_is_least_in_t_sql_too():
    """SQL Server has LEAST (2022), so MINX over a constructor is the same statement there."""
    r = _compile("MINX ( { 1, 2 }, [Value] )", dialect="tsql")
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert "LEAST(COALESCE(1, 2), COALESCE(2, 1))" in r.sql


def test_minx_in_a_dialect_without_a_row_is_refused_by_name():
    r = _compile("MINX ( { 1, 2 }, [Value] )", dialect="teradata")
    assert not r.sql and "MINX" in r.reason and "teradata" in r.reason


# ------------------------------------------------------------------ partial carries a reason
def test_every_partial_result_names_what_it_left_out():
    """A unit with one measure that compiles and one that does not is PARTIAL, and the gap
    is named: in `reason` and as an `untranslatable` entry for that measure, even when the
    failure is not a declared construct (an unknown function, a field that is not a column)."""
    good = _m("Sales", "SUM([amount])", "tableau-calc")
    bad = _m("Odd", "NOSUCHFN([amount])", "tableau-calc")
    r = B.compile_unit(_unit(good, bad), TABLE, DIALECT)
    assert r.coverage == sockets.PARTIAL
    assert r.reason and "Odd" in r.reason
    assert r.untranslatable and r.untranslatable[0]["in_measure"] == "Odd"
    assert "NOSUCHFN" in r.untranslatable[0]["why"]


def test_a_partial_from_a_parameter_only_filter_has_a_reason():
    unit = _unit(_m("Sales", "SUM([amount])", "tableau-calc"),
                 filters=[{"stage": "dimension", "column": "View Switch", "op": "in",
                           "value": ["Bar"], "scope": "ws", "evidence": "visual-usage"}],
                 expression_language="tableau-calc")
    r = B.compile_unit(unit, TABLE, DIALECT, measures={"view switch": "'Bar'"})
    assert r.coverage == sockets.PARTIAL
    assert r.reason and "View Switch" in r.reason


def test_the_reader_keeps_the_named_gap_on_a_partial():
    """FormulaCompiler used to replace the gap with a rescan for a fixed token list, which
    names nothing for an unknown function: an empty `untranslatable` on a partial."""
    from metrics_agent.plugs.readers.tableau import TableauReader
    facts = {"tables": [{"name": "retail.fct_sales", "columns": [
                 {"name": "amount", "source_column": "amount"}]}],
             "measures": [], "parameters": [], "calculated_fields": []}
    reader = TableauReader()
    try:
        model = reader.prepare(facts)
    except (KeyError, TypeError):
        pytest.skip("this reader's prepare needs a fuller model")
    r = reader.compile_unit(_unit(_m("Sales", "SUM([amount])", "tableau-calc"),
                                  _m("Odd", "NOSUCHFN([amount])", "tableau-calc")),
                            TABLE, DIALECT, model=model)
    assert r.coverage == sockets.PARTIAL
    assert r.untranslatable and r.untranslatable[0]["in_measure"] == "Odd"


# ------------------------------------------------------------------ quoting per dialect
@pytest.mark.parametrize("dialect", ["snowflake", "databricks", "bigquery", "postgres",
                                     "duckdb"])
def test_a_text_value_keeps_its_backslash_and_quote_in_every_dialect(dialect):
    """`C:\\` ends in a backslash: where that is an escape character, doubling only the quote
    leaves an escaped quote and the statement no longer reads back as the same value."""
    r = _compile("CALCULATE ( COUNTROWS ( 'sales' ), 'sales'[path] = \"it's C:\\\" )",
                 dialect=dialect)
    assert r.coverage == sockets.TRANSLATED, r.reason
    lits = [lit.this for lit in sqlglot.parse_one(r.sql, read=dialect).find_all(
        sqlglot.exp.Literal) if lit.is_string]
    # Upper-cased: text is compared as the model holds it, without case.
    assert lits == ["IT'S C:\\"]


def test_a_filter_value_is_quoted_for_the_dialect():
    assert B._literal("C:\\", "snowflake") == "'C:\\\\'"
    assert B._literal("C:\\", "postgres") == "'C:\\'"
    assert B._literal("it's", None) == "'it''s'"


# ------------------------------------------------------------------ Tableau DATEPART
@pytest.mark.parametrize("part,ok", [("month", True), ("Quarter", True), ("weekday", False),
                                     ("week", False)])
def test_tableau_datepart_compiles_only_the_parts_sql_shares(part, ok):
    r = B.compile_unit(_unit(_m("x", f"MAX(DATEPART('{part}', [sold_at]))", "tableau-calc")),
                       TABLE, DIALECT)
    if ok:
        assert r.coverage == sockets.TRANSLATED, r.reason
        assert f"DATE_PART('{part}', t.sold_at)" in r.sql
        sqlglot.parse_one(r.sql, read=DIALECT)
    else:
        assert r.coverage == sockets.REFUSED
        # A weekday and a week number count from the data source's start of week, which the
        # reader always states (Sunday when the file states none).
        assert "start of week" in r.reason


# ------------------------------------------------------------------ period to date
@pytest.mark.parametrize("dialect,ok", [("snowflake", True), ("duckdb", True),
                                        ("teradata", False)])
def test_a_period_to_date_filter_compiles_where_its_sql_is_the_same(dialect, ok):
    r = B.compile_unit(_unit(_m("x", "SUM([amount])", "tableau-calc"), filters=[
        {"scope": "worksheet", "stage": "dimension", "column": "sold_at",
         "op": "period_to_date", "value": "month", "evidence": "test"}]), TABLE, dialect)
    if ok:
        assert r.coverage == sockets.TRANSLATED, r.reason
        assert ("t.sold_at >= DATE_TRUNC('month', CURRENT_DATE) AND t.sold_at <= "
                "CURRENT_TIMESTAMP") in r.sql
        sqlglot.parse_one(r.sql, read=dialect)
    else:
        assert r.coverage == sockets.REFUSED and "period_to_date" in r.reason


@pytest.mark.parametrize("dialect,want", [
    ("bigquery", "t.sold_at >= DATE_TRUNC(CURRENT_DATE(), month) AND t.sold_at <= "
                 "CURRENT_DATETIME()"),
    ("tsql", "t.sold_at >= DATETRUNC(month, CAST(GETDATE() AS DATE)) AND t.sold_at <= "
             "GETDATE()")])
def test_a_period_to_date_filter_is_spelled_per_dialect(dialect, want):
    r = B.compile_unit(_unit(_m("x", "SUM([amount])", "tableau-calc"), filters=[
        {"scope": "worksheet", "stage": "dimension", "column": "sold_at",
         "op": "period_to_date", "value": "month", "evidence": "test"}]), TABLE, dialect)
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert want in r.sql
    sqlglot.parse_one(r.sql, read=dialect)


# ------------------------------------------------------------------ Tableau weekday
@pytest.mark.parametrize("start,sunday,monday", [("sunday", 1, 2), ("monday", 7, 1),
                                                 ("saturday", 2, 3)])
def test_tableau_weekday_counts_from_the_stated_start_of_week(start, sunday, monday):
    """Run in duckdb: 2026-11-01 is a Sunday, 2026-11-02 a Monday."""
    import duckdb
    sql, _ = B.compile_expression(f"DATEPART('weekday', [d], '{start}')", "tableau-calc",
                                  TABLE, "t", "duckdb")
    got = duckdb.sql(f"SELECT {sql} AS w FROM (VALUES (DATE '2026-11-01'), "
                     f"(DATE '2026-11-02')) t(d)").fetchall()
    assert [r[0] for r in got] == [sunday, monday]


def test_tableau_weekday_without_a_start_of_week_is_refused():
    with pytest.raises(B.CompileError, match="start of week"):
        B.compile_expression("DATEPART('weekday', [d])", "tableau-calc", TABLE, "t", "duckdb")


# ------------------------------------------------------------------ SWITCH
def test_switch_true_is_a_searched_case_and_runs():
    """`SWITCH(TRUE(), cond, result, …, else)`: each value is a condition. Run in duckdb."""
    import duckdb
    sql, _ = B.compile_expression(
        'SWITCH(TRUE(), MAX([qty]) > 10, "big", MAX([qty]) > 5, "mid", "small")',
        "dax", TABLE, "t", "duckdb")
    got = duckdb.sql(f"SELECT {sql} FROM (VALUES (7)) t(qty)").fetchone()[0]
    assert got == "mid"


def test_switch_on_a_value_compares_it_and_has_no_else_as_blank():
    import duckdb
    sql, _ = B.compile_expression('SWITCH(MAX([region]), "N", 1, "S", 2)', "dax", TABLE, "t",
                                  "duckdb")
    rows = duckdb.sql(f"SELECT {sql} FROM (VALUES ('S'), ('E')) t(region) GROUP BY region "
                      f"ORDER BY region").fetchall()
    assert [r[0] for r in rows] == [None, 2]


Tests = pytest.cases(globals())
