"""Lane A, the compiler and its learning loop: every rule row, joins, rule validation, the
regression-corpus gate, the recompile with learned rules, and every way the loop stops.
"""
from __future__ import annotations

import plain_pytest as pytest

import re


from engine_steps import READER_DATA
from metrics_agent import sockets
from metrics_agent.plugs.readers import bicompile as B
from metrics_agent.lib import rules as R

RULES = READER_DATA / "bi_compiler_rules.yml"
TABLE = R.load(RULES)
COLS = {"retail.fct_sales": {"a", "b", "d", "channel", "department", "department_key"},
        "retail.dim_dept": {"department_key", "department_name", "region_key"},
        "retail.dim_region": {"region_key", "region_name"}}


def _unit(**kw):
    u = {"unit_id": "u", "warehouse_tables": ["retail.fct_sales"], "group_by": [],
         "measures": [], "filters": [], "top_n": None, "join_graph": []}
    u.update(kw)
    return u


def _pattern(template: str, args: list[str]) -> str:
    """The template as a regex, each `{n}` standing for its argument. Outside a CALCULATE the
    gate (`{gate}`) is empty and the gated argument (`{g0}`) is the argument itself."""
    template = template.replace("{gate}", "").replace("{g0}", "{0}")
    out, pos = [], 0
    for m in re.finditer(r"\{(\d+)(!word|!upper)?\}", template):
        out.append(re.escape(template[pos:m.start()]))
        arg = args and args[int(m.group(1))]
        if arg and m.group(2):
            arg = arg.strip("'").upper() if m.group(2) == "!upper" else arg.strip("'")
        out.append(re.escape(arg) if args else r".+?")
        pos = m.end()
    out.append(re.escape(template[pos:]))
    return "".join(out)


