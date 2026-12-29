"""The BI→SQL compiler, its rule table, and the autonomous learning loop.

A3 used to ask a model for SQL. Fluent SQL that computes the wrong thing looks exactly like
fluent SQL that computes the right thing, so the mistakes were invisible and the cost was
per-widget forever. The compiler writes the statement; the model reviews it and proposes ROWS.

These tests carry the loop's safety properties, because the loop is autonomous and nothing
else will notice when one of them breaks.
"""
from __future__ import annotations

import plain_pytest as pytest


from engine_steps import READER_DATA
from metrics_agent import sockets
from metrics_agent.plugs.readers import bicompile as B
from metrics_agent.lib import rules as R

RULES = READER_DATA / "bi_compiler_rules.yml"
CORPUS = READER_DATA / "compiler_corpus"


@pytest.fixture(scope="module")
def rules():
    return R.load(RULES)


def _unit(**kw):
    u = {"unit_id": "u", "warehouse_tables": ["retail.fct_sales"], "group_by": [],
         "measures": [], "filters": [], "top_n": None, "join_graph": []}
    u.update(kw)
    return u


COLS = {"retail.fct_sales": {"units_sold", "units_received", "channel", "department",
                             "department_key", "sold_at"},
        "retail.dim_dept": {"department_key", "department_name"}}


# ------------------------------------------------------------------ the compiler
def test_a_shelf_aggregation_compiles(rules):
    r = B.compile_unit(_unit(
        group_by=["department"],
        measures=[{"name": "units_sold", "aggregation": "sum",
                   "formula": None, "formula_language": None}]), rules, "duckdb", columns=COLS)
    assert r.coverage == sockets.TRANSLATED
    assert "SUM(t.units_sold)" in r.sql and "GROUP BY t.department" in r.sql


def test_a_shelf_field_that_cannot_stand_bare_is_quoted(rules):
    """A plain field named `Unit Price` was written `SUM(t.Unit Price)`, which does not parse;
    a legal identifier stays bare so the warehouse folds its case as it always did."""
    import sqlglot
    r = B.compile_unit(_unit(measures=[
        {"name": "Unit Price", "aggregation": "avg", "formula": None, "formula_language": None},
        {"name": "units_sold", "aggregation": "sum", "formula": None, "formula_language": None},
    ]), rules, "snowflake", columns=COLS)
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert 'AVG(CAST(t."Unit Price" AS DOUBLE))' in r.sql and "SUM(t.units_sold)" in r.sql
    sqlglot.parse_one(r.sql, read="snowflake")


def test_a_dax_measure_compiles_and_the_guard_survives(rules):
    """DIVIDE exists BECAUSE it guards against division by zero. A bare `/` turns a blank into
    an error, which is a different answer, not a different spelling."""
    r = B.compile_unit(_unit(measures=[{
        "name": "Sell Through Pct", "aggregation": None, "formula_language": "dax",
        "formula": "DIVIDE(SUM(Sales[units_sold]), SUM(Sales[units_received]))"}]),
        rules, "duckdb", columns=COLS)
    assert r.coverage == sockets.TRANSLATED
    assert "NULLIF(SUM(t.units_received), 0)" in r.sql, "the guard must survive"


def test_a_quoted_dax_table_name_tokenises(rules):
    """`'Date'[Date]` — DAX quotes a table name with a space or a reserved word. Tried after
    the string literal, `'Date'` becomes a string and `[Date]` lands where an operator was
    expected. That is how the Power BI fixture writes time intelligence."""
    assert B.tokenize("SAMEPERIODLASTYEAR('Date'[Date])")[2][0] == "quoted_qualified"


def test_a_context_filter_gets_its_own_scope(rules):
    """Tableau's order of operations is a CORRECTNESS trap. A context filter narrows the
    population before anything downstream; flattening it into the outer WHERE produces a
    statement that runs and returns a different number."""
    r = B.compile_unit(_unit(
        measures=[{"name": "units_sold", "aggregation": "sum", "formula": None,
                   "formula_language": None}],
        filters=[{"stage": "context", "column": "channel", "op": "eq", "value": "RETAIL",
                  "scope": "ws", "evidence": "visual-usage"},
                 {"stage": "dimension", "column": "department", "op": "eq", "value": "Denim",
                  "scope": "ws", "evidence": "visual-usage"}]),
        rules, "duckdb", columns=COLS)
    assert r.coverage == sockets.TRANSLATED
    inner, outer = r.sql.split(") t", 1)
    assert "channel = 'RETAIL'" in inner, "the context filter belongs inside"
    assert "department = 'Denim'" in outer, "the dimension filter belongs outside"