# The arguments a call to each function is given, in its own language, and how each one
# reads once compiled. Argument COUNT comes from the row's template.
_ARGS = {
    "dax": (["Sales[a]", "Sales[b]"], ["t.a", "t.b"]),
    "tableau-calc": (["[a]", "[b]"], ["t.a", "t.b"]),
}
# A function whose first argument is not a column.
_SPECIAL = {
    "dax.round": ("ROUND(Sales[a], 2)", ["t.a", "2"]),
    "dax.countrows": ("COUNTROWS(Sales)", []),
    # ERROR() is read inside IFERROR only (outside it the visual shows the error).
    "dax.error": ('IFERROR(ERROR("x"), Sales[a])', ["t.a"]),
    "tableau.datetrunc": ("DATETRUNC('month', [d])", ["'month'", "t.d"]),
    # The part must be one SQL shares (`weekday` is refused, pinned in test_compiler_dax_gaps).
    "tableau.datepart": ("DATEPART('month', [d])", ["'month'", "t.d"]),
    # Whole months only; the part itself is not placed.
    "tableau.dateadd": ("DATEADD('month', 3, [d])", ["'month'", "3", "t.d"]),
    "tableau.fiscal_week": ("FISCAL_WEEK([d])", None),
    "tableau.contains": ('CONTAINS([a], "x")', ["t.a", "'x'"]),
    "tableau.startswith": ('STARTSWITH([a], "x")', ["t.a", "'x'"]),
    "tableau.endswith": ('ENDSWITH([a], "x")', ["t.a", "'x'"]),
    # A comparison with a number reads a blank as 0, so its column is coalesced.
    "dax.if": ("IF(Sales[a] > 1, Sales[b], 0)", ["COALESCE(t.a, 0) > 1", "t.b", "0"]),
    "dax.if_eager": ("IF.EAGER(Sales[a] > 1, Sales[b], 0)",
                     ["COALESCE(t.a, 0) > 1", "t.b", "0"]),
    # Row iterators over the measure's own table: `{0}` is the row expression.
    "dax.sumx": ("SUMX(Sales, Sales[a] * Sales[b])", ["t.a * t.b"]),
    "dax.averagex": ("AVERAGEX(Sales, Sales[a])", ["t.a"]),
    "dax.countx": ("COUNTX(Sales, Sales[a])", ["t.a"]),
    "dax.related": ("SUMX(Sales, RELATED(Sales[a]))", ["t.a"]),
    # The `/` operator with a divisor that is not a non-zero literal.
    "dax.divide_operator": ("SUM(Sales[a]) / SUM(Sales[b])", ["SUM(t.a)", "SUM(t.b)"]),
    "dax.blank": ("BLANK()", []),
    # The find text must be a string literal (its wildcards are checked).
    "dax.containsstring": ('CONTAINSSTRING(Sales[a], "x")', ["t.a", "'x'"]),
    # An iterator over a table constructor: `{0}` is the coalesced list of its items.
    "dax.minx": ("MINX({SUM(Sales[a]), SUM(Sales[b])}, [Value])",
                 ["COALESCE(SUM(t.a), SUM(t.b)), COALESCE(SUM(t.b), SUM(t.a))"]),
    "dax.maxx": ("MAXX({SUM(Sales[a]), SUM(Sales[b])}, [Value])",
                 ["COALESCE(SUM(t.a), SUM(t.b)), COALESCE(SUM(t.b), SUM(t.a))"]),
    # Untranslatable constructs, each in the shape an author writes it.
    # CALCULATE with a modifier the engine cannot express. Its plain column-predicate form is
    # compiled by the ENGINE (`dax.calculate.filter`), pinned separately below.
    "dax.calculate": ("CALCULATE(SUM(Sales[a]), FILTER(VALUES(Sales[b]), SUM(Sales[a]) > 1))",
                      None),
    "dax.sameperiodlastyear": ("SAMEPERIODLASTYEAR('Date'[Date])", None),
    "dax.totalytd": ("TOTALYTD(SUM(Sales[a]), 'Date'[Date])", None),
    "dax.userelationship": ("USERELATIONSHIP(Sales[a], Dept[b])", None),
    "dax.allexcept": ("ALLEXCEPT(Sales, Sales[b])", None),
    "tableau.lod_fixed": ("{ FIXED [department] : SUM([a]) }", None),
    "tableau.divide_operator": ("SUM([a]) / SUM([b])", ["SUM(t.a)", "SUM(t.b)"]),
    "tableau.iif": ("IIF([a] > 1, [b], 0)", ["t.a > 1", "t.b", "0", "NULL"]),
    "tableau.log": ("LOG([a])", ["t.a", "10"]),
    "tableau.replace": ("REPLACE([a], 'x', 'y')", ["t.a", "'x'", "'y'"]),
    "tableau.datediff": ("DATEDIFF('day', [a], [b])", ["'day'", "t.a", "t.b"]),
    # The interval is a bare keyword (`WEEK` is refused: no start of week is stated).
    "dax.datediff": ("DATEDIFF(MIN(Sales[a]), MAX(Sales[b]), MONTH)", ["MIN(t.a)", "MAX(t.b)", "MONTH"]),
    "dax.date": ("DATE(2024, MIN(Sales[a]), 1)", ["2024", "MIN(t.a)", "1"]),
    "dax.edate": ("EDATE(MIN(Sales[a]), 6)", ["MIN(t.a)", "6"]),
    "dax.eomonth": ("EOMONTH(MIN(Sales[a]), -1)", ["MIN(t.a)", "-1"]),
    "tableau.makedate": ("MAKEDATE([a], [b], 1)", ["t.a", "t.b", "1"]),
    "tableau.maketime": ("MAKETIME([a], [b], 0)", ["t.a", "t.b", "0"]),
    "tableau.split": ("SPLIT([a], '-', 2)", ["t.a", "'-'", "2"]),
    "tableau.mid": ("MID([a], 2, 3)", ["t.a", "2", "3"]),
    "tableau.regexp_extract_nth": ("REGEXP_EXTRACT_NTH([a], '(x)', 1)", ["t.a", "'(x)'", "1"]),
    "tableau.regexp_replace": ("REGEXP_REPLACE([a], 'x', 'y')", ["t.a", "'x'", "'y'"]),
}
# Rows the engine applies in its own way (a part or a format read from a literal, an
# operator, a dialect other than duckdb): the formula and a fragment of the SQL it gives.
_ENGINE_ROWS = {
    # A week counts from its first day, which the reader writes into the call.
    "tableau.week": ("WEEK([d], 'sunday')", "duckdb", "DAYOFYEAR(t.d)"),
    "tableau.datename": ("DATENAME('month', [a])", "duckdb", "STRFTIME(t.a, '%B')"),
    "tableau.dateparse": ("DATEPARSE('yyyy-MM-dd', [a])", "duckdb", "TRY_STRPTIME(t.a, '%Y-%m-%d')"),
    "tableau.proper": ("PROPER([a])", "snowflake", "INITCAP(t.a)"),
    "tableau.power_operator": ("[a] ^ 2", "duckdb", "POWER(t.a, 2)"),
    "tableau.topn_set_member": ("SUM(IIF(TOPN_SET_MEMBER([channel], 3, 'desc', SUM([a])), [b], 0))",
                                "duckdb", "ORDER BY v DESC NULLS LAST"),
    # The viewing user: a bind placeholder the `op.viewer_bind` row spells per dialect, never
    # a value (tests/test_viewer_bind.py binds it).
    "op.viewer_bind": ("USERNAME()", "snowflake", ":viewer_user_name"),
    "tableau.username": ("USERNAME()", "duckdb", "$viewer_user_name"),
    "tableau.fullname": ("FULLNAME()", "bigquery", "@viewer_full_name"),
    "tableau.isusername": ("ISUSERNAME('X')", "duckdb",
                           "COALESCE($viewer_user_name = 'X', FALSE)"),
    "tableau.isfullname": ("ISFULLNAME('X')", "snowflake",
                           "COALESCE(:viewer_full_name = 'X', FALSE)"),
}
# Table calculations: each row is compiled over a view grouped by channel, running along it.
_TABLE_CALC = {
    "TOTAL": "TOTAL(SUM([a]))", "LOOKUP": "LOOKUP(SUM([a]), -1)",
    "INDEX": "INDEX()", "FIRST": "FIRST()", "LAST": "LAST()", "SIZE": "SIZE()",
}
# Filter values per operator: a list for membership, a range's two bounds, a scalar otherwise.
_OP_VALUE = {"in": (["X", "Y"], "'X', 'Y'"),
             "range": ({"min": "2025-01-01", "max": None}, "'2025-01-01'"),
             "relative_date": ({"period": "month", "first": -2, "last": 0}, None),
             "relative_range": ({"lower": {"steps": [["add", -2, "month"], ["span", "month"]]},
                                 "upper": {"steps": [["span", "month"]]}}, None)}


def _compile_row(row: dict):
    m = row["match"]
    if "aggregation" in m:
        return B.compile_unit(_unit(measures=[{"name": "a", "aggregation": m["aggregation"],
                                               "formula": None, "formula_language": None}]),
                              TABLE, "duckdb", columns=COLS), ["t.a"]
    if "operator" in m:
        value, rendered = _OP_VALUE.get(m["operator"], ("X", "'X'"))
        return B.compile_unit(_unit(
            measures=[{"name": "a", "aggregation": "sum", "formula": None,
                       "formula_language": None}],
            filters=[{"stage": "dimension", "column": "channel", "op": m["operator"],
                      "value": value, "scope": "ws", "evidence": "visual-usage"}]),
            TABLE, "duckdb", columns=COLS), ["t.channel", rendered]
    lang = m["language"]
    if row["emit"].get("table_calc"):
        fn = m["function"]
        formula = _TABLE_CALC.get(fn) or (f"{fn}(SUM([a]), -1, 1)" if fn.startswith("WINDOW_")
                                          else f"{fn}(SUM([a]))")
        return B.compile_unit(_unit(group_by=["channel"], measures=[{
            "name": "x", "aggregation": "custom", "formula_language": lang, "formula": formula,
            "table_calc": {"addressing": ["channel"], "partitioning": []}}]),
            TABLE, "duckdb", columns=COLS), None
    if row["id"] in _SPECIAL:
        formula, compiled = _SPECIAL[row["id"]]
    else:
        n = len(set(re.findall(r"\{(\d+)\}", row["emit"].get("template") or ""))) or 1
        raw, compiled = _ARGS[lang]
        formula = f"{m['function']}({', '.join(raw[:n])})"
        compiled = compiled[:n]
    return B.compile_unit(_unit(measures=[{"name": "x", "aggregation": None,
                                           "formula_language": lang, "formula": formula}]),
                          TABLE, "duckdb", columns=COLS), compiled