def test_a_join_reaches_a_grouping_column_on_another_table(rules):
    """The old drafter refused this outright for want of join evidence. The unit's own
    relationship graph IS that evidence."""
    r = B.compile_unit(_unit(
        warehouse_tables=["retail.fct_sales", "retail.dim_dept"],
        group_by=["department_name"],
        measures=[{"name": "units_sold", "aggregation": "sum", "formula": None,
                   "formula_language": None}],
        join_graph=[{"from_table": "retail.fct_sales", "from_column": "department_key",
                     "to_table": "retail.dim_dept", "to_column": "department_key",
                     "cardinality": "M:1", "kind": "relationship"}]),
        rules, "duckdb", columns=COLS)
    assert r.coverage == sockets.TRANSLATED
    assert "LEFT JOIN retail.dim_dept j1 ON j1.department_key = t.department_key" in r.sql
    assert "GROUP BY j1.department_name" in r.sql


def test_an_unreachable_grouping_column_refuses(rules):
    r = B.compile_unit(_unit(group_by=["nowhere_col"],
                             measures=[{"name": "units_sold", "aggregation": "sum",
                                        "formula": None, "formula_language": None}]),
                       rules, "duckdb", columns=COLS)
    assert r.coverage == sockets.REFUSED and "no declared relationship" in r.reason


# ------------------------------------------------------------------ declared, not approximated
def test_time_intelligence_is_declared_by_name(rules):
    r = B.compile_unit(_unit(measures=[{
        "name": "LY", "aggregation": None, "formula_language": "dax",
        "formula": "CALCULATE(SUM(Sales[units_sold]), SAMEPERIODLASTYEAR('Date'[Date]))"}]),
        rules, "duckdb", columns=COLS)
    assert r.coverage == sockets.REFUSED
    # Named: the date set, and why (the column is no date table's relationship key here).
    assert r.untranslatable and r.untranslatable[0]["construct"] == "SAMEPERIODLASTYEAR"
    assert "date column" in r.reason


def test_the_rule_is_resolved_before_the_arguments(rules):
    """Parsing arguments first turns a clean "CALCULATE has no SQL form" into whatever syntax
    error its arguments happen to raise — reporting a compiler bug where there is a declared
    limit."""
    r = B.compile_unit(_unit(measures=[{
        "name": "X", "aggregation": None, "formula_language": "dax",
        "formula": "CALCULATE(SUM(Sales[units_sold]), NOSUCHFUNC(1, 2))"}]),
        rules, "duckdb", columns=COLS)
    assert "filter context" in r.reason, \
        "CALCULATE must win over the unknown function nested inside its arguments"
    assert r.unknown == [], "and the inner function is never even reached"


def test_a_filter_with_no_rule_REFUSES_rather_than_dropping_it(rules):
    """The most dangerous failure available: a statement missing a filter the widget applies
    runs fine and returns a different number."""
    r = B.compile_unit(_unit(
        measures=[{"name": "units_sold", "aggregation": "sum", "formula": None,
                   "formula_language": None}],
        filters=[{"stage": "dimension", "column": "channel", "op": "regex_match",
                  "value": "RET.*", "scope": "ws", "evidence": "visual-usage"}]),
        rules, "duckdb", columns=COLS)
    assert r.coverage == sockets.REFUSED
    assert "changes the number" in r.reason and "regex_match" in r.reason


def test_an_unknown_function_names_what_a_rule_would_have_to_cover(rules):
    r = B.compile_unit(_unit(measures=[{
        "name": "X", "aggregation": None, "formula_language": "dax",
        "formula": "NETWORKDAYS(MIN(Sales[units_sold]), 2)"}]), rules, "duckdb", columns=COLS)
    assert r.coverage == sockets.REFUSED and r.unknown == ["dax:NETWORKDAYS"]