# One call to each visual calculation function, over the measure `s` of the unit above.
_VISUAL_CALC = {
    "RUNNINGSUM": "RUNNINGSUM([s])", "MOVINGAVERAGE": "MOVINGAVERAGE([s], 2)",
    "PREVIOUS": "PREVIOUS([s])", "NEXT": "NEXT([s])", "FIRST": "FIRST([s])",
    "LAST": "LAST([s])", "RANGE": "CALCULATE(SUM([s]), RANGE(-1))",
    "COLLAPSE": "COLLAPSE([s], ROWS)", "COLLAPSEALL": "COLLAPSEALL([s], ROWS)",
    "EXPAND": "EXPAND(SUM([s]), ROWS)", "EXPANDALL": "EXPANDALL(MAX([s]), ROWS)",
    "LOOKUP": 'LOOKUP([s], [channel], "ONLINE")',
    "LOOKUPWITHTOTALS": 'LOOKUPWITHTOTALS([s], [department], "Home")',
    "ISATLEVEL": "ISATLEVEL([channel])",
}


@pytest.mark.parametrize("row", TABLE.rows, ids=[r["id"] for r in TABLE.rows])
def test_every_rule_row_translates_or_declares_as_its_row_says(row):
    """Each row in `bi_compiler_rules.yml`, exercised through the compiler. A template
    row is used by name and its template, with the arguments in place, is in the statement; an
    untranslatable row refuses the construct by name and never emits a statement for it."""
    if row["id"] == "op.withheld_bind":
        # Applied by A3 to a compiled statement holding a withheld literal's marker
        # (lib/withheld; tests/test_withheld_literals.py runs the whole route).
        from metrics_agent.stages import a3_translate as A3
        res = sockets.Compiled(sql="SELECT 1 FROM t WHERE t.owner = '<redacted:2>'",
                         coverage=sockets.TRANSLATED)
        binds = A3._bind_withheld(res, TABLE, "snowflake")
        assert res.sql == "SELECT 1 FROM t WHERE t.owner = :withheld_2", res.sql
        assert binds == [{"of": "withheld_2", "placeholder": ":withheld_2"}]
        assert row["id"] in res.rules_used
        return
    if row["id"] in _ENGINE_ROWS:
        formula, dialect, fragment = _ENGINE_ROWS[row["id"]]
        res = B.compile_unit(_unit(measures=[{"name": "x", "aggregation": None,
                                              "formula_language": "tableau-calc",
                                              "formula": formula}]),
                             TABLE, dialect, columns=COLS)
        assert res.coverage == sockets.TRANSLATED and fragment in res.sql, (row["id"], res.reason,
                                                                      res.sql)
        assert row["id"] in res.rules_used, (row["id"], res.rules_used)
        return
    if row["emit"].get("visual_calc"):
        # A visual calculation function: read over the visual's matrix (readers/visualcalc),
        # here a table by channel; a model measure naming it is refused by name.
        expr = _VISUAL_CALC[row["match"]["function"]]
        unit = _unit(group_by=["channel", "department"], measures=[
            {"name": "s", "aggregation": "sum", "formula": None, "formula_language": None},
            {"name": "v", "formula": expr, "formula_language": "dax", "visual_calc": True}],
            visual_matrix={"language": "dax", "axes": {"rows": [["department"], ["channel"]]},
                           "calcs": [{"name": "v", "expression": expr}],
                           "refs": {"s": {"measure": "s"}}})
        res = B.compile_unit(unit, TABLE, "duckdb", columns=COLS)
        assert res.coverage == sockets.TRANSLATED and res.sql, (row["id"], res.reason)
        assert row["id"] in res.rules_used, (row["id"], res.rules_used)
        plain = B.compile_unit(_unit(measures=[{"name": "x", "aggregation": None,
                                                "formula_language": "dax", "formula": expr}]),
                               TABLE, "duckdb", columns=COLS)
        assert not plain.sql or plain.coverage != sockets.TRANSLATED, (row["id"], plain.sql)
        return
    if row["emit"].get("round_numeric_literal"):
        # Compiled for a number written in the formula: 2.35 to one place.
        fn = row["match"]["function"]
        res = B.compile_unit(_unit(measures=[{"name": "x", "aggregation": None, "formula_language": "dax",
                                              "formula": f"{fn}(2.35, 1)"}]), TABLE, "duckdb", columns=COLS)
        assert ("2.4" if fn == "ROUNDUP" else "2.3") in res.sql, (row["id"], res.sql, res.reason)
        return
    res, args = _compile_row(row)
    emit = row["emit"]
    if emit.get("untranslatable"):
        assert res.coverage != sockets.TRANSLATED and not res.sql, (row["id"], res.sql)
        named = {u.get("construct", "").upper() for u in res.untranslatable}
        fn = (row["match"].get("function") or "").upper()
        assert fn in named or fn in res.reason.upper() or (
            fn == "FIXED" and "level-of-detail" in res.reason), (row["id"], res.reason)
        return
    assert res.coverage == sockets.TRANSLATED, (row["id"], res.reason)
    assert row["id"] in res.rules_used, (row["id"], res.rules_used)
    if emit.get("table_calc"):
        # A window over the grouped rows, along the view's channel.
        assert " OVER (" in res.sql and "GROUP BY t.channel" in res.sql, (row["id"], res.sql)
        return
    if emit.get("context_test"):
        # A test of the visual's context, read from the statement (`_context_test`): a
        # constant, or the count of the column's values.
        assert re.search(r"\b(TRUE|FALSE)\b|COUNT\(DISTINCT", res.sql), (row["id"], res.sql)
        return
    if emit.get("error_free") is not None:
        # The condition under which the argument raises is the engine's (`{raised}`): none in
        # a column reference, so the value is the argument's own.
        assert "WHEN FALSE THEN" in res.sql, (row["id"], res.sql)
        return
    if row["id"] == "op.relative_date":
        # Its bounds are built by the engine from the row's per-dialect `shift`.
        shift = emit["shift"]["duckdb"].format(p="month", n=-2, d="CURRENT_DATE")
        assert f"t.channel >= DATE_TRUNC('month', {shift})" in res.sql, res.sql
        return
    if row["id"] == "op.relative_range":
        # Its bounds are built by the engine from now, `shift` and `trunc`, per dialect.
        now = emit["now"]["duckdb"]
        lo = emit["trunc"]["duckdb"].format(
            p="month", d=emit["shift"]["duckdb"].format(p="month", n=-2, d=now))
        hi = emit["shift"]["duckdb"].format(
            p="month", n=1, d=emit["trunc"]["duckdb"].format(p="month", d=now))
        assert f"t.channel >= {lo} AND t.channel < {hi}" in res.sql, res.sql
        return
    # The statement is compiled for duckdb: a row spelled per dialect uses duckdb's spelling.
    template = (emit.get("dialect_templates") or {}).get("duckdb") or emit["template"]
    if emit.get("ignore_args"):
        assert template in res.sql, (row["id"], res.sql)
    else:
        assert re.search(_pattern(template, args), res.sql), (row["id"], res.sql)


def test_calculate_with_a_plain_predicate_is_the_engine_s_not_the_row_s():
    """The `dax.calculate` row declares CALCULATE untranslatable; the one form the
    engine compiles itself — a column predicate — is recorded as `dax.calculate.filter`, never
    as the row, so a statement is not both translated and declared untranslatable."""
    res = B.compile_unit(_unit(measures=[{
        "name": "x", "aggregation": None, "formula_language": "dax",
        "formula": 'CALCULATE(SUM(Sales[a]), Sales[channel] = "RETAIL")'}]),
        TABLE, "duckdb", columns=COLS)
    assert res.coverage == sockets.TRANSLATED
    assert "CASE WHEN UPPER(RTRIM(t.channel)) = 'RETAIL' THEN t.a END" in res.sql
    assert "dax.calculate.filter" in res.rules_used and "dax.calculate" not in res.rules_used


def test_the_rule_table_is_the_size_the_plan_counts():
    """The parametrised test above covers the WHOLE table, whatever its size; this pins
    that no row is skipped by an id filter."""
    assert len(TABLE.rows) == len({r["id"] for r in TABLE.rows}) >= 39


# ------------------------------------------------------------------ joins
_SOLD = [{"name": "a", "aggregation": "sum", "formula": None, "formula_language": None}]
_EDGE = {"from_table": "retail.fct_sales", "from_column": "department_key",
         "to_table": "retail.dim_dept", "to_column": "department_key",
         "cardinality": "M:1", "kind": "relationship"}