def test_one_bad_measure_does_not_cost_the_good_ones(rules):
    """Four measures and one table calculation is three answers plus a declared gap, not zero
    answers."""
    r = B.compile_unit(_unit(measures=[
        {"name": "units_sold", "aggregation": "sum", "formula": None, "formula_language": None},
        {"name": "rnk", "aggregation": None, "formula_language": "tableau-calc",
         "formula": "INDEX()"}]), rules, "duckdb", columns=COLS)
    assert r.coverage == sockets.PARTIAL
    assert "SUM(t.units_sold)" in r.sql
    assert any(u["construct"] == "INDEX" for u in r.untranslatable)


def test_a_multi_value_filter_becomes_an_IN_list(rules):
    """A Tableau filter on several members carries a LIST. `str(['AW25','SS25'])` quotes into
    the single garbage literal `'[''AW25'', ''SS25'']'` — SQL that RUNS, matches nothing, and
    reports a number. No syntax check catches it."""
    r = B.compile_unit(_unit(
        measures=[{"name": "units_sold", "aggregation": "sum", "formula": None,
                   "formula_language": None}],
        filters=[{"stage": "dimension", "column": "channel", "op": "in",
                  "value": ["RETAIL", "OUTLET"], "scope": "ws", "evidence": "visual-usage"}]),
        rules, "duckdb", columns=COLS)
    assert r.coverage == sockets.TRANSLATED
    assert "IN ('RETAIL', 'OUTLET')" in r.sql
    assert "[" not in r.sql, "the list must never be stringified into one literal"


def test_a_multi_value_filter_on_a_scalar_operator_refuses(rules):
    """Only a membership operator can express a list. Anything else would have to flatten it,
    and a flattened list is a literal nobody wrote."""
    r = B.compile_unit(_unit(
        measures=[{"name": "units_sold", "aggregation": "sum", "formula": None,
                   "formula_language": None}],
        filters=[{"stage": "dimension", "column": "channel", "op": "eq",
                  "value": ["RETAIL", "OUTLET"], "scope": "ws", "evidence": "visual-usage"}]),
        rules, "duckdb", columns=COLS)
    assert r.coverage == sockets.REFUSED and "multi-value" in r.reason


_SOLD = [{"name": "units_sold", "aggregation": "sum", "formula": None, "formula_language": None}]


def test_a_filter_with_no_recorded_value_refuses_rather_than_vanishing(rules):
    """The widget applies it; a statement without it is a different number that still runs."""
    r = B.compile_unit(_unit(measures=_SOLD, filters=[
        {"stage": "dimension", "column": "channel", "op": "in", "value": None,
         "scope": "ws", "evidence": "visual-usage"}]), rules, "duckdb", columns=COLS)
    assert r.coverage == sockets.REFUSED and "no value" in r.reason and "channel" in r.reason


def test_a_measure_stage_filter_that_is_not_the_top_n_refuses(rules):
    r = B.compile_unit(_unit(measures=_SOLD, filters=[
        {"stage": "measure", "column": "units_sold", "op": "range", "value": {"min": 10},
         "scope": "ws", "evidence": "visual-usage"}]), rules, "duckdb", columns=COLS)
    assert r.coverage == sockets.REFUSED and "after aggregation" in r.reason


def test_a_top_n_is_ordered_by_its_measure(rules):
    r = B.compile_unit(_unit(group_by=["department"], measures=_SOLD, top_n=5),
                       rules, "duckdb", columns=COLS)
    assert r.coverage == sockets.TRANSLATED
    assert r.sql.endswith("ORDER BY units_sold DESC\nLIMIT 5")
    r = B.compile_unit(_unit(group_by=["department"], measures=_SOLD, top_n=5,
                             sort="units_sold ASC"), rules, "duckdb", columns=COLS)
    assert r.sql.endswith("ORDER BY units_sold ASC\nLIMIT 5")
    r = B.compile_unit(_unit(group_by=["department"], top_n=5), rules, "duckdb", columns=COLS)
    assert r.coverage == sockets.REFUSED and "rank by" in r.reason


def test_a_range_keeps_both_of_its_bounds(rules):
    r = B.compile_unit(_unit(measures=_SOLD, filters=[
        {"stage": "dimension", "column": "sold_at", "op": "range",
         "value": {"min": "2025-01-01", "max": "2025-12-31"},
         "scope": "ws", "evidence": "visual-usage"}]), rules, "duckdb", columns=COLS)
    assert r.coverage == sockets.TRANSLATED
    assert "t.sold_at >= '2025-01-01'" in r.sql and "t.sold_at <= '2025-12-31'" in r.sql
    open_top = B.compile_unit(_unit(measures=_SOLD, filters=[
        {"stage": "dimension", "column": "sold_at", "op": "range",
         "value": {"min": "2025-01-01", "max": None},
         "scope": "ws", "evidence": "visual-usage"}]), rules, "duckdb", columns=COLS)
    assert "<=" not in open_top.sql and ">= '2025-01-01'" in open_top.sql