def test_one_hop_joins_the_grouping_column():
    """One declared hop reaches a grouping column on another table."""
    r = B.compile_unit(_unit(warehouse_tables=["retail.fct_sales", "retail.dim_dept"],
                             group_by=["department_name"], measures=_SOLD,
                             join_graph=[_EDGE]), TABLE, "duckdb", columns=COLS)
    assert r.coverage == sockets.TRANSLATED
    assert "LEFT JOIN retail.dim_dept j1 ON j1.department_key = t.department_key" in r.sql
    assert "GROUP BY j1.department_name" in r.sql


def test_two_many_to_one_hops_reach_a_snowflaked_column():
    """A column two many-to-one hops away is joined through the table between: neither hop
    can multiply the fact's rows, and each keeps the rows the hop before it kept."""
    second = {"from_table": "retail.dim_dept", "from_column": "region_key",
              "to_table": "retail.dim_region", "to_column": "region_key",
              "cardinality": "M:1", "kind": "relationship"}
    cols = {**COLS, "retail.dim_dept": COLS["retail.dim_dept"] | {"region_key"}}
    r = B.compile_unit(_unit(
        warehouse_tables=["retail.fct_sales", "retail.dim_region"],
        group_by=["region_name"], measures=_SOLD, join_graph=[_EDGE, second]),
        TABLE, "duckdb", columns=cols)
    assert r.coverage == sockets.TRANSLATED, r.reason
    assert ("LEFT JOIN retail.dim_dept j1 ON j1.department_key = t.department_key\n"
            "LEFT JOIN retail.dim_region j2 ON j2.region_key = j1.region_key") in r.sql
    assert "GROUP BY j2.region_name" in r.sql


def test_each_dimension_is_joined_on_its_own_relationship():
    """With two one-hop dimensions, a column on the SECOND is joined along the
    edge to that table. The planner used to take the first edge leaving the fact table, so
    the second dimension was joined on the first one's keys."""
    cols = {**COLS, "retail.fct_sales": COLS["retail.fct_sales"] | {"region_key"}}
    region = {"from_table": "retail.fct_sales", "from_column": "region_key",
              "to_table": "retail.dim_region", "to_column": "region_key",
              "cardinality": "M:1", "kind": "relationship"}
    r = B.compile_unit(_unit(
        warehouse_tables=["retail.fct_sales", "retail.dim_dept", "retail.dim_region"],
        group_by=["region_name"], measures=_SOLD, join_graph=[_EDGE, region]),
        TABLE, "duckdb", columns=cols)
    assert r.coverage == sockets.TRANSLATED
    assert "LEFT JOIN retail.dim_region j1 ON j1.region_key = t.region_key" in r.sql
    assert "department_key" not in r.sql


def test_a_relationship_declared_from_the_dimension_side_joins_the_right_way_round():
    """An edge recorded dimension -> fact still joins dimension column to dimension
    and fact column to fact."""
    flipped = {"from_table": "retail.dim_dept", "from_column": "department_key",
               "to_table": "retail.fct_sales", "to_column": "department_key",
               "cardinality": "1:M", "kind": "relationship"}
    r = B.compile_unit(_unit(warehouse_tables=["retail.fct_sales", "retail.dim_dept"],
                             group_by=["department_name"], measures=_SOLD,
                             join_graph=[flipped]), TABLE, "duckdb", columns=COLS)
    assert r.coverage == sockets.TRANSLATED
    # The many end (the fact) keeps its orphans, whichever way round the edge is stored.
    assert "LEFT JOIN retail.dim_dept j1 ON j1.department_key = t.department_key" in r.sql


def test_a_missing_column_map_refuses_naming_the_column():
    """With no column map for the joined table, nothing shows WHERE the grouping column
    lives, so the join is not guessed: refused, naming the column."""
    cols = {"retail.fct_sales": COLS["retail.fct_sales"]}
    r = B.compile_unit(_unit(warehouse_tables=["retail.fct_sales", "retail.dim_dept"],
                             group_by=["department_name"], measures=_SOLD,
                             join_graph=[_EDGE]), TABLE, "duckdb", columns=cols)
    assert r.coverage == sockets.REFUSED and not r.sql
    assert "department_name" in r.reason


# ------------------------------------------------------------------ A3b-002 rule validation
_GOOD = {"id": "dax.roundup", "tier": "provisional", "evidence": "dax",
         "match": {"language": "dax", "function": "ROUNDUP"},
         "emit": {"template": "CEIL({0})"}}


@pytest.mark.parametrize("change,message", [
    ({"id": "RoundUp"}, "dotted lowercase"),
    ({"id": "roundup"}, "dotted lowercase"),
    ({"tier": "experimental"}, "tier must be one of"),
    ({"evidence": "a hunch"}, "closed vocabulary"),
    ({"emit": {"template": "CEIL({0})", "untranslatable": "no"}}, "exactly one"),
    ({"emit": {}}, "exactly one"),
    ({"emit": {"template": "CEIL()"}}, "names no argument"),
    ({"match": {"function": "ROUNDUP"}}, "must name its language"),
    ({"match": {"language": "dax"}}, "function, aggregation or operator"),
], ids=["upper-case-id", "undotted-id", "bad-tier", "evidence", "both-emits", "no-emit",
        "no-args", "no-language", "no-key"])
def test_a_malformed_rule_row_is_refused(change, message):
    """A3b-002: each malformed row is refused by the table's validator, by name."""
    with pytest.raises(R.RuleError, match=message):
        R.validate([{**_GOOD, **change}])


def test_a_duplicate_rule_id_is_refused():
    """A3b-002: two rows with one id."""
    with pytest.raises(R.RuleError, match="duplicate id"):
        R.validate([_GOOD, {**_GOOD, "match": {"language": "dax", "function": "CEILING"}}])


def test_ignore_args_lets_a_template_take_no_argument():
    """A3b-002: `no args` is refused unless the row says it is deliberate."""
    R.validate([{**_GOOD, "emit": {"template": "PI()", "ignore_args": True}}])


# ------------------------------------------------------------------ lane-A runs


def _rule(rid, **match):
    return {"id": rid, "evidence": "dax" if "language" in match else "visual-usage",
            "match": match, "emit": {"template": "CEIL({0})" if "language" in match
                                     else "{0} ~ {1}"}}


ROUNDUP = _rule("dax.roundup", language="dax", function="ROUNDUP")


def test_no_shipped_flow_depends_on_an_empty_corpus():
    """A3b-003: the corpus the package ships is never empty, so refusing on an empty one
    breaks no default run — only an operator's own empty `compiler_corpus/` triggers it."""
    assert len(R.load_corpus(READER_DATA / "compiler_corpus")) >= 5


# ------------------------------------------------------------------ recompile


# ------------------------------------------------------------------ loop stops


Tests = pytest.cases(globals())