def test_a_context_filter_keeps_its_literal_intact(rules):
    """The context subquery has no alias, so `t.` is removed from the predicate — but only
    from the column, never from inside a value."""
    r = B.compile_unit(_unit(measures=_SOLD, filters=[
        {"stage": "context", "column": "channel", "op": "eq", "value": "gift.card t.x",
         "scope": "ws", "evidence": "visual-usage"}]), rules, "duckdb", columns=COLS)
    assert r.coverage == sockets.TRANSLATED
    assert "WHERE  channel = 'gift.card t.x'" in r.sql


# ------------------------------------------------------------------ the rule table
def test_the_seeded_table_validates(rules):
    assert len(rules.rows) >= 40
    assert all(r["tier"] == R.STABLE for r in rules.rows), "seeded rows are stable"


def test_a_rule_must_cite_evidence_from_the_closed_vocabulary():
    with pytest.raises(R.RuleError, match="closed vocabulary"):
        R.validate([{"id": "x.y", "tier": "stable", "evidence": "a hunch",
                     "match": {"aggregation": "sum"}, "emit": {"template": "SUM({0})"}}])


def test_a_rule_may_not_both_translate_and_declare_untranslatable():
    with pytest.raises(R.RuleError, match="exactly one"):
        R.validate([{"id": "x.y", "tier": "stable", "evidence": "dax",
                     "match": {"language": "dax", "function": "F"},
                     "emit": {"template": "F({0})", "untranslatable": "no"}}])


# ------------------------------------------------------------------ the corpus gate
def test_the_corpus_passes_against_the_seeded_table(rules):
    cases = R.load_corpus(CORPUS)
    assert len(cases) >= 5, "an empty corpus gates nothing"
    assert R.run_corpus(cases, rules, B.compile_unit) == []


def test_the_corpus_catches_a_rule_that_changes_an_already_correct_statement(rules):
    """The failure that matters: a row added for widget 41 quietly rewrites twelve widgets
    that were already right — all still 'successful', all now different."""
    cases = R.load_corpus(CORPUS)
    sabotage = [r for r in rules.rows if r["id"] != "agg.sum"]
    sabotage.append({"id": "agg.sum", "tier": "provisional", "evidence": "schema",
                     "match": {"aggregation": "sum"}, "emit": {"template": "TOTAL({0})"}})
    broken = R.Rules({**rules.doc, "rules": sabotage})
    failures = R.run_corpus(cases, broken, B.compile_unit)
    assert failures, "the corpus must notice"
    assert any(f["why"] == "SQL changed" for f in failures)


# ------------------------------------------------------------------ the loop


def test_an_lod_is_read_wherever_the_formula_is_read(rules):
    """A FIXED expression after `//` comments, reached through another measure: read as a
    level of detail (never `unreadable ':'`), and the aggregate around it reads one value per
    channel, not one per row."""
    lod = ("// first month a vendor appears\n"
           "{ FIXED [channel] : MIN([units_sold]) }")
    r = B.compile_unit(_unit(measures=[{
        "name": "uses_lod", "aggregation": None, "formula_language": "tableau-calc",
        "formula": "SUM([first_month])"}]), rules, "duckdb", columns=COLS,
        measures={"first_month": lod})
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert "MIN(s.units_sold)" in r.sql and "GROUP BY t.channel" in r.sql
    assert "SUM(g.x1)" in r.sql


def test_a_rule_never_drops_an_argument(rules):
    """A template that places two arguments, given three, would compute something else and
    still run. Refused by name instead."""
    with pytest.raises(B.CompileError, match="silently dropped"):
        B._apply({"template": "COALESCE({0}, {1})"}, ["a", "b", "c"], "ifnull")
    assert B._apply({"template": "COALESCE({0}, {1})"}, ["a", "b"], "ifnull") == "COALESCE(a, b)"


Tests = pytest.cases(globals())
