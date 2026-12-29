# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Atlan Pte. Ltd.
"""One measure to one statement, by the measure's form: plain, blended, detached, TREATAS, composite, member-grain, window and rank. Part of bicompile; see __init__.py."""
from __future__ import annotations

import contextvars
import re
from typing import Any
from metrics_agent.plugs.readers.numeric_sql import as_text, quotient
from metrics_agent.lib import declared as _declared
from metrics_agent.lib import slugs
from metrics_agent.sockets import PARTIAL, REFUSED, TRANSLATED, Compiled

from .common import (  # noqa: F401
    CompileError,
    Result,
    Text,
    capitals,
    _calls_table_calc,
)

# --------------------------------------------------------------------------- statements
def _literal(value: Any, dialect: str | None = None) -> str:
    """One scalar literal. A LIST is not a scalar and is never stringified here.

    `str(['AW25', 'SS25'])` yields `"['AW25', 'SS25']"`, which quotes into the single garbage
    literal `'[''AW25'', ''SS25'']'`. That SQL runs, matches nothing, and reports a number —
    the precise failure this layer exists to prevent, and one no syntax check would catch.
    """
    if value is None:
        return "NULL"
    if isinstance(value, (list, tuple, set)):
        raise CompileError("a multi-value filter is not a scalar literal")
    if isinstance(value, bool):
        if str(dialect or "").lower() in _NO_BOOLEAN:
            return "1" if value else "0"
        return "TRUE" if value else "FALSE"
    text = str(value)
    return text if _number_like(value) else _quote(text, dialect)


def _literal_list(values: Any, dialect: str | None = None) -> str:
    """The comma-separated body of an `IN (...)`. Order preserved, duplicates kept: the
    widget's own list is the evidence, not a set we tidied."""
    items = list(values) if isinstance(values, (list, tuple, set)) else [values]
    return ", ".join(_literal(v, dialect) for v in items)


# DAX functions that aggregate rows — the ones a CALCULATE filter gates. Language semantics,
# not a tunable: which functions aggregate is a fact about DAX.
_DAX_AGGREGATES = {"SUM", "AVERAGE", "MIN", "MAX", "COUNT", "COUNTA", "COUNTROWS",
                   "DISTINCTCOUNT", "DISTINCTCOUNTNOBLANK", "MEDIAN", "STDEV.P", "VAR.P",
                   "COUNTBLANK"}

_SIMPLE_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")


# The dialect of the statement being compiled, set by `compile_unit` for the whole compile:
# which character quotes a column name. Double quotes in the standard dialects (Snowflake,
# DuckDB, Postgres, Redshift); a backtick where a double quote is a string (Databricks and
# Spark by default, BigQuery, MySQL).
_DIALECT: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "bicompile_dialect", default=None)
_BACKTICK_DIALECTS = frozenset({"databricks", "spark", "spark2", "hive", "bigquery", "mysql"})


def _quoted(name: str) -> str:
    """`name` as a quoted identifier in the dialect being compiled (`_DIALECT`)."""
    if str(_DIALECT.get() or "").lower() in _BACKTICK_DIALECTS:
        return "`" + name.replace("`", "``") + "`"
    return '"' + name.replace('"', '""') + '"'


def _ident(name: str) -> str:
    """A column name as SQL text: bare when it is a plain LOWERCASE identifier, quoted in the
    dialect's way (`_quoted`, case-preserved) otherwise. `Account ID` and `Continuity %` are not legal bare
    identifiers; `Pod` is, but a bare name folds to POD, and a query that aliased the column
    as the quoted `"Pod"` has no column POD — so any uppercase letter means quote."""
    if _SIMPLE_IDENT.match(name) and name == name.lower():
        return name
    return _quoted(name)


def _legal(name: str) -> str:
    """A column name as written when it is a legal bare identifier, else quoted (`_quoted`).
    Unlike `_ident` it never quotes a bare name for its case (`ACCOUNT_ID` stays as written,
    folding as the warehouse folds it); it only quotes what cannot parse bare (`Close Date`,
    `ai maturity level`), which before was emitted as is and refused as unparseable SQL."""
    return name if _SIMPLE_IDENT.match(name) else _quoted(name)


# The unit being compiled's own aliases for measures whose names share one (`_unique_aliases`):
# set by `compile_unit` for the whole compile, nested statements included.
_ALIASES: contextvars.ContextVar[dict[str, str] | None] = contextvars.ContextVar(
    "bicompile_aliases", default=None)


def _measure_alias(name: str) -> str:
    """A measure's column alias: `slugs.column_alias` (a symbol kept as a word), unless the
    unit gives it one of its own (`_unique_aliases`)."""
    own = _ALIASES.get()
    if own and name in own:
        return own[name]
    return slugs.column_alias(name)


def _unique_aliases(unit: dict) -> dict[str, str]:
    """{measure name: alias} for the measures of `unit` whose names give the SAME column alias
    as an earlier measure's (`Cost $` and `Cost ($)` are both `cost_usd`): each later one is
    numbered (`cost_usd_2`), never an alias any measure of the unit has. Two columns of one
    name in one SELECT are rejected by the warehouse, or read as the wrong one by whatever
    reads the statement. Empty when every measure's alias is its own. A3 records the same map
    on the statement (`provenance.bi.column_aliases`), so `bi_tags` reads columns back by it."""
    return slugs.unique_column_aliases([m.get("name") for m in unit.get("measures") or []])


def _native_colmap(columns: dict) -> dict[str, str]:
    """A native-query table's columns, by lower-cased name: each model caption, and each of the
    query's own output columns under its own name.

    A2 names a column by its warehouse name once a Power Query rename is reversed (`tool_type`
    for the caption `Tool Type`). For a native-query table that name is the query's output
    column, so it must resolve as surely as the caption does. Where the two spellings
    collide, the caption wins."""
    colmap = {k.lower(): v for k, v in columns.items()}
    for v in columns.values():
        colmap.setdefault(str(v).lower(), v)
    return colmap


def _share_ratio(toks: list) -> tuple[list, list] | None:
    """(numerator, denominator) of a formula that is one ratio, `DIVIDE(x, y[, alt])` or
    `x / y` with no other operator at its top level, else None."""
    head, inner = _call_head(toks)
    if head == "DIVIDE":
        args = _split_top(inner)
        if len(args) not in (2, 3):
            return None
        return _strip_parens(args[0]), _strip_parens(args[1])
    depth, cut = 0, None
    for i, (k, v) in enumerate(toks):
        if k == "lparen":
            depth += 1
        elif k == "rparen":
            depth -= 1
        elif k == "op" and depth == 0:
            if v != "/" or cut is not None:
                return None
            cut = i
    if cut is None or cut == 0 or cut == len(toks) - 1:
        return None
    return _strip_parens(toks[:cut]), _strip_parens(toks[cut + 1:])


def _constant_share(m: dict, unit: dict, ctx: "_UnitContext", measures: dict[str, str] | None,
                    table_of: dict[str, str] | None) -> str | None:
    """Why a share of total is 1 on every row of this statement, else None.

    `DIVIDE(x, CALCULATE(x, REMOVEFILTERS('T'[c])))` (or `ALL`) is x over x with the filters
    on `c` removed from the denominator. On a statement that neither groups nor filters by
    `c` (or, for a whole table removed, by any column of `T`) there is no filter to remove:
    both sides are the same number and the ratio is 1 (or its alternate) on every row. That
    is not the measure the model defines, which means something only where `c` is in the
    context, so it is refused by name rather than published as a constant.

    The ratio is read after a formula that is only a measure reference is replaced by that
    measure, and in either spelling: `DIVIDE(x, y)` or `x / y`. The denominator's filter
    remover can be `REMOVEFILTERS`, `ALL` or `ALLSELECTED`: a statement without `c` has no
    selection on `c` either, so all three leave the same number."""
    if m.get("formula_language") != "dax" or not m.get("formula"):
        return None
    try:
        toks = _strip_parens(tokenize(m["formula"]))
    except CompileError:
        return None
    for _ in range(8):                      # `[Share]` -> the measure it names, a few deep
        if not (len(toks) == 1 and toks[0][0] == "col" and measures):
            break
        f = measures.get(_column_ref(toks[0][1]).lower())
        if not f:
            break
        try:
            toks = _strip_parens(tokenize(f))
        except CompileError:
            return None
    ratio = _share_ratio(toks)
    if not ratio:
        return None
    num, den = ratio
    dhead, dinner = _call_head(den)
    if dhead != "CALCULATE":
        return None
    dargs = _split_top(dinner)
    if len(dargs) < 2:
        return None

    def same(a: list, b: list) -> bool:
        def text(t: list) -> str:
            t = _strip_parens(t)
            if len(t) == 1 and t[0][0] == "col" and measures:
                f = measures.get(_column_ref(t[0][1]).lower())
                if f:
                    try:
                        t = _strip_parens(tokenize(f))
                    except CompileError:
                        pass
            return re.sub(r"\s+", "", _text_of(t)).lower()
        return text(a) == text(b)
    if not same(num, _strip_parens(dargs[0])):
        return None
    removed: list[tuple[str, str | None]] = []       # (model table, column or None)
    for f in dargs[1:]:
        fhead, finner = _call_head(_strip_parens(f))
        if fhead not in ("REMOVEFILTERS", "ALL", "ALLSELECTED") or not finner:
            return None
        for a in _split_top(finner):
            if len(a) != 1:
                return None
            k, v = a[0]
            if k in ("qualified", "quoted_qualified"):
                removed.append((str(_table_ref(v) or ""), _column_ref(v)))
            elif k == "str" and v[:1] == "'":
                removed.append((v[1:-1].replace("''", "'"), None))
            elif k == "func":
                removed.append((v, None))
            else:
                return None
    if not removed:
        return None
    cols = {str(c).lower() for c, _t, _k in ctx.groups} | {str(c).lower() for c, _t in
                                                           ctx.filters}
    cols |= {str(g).lower() for g in unit.get("group_by") or []}
    cols |= {str(f.get("column")).lower() for f in unit.get("filters") or [] if f.get("column")}
    tabs = {_bare(t) for _c, t, _k in ctx.groups if t} | {_bare(t) for _c, t in ctx.filters if t}
    tabs |= {_bare(t) for t in unit.get("group_by_tables") or [] if t}
    renames = ctx.renames or {}

    def in_context(table: str, col: str | None) -> bool:
        wh = _bare((table_of or {}).get(table.lower()) or table)
        if col is None:
            # Taking the filters off a table takes them off every table it reaches too: a
            # product's category, where the categories are a table of their own.
            return bool(ctx.expanded(wh) & tabs) or table.lower() in tabs
        c = col.lower()
        return c in cols or str(renames.get((wh, c), c)).lower() in cols
    if any(in_context(t, c) for t, c in removed):
        return None
    what = ", ".join(f"'{t}'[{c}]" if c else f"'{t}'" for t, c in removed)
    return (f"a share of total whose denominator removes the filters on {what}, which this "
            f"statement neither groups nor filters by: the ratio is the same number over "
            f"itself, 1 on every row; it has a meaning only where {what} is in the context")


_COHORT_NEW = """VAR cutoff = MIN(Calendar[day])
VAR members = FILTER(VALUES(Fact[member]), NOT ISBLANK(Fact[member]))
RETURN COUNTROWS(FILTER(members, [earliest] >= cutoff))"""
_COHORT_FIRST = "CALCULATE(MIN(Fact[observed]), ALLEXCEPT(Fact, Fact[member]))"
_COHORT_ACTIVE = "DISTINCTCOUNTNOBLANK(Fact[member])"


def _cohort_bindings(pattern, formula):
    """Bind identifiers positionally, requiring repeated identifiers to match."""
    expected, actual = tokenize(pattern), tokenize(formula)
    if len(expected) != len(actual):
        return None
    slots = {}
    for (p, v), (k, s) in zip(expected, actual):
        if p == "qualified" and k in ("qualified", "quoted_qualified"):
            pairs = [(_table_ref(v), _table_ref(s)), (_column_ref(v), _column_ref(s))]
        elif p == k == "col":
            pairs = [(_column_ref(v), _column_ref(s))]
        elif v.lower() in ("cutoff", "members") and k == "func":
            pairs = [(v, s)]
        elif v.lower() == "fact" and k in ("func", "str"):
            pairs = [(v, s.strip("'").replace("''", "'"))]
        elif p == k and v.casefold() == s.casefold():
            continue
        else:
            return None
        for key, value in pairs:
            if slots.setdefault(key.lower(), value.lower()) != value.lower():
                return None
    return slots


def _cohort_shape(formula, measures, depth=0):
    if depth > 4:
        return None
    fresh = _cohort_bindings(_COHORT_NEW, formula)
    if fresh and fresh["cutoff"] != fresh["members"]:
        first = _cohort_bindings(_COHORT_FIRST, measures.get(fresh["earliest"], ""))
        if first and all(first[k] == fresh[k] for k in ("fact", "member")):
            return "fresh", fresh | first
    active = _cohort_bindings(_COHORT_ACTIVE, formula)
    if active:
        return "active", active
    for pattern, a, b, result in [("[a]-[b]", "active", "fresh", "returning"),
                                  ("DIVIDE([a],[b])", "returning", "active", "share")]:
        refs = _cohort_bindings(pattern, formula)
        if refs:
            left = _cohort_shape(measures.get(refs["a"], ""), measures, depth + 1)
            right = _cohort_shape(measures.get(refs["b"], ""), measures, depth + 1)
            if left and right and (left[0], right[0]) == (a, b):
                if all(left[1][k] == right[1][k] for k in left[1].keys() & right[1].keys()):
                    return result, left[1] | right[1]
    return None


def _first_activity(unit, dialect, measures, table_of, graph, columns, renames, types,
                   text_key, ident, alias):
    """The visible calendar defines the boundary independently of the current fact slice.
    The member's minimum date uses *all* fact rows, including other dates and surfaces."""
    ms = unit.get("measures") or []
    if not any("ALLEXCEPT" in (f or "").upper() for f in (measures or {}).values()):
        return None
    if (unit.get("blank_rows") not in (None, "hidden") or dialect not in ("snowflake", "duckdb") or text_key is not True or not measures
            or len(graph or []) != 1 or len(unit.get("warehouse_tables") or []) != 2
            or any(unit.get(k) for k in ("sort","top_n","native_source","member_labels",
                                         "visual_matrix","parameters"))
            or not ms or any(m.get("formula_language") != "dax" or m.get("hidden")
                             or m.get("table_calc") for m in ms)):
        return None
    try:
        outputs = [_cohort_shape(m.get("formula") or "", measures) for m in ms]
    except CompileError:
        return None
    if not all(outputs) or all(k == "active" for k, _ in outputs):
        return None
    bindings = {}
    for _, mapping in outputs:
        for key, value in mapping.items():
            if bindings.setdefault(key,value) != value:
                return None
    fact = table_of.get(bindings["fact"])
    cal = table_of.get(bindings["calendar"])
    edge = graph[0]
    if (not fact or not cal or fact == cal or set(unit["warehouse_tables"]) != {fact,cal}
            or edge.get("from_table") != fact or edge.get("to_table") != cal
            or edge.get("cardinality") != "M:1" or edge.get("cross_filter") != "single"
            or not edge.get("is_active") or edge.get("kind") != "relationship"):
        return None

    def physical(table, binding):
        name = bindings[binding]
        return (renames or {}).get((table.rsplit(".",1)[-1],name),name)

    member, day, lookup = physical(fact,"member"),physical(fact,"observed"),physical(cal,"day")
    if (day != edge["from_column"] or lookup != edge["to_column"]
            or (types or {}).get((fact,member),"").lower() not in ("string","text")
            or any((types or {}).get((t,c),"").lower() not in ("date","datetime")
                   for t,c in [(fact,day),(cal,lookup)])):
        return None
    def key(value):
        return f"UPPER(RTRIM({value}))"
    predicates = {fact: [], cal: []}
    for f in unit.get("filters") or []:
        table, col = f.get("table"), f.get("column")
        vals = f.get("value")
        vals = vals if isinstance(vals,list) else [vals]
        if (table not in predicates or col not in columns.get(table,set()) or
                (types or {}).get((table,col),"").lower() not in ("string","text")
                or f.get("op") not in ("eq","in") or f.get("negated") or f.get("value_kind")
                or f.get("stage") != "dimension" or not vals
                or any(not isinstance(v,str) or not v.rstrip() for v in vals)):
            return None
        literals = ", ".join(key(_quote(v,dialect)) for v in vals)
        side = "f" if table == fact else "c"
        predicates[table].append(f"{key(side+'.'+ident(col))} IN ({literals})")
    # A nonblank calendar selection excludes its unknown relationship member.
    if not predicates[cal]:
        return None
    groups = unit.get("group_by") or []
    owners = unit.get("group_by_tables") or []
    if len(owners) != len(groups) or len(groups)>1:
        return None
    label = group = ""
    if groups:
        col,table = groups[0],owners[0]
        if table not in predicates or col not in columns.get(table,set()) or types.get((table,col),"").lower() not in ("string","text"):
            return None
        label = ("c." if table==cal else "f.") + ident(col)
        group = key(label)
    period = f"PARTITION BY {group}" if groups and owners[0]==cal else ""
    cal_where = " AND ".join(predicates[cal])
    member_key = key("f."+ident(member))
    fact_where = " AND ".join([f"f.{ident(member)} IS NOT NULL", *predicates[fact]])
    group_select = f"MIN(RTRIM({label})) AS display_value, " if groups else ""
    group_clause = f" GROUP BY {group}" if groups else ""
    active = f"NULLIF(COUNT(DISTINCT {member_key}),0)"
    fresh = f"NULLIF(COUNT(DISTINCT CASE WHEN h.first_date >= c.window_start THEN {member_key} END),0)"
    # The boundary alias must be distinct from the physical calendar columns.
    if "window_start" in columns.get(cal, set()):
        return None
    calendar = (f"SELECT c.*, MIN(c.{ident(lookup)}) OVER ({period}) AS window_start "
                f"FROM {cal} c WHERE {cal_where}")
    history = (f"SELECT {member_key} AS member_id, MIN(f.{ident(day)}) AS first_date "
               f"FROM {fact} f GROUP BY {member_key}")
    fact_day = f"f.{ident(day)}"
    if edge.get("date_part_only"):
        fact_day = _join_day(fact_day, dialect)
    counts = (f"SELECT {group_select}{active} AS n_active, {fresh} AS n_fresh "
              f"FROM {fact} f JOIN (\n{calendar}\n) c ON c.{ident(lookup)} = {fact_day} "
              f"JOIN (\n{history}\n) h ON h.member_id = {member_key} WHERE {fact_where}{group_clause}")
    returning = "(n_active - COALESCE(n_fresh,0))"
    expr = {"active":"n_active","fresh":"n_fresh","returning":returning,
            "share":"(" + quotient(returning, "NULLIF(n_active,0)", dialect, scaled=True) + ")"}
    visible = [expr[shape] for shape,_ in outputs]
    select = ([f"display_value AS {ident(groups[0])}"] if groups else [])
    select += [f"{value} AS {alias(m['name'])}" for m,value in zip(ms,visible)]
    sql = "SELECT " + ", ".join(select) + " FROM (\n" + counts + "\n) counts"
    if groups:
        sql += " WHERE "+" OR ".join(f"{v} IS NOT NULL" for v in visible)
    return Result(sql=sql,coverage="translated")


_LEADING_KEY_DAX = """
VAR pick = SELECTEDVALUE(Picker[choice])
VAR rows = FILTER(Fact, predicate)
VAR ok = NOT ISBLANK(pick) && CONTAINS(rows, Fact[ident], pick)
VAR leader = TOPN(1, rows, Fact[score], DESC, Fact[ident], ASC)
RETURN IF(ok, pick, MAXX(leader, Fact[ident]))
"""
_LEADING_LOOKUP_DAX = """
VAR k = [reference] RETURN IF(NOT ISBLANK(k),
CALCULATE(SELECTEDVALUE(Fact[attribute]), REMOVEFILTERS(Fact), Fact[ident] = k))
"""
_LEADING_VARS = {"pick", "rows", "ok", "leader", "k"}
_LEADING_TABLES = {"fact", "picker"}


def _match_leading_dax(pattern, tokens):
    """Unify named roles, columns and variables against a complete token sequence."""
    wanted = tokenize(pattern)
    if len(wanted) != len(tokens):
        return None
    bindings = {}

    def bind(slot, value):
        return bindings.setdefault(slot, value.lower()) == value.lower()

    for (sk, sv), (kind, val) in zip(wanted, tokens):
        slot = sv.lower()
        if sk == "qualified":
            if kind not in ("qualified", "quoted_qualified") or not (
                    bind(_table_ref(sv).lower(), _table_ref(val))
                    and bind(_column_ref(sv).lower(), _column_ref(val))):
                return None
        elif sk == "col":
            if kind != "col" or not bind(_column_ref(sv), _column_ref(val)):
                return None
        elif slot in _LEADING_VARS:
            if kind != "func" or not bind(slot, val):
                return None
        elif slot in _LEADING_TABLES:
            if kind == "str" and val.startswith("'"):
                val = val[1:-1].replace("''", "'")
            elif kind != "func":
                return None
            if not bind(slot, val):
                return None
        elif kind != sk or val.lower() != slot:
            return None
    variables = [v for k, v in bindings.items() if k in _LEADING_VARS]
    return bindings if len(set(variables)) == len(variables) else None


def _leading_key(tokens):
    for i, (kind, word) in enumerate(tokens[:-1]):
        if (kind, word.upper()) != ("func", "FILTER") or tokens[i + 1][0] != "lparen":
            continue
        end, args = _call_args(tokens, i + 1)
        if end is None or len(args) != 2 or len(args[0]) != 1:
            return None
        shape = tokens[:i + 2] + args[0] + [("comma", ","), ("func", "predicate")] + tokens[end:]
        bound = _match_leading_dax(_LEADING_KEY_DAX, shape)
        if bound:
            return bound, args[1]
    return None


def _selected_column(column, compare):
    """SELECTEDVALUE with its default BLANK, including a BLANK mixed with other values."""
    return (f"CASE WHEN COUNT(DISTINCT {compare}) = 1 AND COUNT({column}) = COUNT(*) "
            f"THEN MIN({column}) END")


def _selected_native(ctx, role, column, dialect):
    src = ctx.isolated_native.get(role)
    if not src or column not in src["columns"] or not ctx.is_text(role, column) or src.get("direct"):
        raise CompileError("SELECTEDVALUE needs the isolated import role and its text column")
    val = "p." + _ident(src["columns"][column])
    key = _Parser._text_key(val)
    where = []
    for f in ctx.disconnected_filters:
        if str(f.get("table") or "").lower() != role:
            continue
        if (str(f.get("column") or "").lower() != column or f.get("op") not in ("eq", "in")
                or f.get("stage") != "dimension" or f.get("negated") or f.get("value_kind")):
            raise CompileError("unsupported filter on the disconnected SELECTEDVALUE source")
        values = f.get("value")
        if not isinstance(values, list):
            values = [values]
        if not values or any(not isinstance(v, str) or not v for v in values):
            raise CompileError("disconnected selector needs nonempty text members")
        literals = ", ".join(_quote(capitals(v, dialect), dialect) for v in values)
        where.append(f"{key} IN ({literals})")
    predicate = "\nWHERE " + " AND ".join(where) if where else ""
    source = src["sql"].strip().rstrip(";")
    return f"SELECT {_selected_column(val, key)} AS picked\nFROM (\n{source}\n) p{predicate}"


def _compile_leading_rows(unit, rules, dialect, measures, types, text_key):
    """Recognize the key and exact lookup wrapper; other measures retain their normal path."""
    if (dialect not in ("snowflake", "duckdb") or not text_key or not unit.get("_isolated_native")
            or any(unit.get(k) for k in ("filters", "sort", "top_n", "parameters", "member_labels",
                                         "visual_matrix", "join_graph"))
            or any(m.get("hidden") or m.get("table_calc") or m.get("formula_language") != "dax"
                   for m in unit["measures"])):
        return None
    try:
        return _leading_statement(unit, rules, dialect, measures or {}, types or {})
    except CompileError:
        # The ordinary path still reports exactly which measures have no supported rule.
        return None


def _leading_statement(unit, rules, dialect, measures, types):
    home = unit["native_source"]["logical"].lower()
    fields = {k.lower(): v for k, v in unit["native_source"]["columns"].items()}
    ctx = _UnitContext(home)
    ctx.types = types
    ctx.text_key = True
    ctx.isolated_native = unit["_isolated_native"]
    ctx.disconnected_filters = unit.get("disconnected_filters") or []
    feature = None
    outputs = []
    for measure in unit["measures"]:
        tokens = tokenize(measure.get("formula") or "")
        lookup = _match_leading_dax(_LEADING_LOOKUP_DAX, tokens)
        parsed = _leading_key(tokenize(measures.get(lookup["reference"], ""))) if lookup else _leading_key(tokens)
        if parsed:
            spec, predicate = parsed
            if feature and feature != parsed:
                return None
            feature = parsed
            if spec["fact"] != home or spec["picker"] == home:
                return None
            if lookup and (lookup["fact"] != home or lookup["ident"] != spec["ident"]):
                return None
            outputs.append(("attr", lookup["attribute"]) if lookup else ("id", None))
        else:
            outputs.append(("count", tokens))
    if not feature:
        return None
    spec, predicate = feature
    # Only comparison predicates on this fact. An explicit positive score ensures DAX's
    # ordering of numeric BLANK amongst negative numbers never needs to be inferred.
    for kind, value in predicate:
        if kind in ("qualified", "quoted_qualified"):
            if _table_ref(value).lower() != home or _column_ref(value).lower() not in fields:
                return None
        elif kind == "func" and value.upper() != "IN":
            return None
        elif kind not in ("func", "op", "num", "str", "brace", "comma"):
            return None
        elif kind == "op" and value not in ("&&", ">", ">=", "<", "<=", "=", "==", "<>"):
            return None
    conjunctions = [[]]
    for token in predicate:
        if token == ("op", "&&"):
            conjunctions.append([])
        else:
            conjunctions[-1].append(token)
    if not any(len(c) == 3 and c[0][0] in ("qualified", "quoted_qualified")
               and _column_ref(c[0][1]).lower() == spec["score"]
               and c[1:] == [("op", ">"), ("num", "0")] for c in conjunctions):
        return None
    if (spec["ident"] not in fields or spec["score"] not in fields or not ctx.is_text(home, spec["ident"])
            or types.get((home, spec["score"]), "").lower() not in
            {"double", "decimal", "int64", "integer", "currency", "number", "single"}):
        return None
    parser = _Parser([], rules, "dax", "t", dialect, colmap=fields)
    parser.ctx = ctx
    eligible = parser._row_predicate(predicate)
    picked = _selected_native(ctx, spec["picker"], spec["choice"], dialect)
    fold = _Parser._text_key
    key = "t." + _ident(fields[spec["ident"]])
    rank = "t." + _ident(fields[spec["score"]])
    nomination = f"p.picked IS NOT NULL AND {fold(key)} = {fold('p.picked')}"
    groups = [g.lower() for g in unit.get("group_by") or []]
    if any(g not in fields or (home, g) not in types for g in groups):
        return None
    gp = [f"t.{_ident(fields[g])}" for g in groups]
    normalized = [fold(v) if ctx.is_text(home, g) else v for g, v in zip(groups, gp)]
    partition = ("PARTITION BY " + ", ".join(normalized) + " ") if groups else ""
    order = (f"CASE WHEN {eligible} THEN 0 ELSE 1 END, CASE WHEN {nomination} THEN 0 ELSE 1 END, "
             f"{rank} DESC NULLS LAST, {fold(key)} ASC NULLS FIRST, {key} ASC NULLS FIRST")
    source = unit["native_source"]["sql"].strip().rstrip(";")
    # The native SQL may itself reference an unqualified table or CTE. Never shadow it.
    if re.search(r"\b(fact_rows|selection|ranked|winners|attributes)\b", source + "\n" + picked, re.I):
        return None
    ctes = [f"fact_rows AS (\n{source}\n)", f"selection AS (\n{picked}\n)"]
    dims = [f"{v} AS g{i}, {n} AS k{i}" for i, (v, n) in enumerate(zip(gp, normalized))]
    dims += [f"{eligible} AS eligible", f"CASE WHEN {nomination} THEN p.picked ELSE {key} END AS ident",
             f"ROW_NUMBER() OVER ({partition}ORDER BY {order}) AS pos"]
    ctes.append("ranked AS (\nSELECT " + ", ".join(dims) + "\nFROM fact_rows t CROSS JOIN selection p\n)")
    aggregates = [f"MIN(g{i}) AS g{i}" for i in range(len(groups))]
    aggregates += ["MAX(CASE WHEN pos = 1 AND eligible THEN ident END) AS winner",
                   "NULLIF(COUNT(*), 0) AS population",
                   "NULLIF(COUNT(CASE WHEN eligible THEN 1 END), 0) AS qualifying"]
    group_by = (" GROUP BY " + ", ".join(f"k{i}" for i in range(len(groups)))) if groups else ""
    ctes.append("winners AS (\nSELECT " + ", ".join(aggregates) + "\nFROM ranked" + group_by + "\n)")
    select = [f"w.g{i} AS {_ident(fields[g])}" for i, g in enumerate(groups)]
    visible, attrs = [], []
    for m, (kind, arg) in zip(unit["measures"], outputs):
        if kind == "attr":
            if arg not in fields or (home, arg) not in types:
                return None
            val = "t." + _ident(fields[arg])
            col = f"a{len(attrs)}"
            attrs.append(_selected_column(val, fold(val) if ctx.is_text(home, arg) else val) + f" AS {col}")
            out = "a." + col
        elif kind == "id":
            out = "w.winner"
        else:
            plain = _match_leading_dax("COUNTROWS(Fact)", arg)
            if plain and plain["fact"] == home:
                out = "w.population"
            elif (len(arg) >= 4 and arg[0][1].upper() == "COUNTROWS"
                  and arg[1][0] == "lparen" and arg[-1][0] == "rparen"):
                inner = arg[2:-1]
                if len(inner) < 5 or inner[0][1].upper() != "FILTER" or inner[1][0] != "lparen":
                    return None
                end, parts = _call_args(inner, 1)
                if (end != len(inner) - 1 or len(parts) != 2
                        or _match_leading_dax("Fact", parts[0]) != {"fact": home} or parts[1] != predicate):
                    return None
                out = "w.qualifying"
            else:
                return None
        visible.append(out)
        select.append(f"{out} AS {_measure_alias(m['name'])}")
    join = ""
    if attrs:
        # REMOVEFILTERS reads *all* fact rows for the identity, even ones in other groups.
        # The DAX = filter treats BLANK as the empty text. A BLANK winner skips the lookup.
        lk = f"COALESCE({fold(key)}, '')"
        ctes.append("attributes AS (\nSELECT " + lk + " AS ident, " + ", ".join(attrs)
                    + "\nFROM fact_rows t GROUP BY " + lk + "\n)")
        join = f" LEFT JOIN attributes a ON {fold('w.winner')} = a.ident"
    where = ""
    if groups and unit.get("blank_rows") == "hidden":
        where = "\nWHERE " + " OR ".join(v + " IS NOT NULL" for v in visible)
    sql = "WITH " + ",\n".join(ctes) + "\nSELECT " + ", ".join(select) + "\nFROM winners w" + join + where
    return Result(sql=sql, coverage="translated", rules_used=["engine.dax_selected_or_leading", *parser.used])


def _compile_unit(unit: dict, rules, dialect: str, *, alias: str = "t",
                 columns: dict[str, set[str]] | None = None,
                 measures: dict[str, str] | None = None,
                 table_of: dict[str, str] | None = None,
                 logical: dict[str, str] | None = None,
                 model: "_declared.Model | None" = None,
                 model_graph: list[dict] | None = None,
                 types: dict[tuple[str, str], str] | None = None,
                 row_formulas: set[str] | None = None, text_key: bool | str = False,
                 renames: dict[tuple[str, str], str] | None = None,
                 tableau=None) -> Result:
    """One question unit -> one statement, or a named reason why not.

    `table_sql` is each table the reader gave a statement of its own (`source_lineage.
    statement`: the rows the BI tool's query steps leave), by its name: the statement reads it
    as that statement wherever it reads the table, joins included. `renames` maps (warehouse
    table, bare, lower; model column, lower) to the column the table reads, where a formula
    names a column by another name than the table's.

    `model_graph` is every relationship of the model, on warehouse tables: a measure may read
    a column of a table the unit itself does not (a CALCULATE filter on a dimension), and the
    unit's own graph holds only the edges its grouping and filters need. `types` is each
    column's data type by (model table, column), lower; `row_formulas` the keys of `measures`
    that are calculated columns (row expressions) rather than measures. `text_key`: the model
    compares text without case and without a column's trailing spaces, so a filter on text
    values does too.

    `columns` is the resolved warehouse schema per table, which the join planner needs to know
    WHERE a grouping column lives. Passed in rather than read off the unit because a
    regression case must be able to pin it: a case whose join plan depends on a schema it does
    not carry would pass or fail for reasons invisible in the case file.

    `table_of` maps a model table name (lower) to the warehouse table it reads. With it, a
    measure that references a column of a DIFFERENT warehouse table is refused rather than
    bound to this statement's alias; without it, behaviour is unchanged.

    `model` is the BI model a `formula_language: sql` measure is placed in (lib/declared): its
    roles, the names its formulas use and its relationships. A regression case states the
    same as `logical` (role -> warehouse table) beside the unit's join graph. No other
    language reads either.
    """
    columns = {k: {c.lower() for c in v} for k, v in (columns or {}).items()}
    if table_of:
        # An edge end the unit does not read keeps the model's table name (A2 rewrites only
        # what the unit reads), while a formula's table resolves through `table_of`: matched
        # on the bare name, `Date` never met `d_date_vw` and a prior-year lookup through the
        # date table found no key. Both ends are named as the warehouse reads them.
        unit = {**unit, "join_graph": _physical_edges(unit.get("join_graph") or [], table_of)}
        if model_graph is not None:
            model_graph = _physical_edges(model_graph, table_of)
    if renames:
        # A relationship names its columns as the model shows them; the statement joins on
        # the columns the tables read. A table whose model column differs from what it reads
        # (a calculated table's `Online Flag`, read from its statement as `Online_Flag`)
        # joined as `j1.Online Flag = t.Online_Flag`, which does not parse.
        unit = {**unit, "join_graph": _renamed_edges(unit.get("join_graph") or [], renames)}
        if model_graph is not None:
            model_graph = _renamed_edges(model_graph, renames)
    # `text_key="source"`: the unit's rows are read from the source on every query
    # (DirectQuery), which compares and groups text itself; nothing is folded, not even a
    # DAX filter's literal.
    text_key_in = text_key
    source_compared = text_key == "source"
    text_key = bool(text_key) and not source_compared
    res = Result()
    tables = unit.get("warehouse_tables") or []
    if not tables:
        res.reason = "no warehouse table resolved for this unit"
        return res
    if tableau and not unit.get("native_source"):
        from .tableau_rows import compile_tableau_rows  # noqa: PLC0415

        def leaf(sub, cols, graph):
            translated = {m["name"].lower(): m["formula"] for m in sub["measures"] if m.get("formula")}
            return _compile_unit(sub, rules, dialect, alias=alias, columns=cols,
                                 measures={**(measures or {}), **translated},
                                 table_of=table_of, types=types, renames=renames, model_graph=graph)

        result = compile_tableau_rows(unit, rules, dialect, tableau, columns, measures or {},
                                      model_graph if model_graph is not None else unit.get("join_graph") or [], leaf)
        if result is not None:
            return result
    # A2 orders warehouse_tables measure-home first, so [0] is the fact table the aggregates
    # actually read. Sorting alphabetically here would pick a dimension table and compute the
    # measure against the wrong grain.
    source = tables[0]
    cohort = _first_activity(unit, dialect, measures, table_of or {}, model_graph, columns,
                            renames, types, text_key_in, _ident, _measure_alias)
    if cohort is not None:
        return cohort

    # -- a NATIVE-QUERY table is the query's RESULT SET, not the physical table in its FROM.
    # Its columns are the query's own output (often derived: `period`, `weeks`, a CASE tier),
    # and several logical tables can read the same physical object through different
    # queries. Compiling against the physical table can reference columns it does not have.
    # The statement reads the query itself as a derived table, and every column is
    # the query's output column rather than the model caption.
    native = unit.get("native_source") or None
    # The language a calculated field this unit names as a column, a filter or its sort is
    # written in, when the reader says the unit may name one. Decided from the data the
    # reader wrote, never from which tool the unit came from.
    calc_language = unit.get("expression_language") or None
    colmap = None
    reached_blank = False
    def again(u: dict) -> Result:
        return _compile_unit(u, rules, dialect, alias=alias, columns=columns,
                             measures=measures, table_of=table_of, logical=logical,
                             model=model, model_graph=model_graph, types=types,
                             row_formulas=row_formulas, text_key=text_key_in,
                             renames=renames)

    if native:
        colmap = _native_colmap(native.get("columns") or {})
        # A calc used as a grouping column is compiled from its formula over the query's
        # columns, so it is not "missing" from the query.
        missing = [g for g in unit.get("group_by", []) if g.lower() not in colmap
                   and not (calc_language and g.lower() in (measures or {}))]
        if missing:
            res.reason = (f"grouping column(s) {sorted(missing)} are not columns of the native "
                          f"query behind {native.get('logical')!r}, and a join across two "
                          f"native queries is not planned")
            return res
        featured = _compile_leading_rows(unit, rules, dialect, measures, types, text_key)
        if featured is not None:
            return featured
        # A window over a single native projection reads its own members and values
        # through that same projection. Never plan members of a second table against it.
        if (not unit.get("top_n") and measures and table_of
                and len(table_of) == 1 and str(native.get("logical") or "").lower() in table_of
                and not unit.get("join_graph") and len(tables) == 1):
            rows = set(row_formulas or ())
            done = _composite_statement(unit, measures, table_of, [], rows, again, rules, dialect, types=types,
                                        windows_only=True)
            if done is not None:
                return done
            windows = []
            rest = []
            for m in unit.get("measures") or []:
                w = (_window_form(m.get("formula") or "", measures, table_of, rows)
                     if m.get("formula_language") == "dax" else None)
                if w and w["fn"] in ("OFFSET", "INDEX", "WINDOW"):
                    windows.append((dict(unit, measures=[m]),
                                    _window_statement(unit, m, w, rules, dialect, again, measures, renames)))
                else:
                    rest.append(m)
            if windows:
                if rest:
                    other = dict(unit, measures=rest)
                    windows.append((other, again(other)))
                return _joined_statements(unit, windows, rules, dialect)
        source = "(\n" + native["sql"].strip().rstrip(";") + "\n)"
        joins, plan = [], _JoinPlan(alias)
        graph, userel = [], set()
    else:
        # -- a BLEND: measures or filters of a table only a `blend` edge reaches are a
        # statement of their own, aggregated over the links the view groups by and joined to
        # the rows of the rest of the unit after aggregation.
        blended = _blend_parts(unit, source, columns)
        if blended is not None:
            return _blend_statement(unit, blended, again, rules, dialect)
        # -- joins: a grouping column that does not live on the source needs one, and the
        # unit's join_graph is the evidence for it. Refusing outright (as the old draft did)
        # was correct only while that evidence did not reach here.
        # MEASURES THAT ITERATE MEMBERS (a table's rows, a column's values) and evaluate an
        # expression over other rows per member: each is a statement at the members' grain,
        # aggregated again, joined to the rest on the visual's rows.
        grains, ranks, treatas, sets, bounds = {}, {}, {}, {}, {}
        if measures and table_of and not unit.get("top_n"):
            # A member iterator that would be read wrongly is refused by name, for the
            # measure it is in (`_member_grain` raises it).
            for m in unit.get("measures") or []:
                if m.get("formula_language") == "dax" and m.get("formula"):
                    try:
                        _statement_form(m["formula"], measures, table_of,
                                        list(model_graph or [])
                                        + list(unit.get("join_graph") or []),
                                        set(row_formulas or ()), types)
                    except _NoTransition as exc:
                        res = Result()
                        res.coverage = REFUSED
                        res.reason = f"measure {m['name']!r}: {exc}"
                        return res
            # A measure that is a scalar expression OVER such forms (IF(ISBLANK([S]),
            # BLANK(), RANKX(..)), DIVIDE(COUNTROWS(FILTER(VALUES(k), ..)), ..)): each part is
            # a measure of its own, and the expression is computed over their values per row.
            try:
                done = _composite_statement(unit, measures, table_of, list(model_graph or [])
                                            + list(unit.get("join_graph") or []),
                                            set(row_formulas or ()), again, rules, dialect,
                                            types=types)
            except _NoTransition as exc:
                done = Result()
                done.coverage = REFUSED
                done.reason = f"a part of a measure: {exc}"
            if done is not None:
                return done
            for m in unit.get("measures") or []:
                if m.get("formula_language") == "dax" and m.get("formula"):
                    projected = _projected_set_form(m["formula"])
                    if projected:
                        sets[m["name"]] = projected
                        continue
                    bound = _own_bound_form(m["formula"], measures, table_of, set(row_formulas or ()), types)
                    if bound and _bare(bound["table"]) == _bare(source):
                        bounds[m["name"]] = bound
                        continue
                    rk = (_rank_form(m["formula"], measures, table_of, set(row_formulas or ()),
                                     graph=list(model_graph or [])
                                     + list(unit.get("join_graph") or []))
                          or _window_form(m["formula"], measures, table_of,
                                          set(row_formulas or ())))
                    if rk:
                        ranks[m["name"]] = rk
                        continue
                    g = _member_grain(m["formula"], measures, table_of,
                                      list(model_graph or []) + list(unit.get("join_graph")
                                                                     or []),
                                      set(row_formulas or ()), columns=columns, renames=renames)
                    if g:
                        grains[m["name"]] = g
                        continue
                    tr = _treatas_form(m["formula"], measures, table_of,
                                       list(model_graph or [])
                                       + list(unit.get("join_graph") or []))
                    if tr:
                        treatas[m["name"]] = tr
        if grains or ranks or treatas or sets or bounds:
            rest = [m for m in unit.get("measures") or [] if all(
                m["name"] not in own for own in (grains, ranks, treatas, sets, bounds))]
            parts = []
            if rest:
                sub = dict(unit, measures=rest)
                parts.append((sub, again(sub)))
            for m in unit.get("measures") or []:
                if m["name"] in sets:
                    sub = dict(unit, measures=[m])
                    parts.append((sub, _projected_set_statement(
                        sub, sets[m["name"]], rules, dialect, columns, table_of,
                        model_graph or unit.get("join_graph") or [], types or {},
                        renames or {}, row_formulas or set(), text_key_in)))
                elif m["name"] in bounds:
                    parts.append((dict(unit, measures=[m]), _own_bound_statement(
                        unit, m, bounds[m["name"]], rules, dialect,
                        lambda u, c, t: _compile_unit(
                            u, rules, dialect, alias=alias, columns=c, measures=measures, table_of=table_of,
                            logical=logical, model=model, model_graph=model_graph, types=t,
                            row_formulas=row_formulas, text_key=text_key_in, renames=renames),
                        measures=measures, columns=columns, types=types, renames=renames, table_of=table_of, text_key=text_key,
                        row_formulas=set(row_formulas or ()), graph=list(model_graph or unit.get("join_graph") or []))))
                elif m["name"] in grains:
                    parts.append((dict(unit, measures=[m]), _member_grain_statement(
                        unit, m, grains[m["name"]], rules, dialect, again, table_of,
                        measures)))
                elif m["name"] in ranks and ranks[m["name"]].get("fn"):
                    parts.append((dict(unit, measures=[m]), _window_statement(
                        unit, m, ranks[m["name"]], rules, dialect, again, measures, renames)))
                elif m["name"] in ranks:
                    parts.append((dict(unit, measures=[m]), _rank_statement(
                        unit, m, ranks[m["name"]], rules, dialect, again, renames,
                        exact_numbers(_expanded_tokens(" + ".join(filter(None, (ranks[m["name"]]["expr"], ranks[m["name"]]["value"]))), measures),
                                      lambda table, column: column_type(types, table, column)))))
                elif m["name"] in treatas:
                    parts.append((dict(unit, measures=[m]), _treatas_statement(
                        unit, m, treatas[m["name"]], again, renames=renames,
                        types=types, text_key=text_key, rules=rules, dialect=dialect)))
            return _joined_statements(unit, parts, rules, dialect)
        homes = _measure_homes(unit, source, measures, table_of)
        rowless_names = set()
        if measures is not None and table_of and unit.get("group_by") \
                and unit.get("blank_rows") == "hidden":
            rowless_names = {m["name"] for m in unit.get("measures") or []
                             if m.get("formula_language") == "dax" and m.get("formula")
                             and not _tables_read(m["formula"], measures, table_of,
                                                  rows_only=True)}
        mixed = bool(rowless_names) and len(rowless_names) < len(unit.get("measures") or [])
        if (homes or mixed) and not unit.get("top_n"):
            # Measures of different tables (two facts beside one dimension): each table's
            # measures are a statement of their own over that table, joined on the rows.
            # A measure that reads no row (a test of the context alone) is a statement of
            # its own beside the table's aggregates: it has a value on the table's blank
            # member, which a statement over the table's rows does not list.
            by_home: dict[tuple, list[dict]] = {}
            for m in unit.get("measures") or []:
                by_home.setdefault((homes.get(m["name"], source),
                                    m["name"] in rowless_names), []).append(m)
            parts = []
            for (home, _rowless), ms in by_home.items():
                sub = dict(unit, measures=ms, warehouse_tables=[home] + [
                    t for t in tables if t != home])
                parts.append((sub, _compile_unit(
                    sub, rules, dialect, alias=alias, columns=columns, measures=measures,
                    table_of=table_of, logical=logical, model=model, model_graph=model_graph,
                    types=types, row_formulas=row_formulas, text_key=text_key_in,
                    renames=renames)))
            return _joined_statements(unit, parts, rules, dialect)
        graph, extra, userel, split = _measure_graph(unit, source, measures, table_of,
                                                     model_graph, renames)
        if calc_language and measures and table_of:
            # A CALCULATED COLUMN the visual groups or filters by is a row expression; one that
            # reads a related table's column (RELATED) reads it through the relationship, so
            # that column is planned like a measure's.
            tm = {k.lower(): v for k, v in table_of.items()}
            gbt0 = list(unit.get("group_by_tables") or [])
            named = [(g, gbt0[i] if i < len(gbt0) else None)
                     for i, g in enumerate(unit.get("group_by") or [])]
            named += [(f["column"], f.get("table")) for f in unit.get("filters") or []
                      if f.get("column")]
            for col, hint in named:
                key = (f"{_bare(hint)}[{str(col).lower()}]" if hint else str(col).lower())
                formula = measures.get(key) or measures.get(str(col).lower())
                if not formula:
                    continue
                for k, v in _expanded_tokens(formula, measures):
                    t = _table_ref(v) if k in ("qualified", "quoted_qualified") else None
                    phys = tm.get(str(t or "").lower())
                    if phys and _bare(phys) not in (_bare(source), _bare(hint)):
                        req = (_column_ref(v).lower(), phys)
                        if req not in extra:
                            extra.append(req)
        if split:
            # The measures join the tables along different relationships: one statement per
            # set of measures that agree, joined on the visual's rows.
            groups: dict = {}
            tm = {k.lower(): v for k, v in (table_of or {}).items()}
            for m in unit.get("measures") or []:
                key = _relationship_spec(m, measures, tm, _bare(source), []) or frozenset()
                groups.setdefault(key, []).append(m)
            if unit.get("top_n"):
                res.coverage = REFUSED
                res.reason = ("a Top N over measures that join the tables along different "
                              "relationships: the ranking reads one statement's rows")
                return res
            parts = []
            for ms in groups.values():
                sub = dict(unit, measures=ms)
                parts.append((sub, _compile_unit(
                    sub, rules, dialect, alias=alias, columns=columns, measures=measures,
                    table_of=table_of, logical=logical, model=model, model_graph=model_graph,
                    types=types, row_formulas=row_formulas, text_key=text_key_in,
                    renames=renames)))
            return _joined_statements(unit, parts, rules, dialect)
        if userel and len(unit.get("measures") or []) == 1 and not (
                unit.get("filters") or unit.get("group_by")):
            counted = _crossfilter_count(unit["measures"][0], table_of or {}, types or {},
                                         renames or {}, columns)
            if counted:
                measure, predicate = counted
                return again(dict(unit, measures=[measure], filters=[predicate]))
        # A level of detail over a related table's field: its own statement joins that table
        # through the same relationships, so the plan places the field as it places one the
        # view filters by (a member of a related table, never a measure's repeated rows).
        lod_fields = _lod_related_columns(unit, source, columns, measures, graph)
        plan = _plan_joins(unit, source, alias, columns, extra=extra, graph=graph,
                           fields=lod_fields, whole_model=model_graph is not None)
        if plan.detached and not plan.unreachable:
            return _detached_statement(unit, plan, graph, lambda u: _compile_unit(
                u, rules, dialect, alias=alias, columns=columns, measures=measures,
                table_of=table_of, logical=logical, model=model, model_graph=model_graph,
                types=types, row_formulas=row_formulas, text_key=text_key_in, renames=renames),
                measures=measures, table_of=table_of)
        if plan.unreachable:
            gb = {str(g).lower() for g in unit.get("group_by") or []}
            kind = ("grouping column(s)" if plan.unreachable <= gb else "column(s)")
            res.reason = (f"{kind} {sorted(plan.unreachable)} are not on {source} and "
                          f"no declared relationship reaches them"
                          + "".join(f"; {w}" for w in plan.reasons))
            return res
        joins = list(plan.clauses)
        if any(br["near_one"] and br["prev"] == alias for br in plan.branches.values()):
            # The branch maps orphan keys to the one-side table's virtual blank member.
            # VALUES can read that member; ordinary aggregates read only physical rows.
            ms = unit.get("measures") or []
            counts = [m for m in ms if _counts_source_values(m, source, measures, table_of)]
            if counts and len(counts) < len(ms):
                if unit.get("top_n") or any(f.get("stage") == "measure"
                                            for f in unit.get("filters") or []):
                    res.reason = ("a ranking or measure filter across physical rows and the "
                                  "virtual blank member of VALUES needs their joined results")
                    return res
                parts = [dict(unit, measures=part)
                         for part in (counts, [m for m in ms if m not in counts])]
                return _joined_statements(unit, [(part, again(part)) for part in parts],
                                          rules, dialect)
            reached_blank = bool(counts)

    # A SQL MEASURE IS PLACED, NEVER TRANSLATED. It is already SQL in the declared dialect, so
    # no rule applies; the engine still owns the statement's SHAPE. Each table qualifier in it
    # is a ROLE of the model: the home role is this statement's alias, and every other role
    # gets its own alias and its own LEFT JOIN along declared relationships that never fan out,
    # on every key column. Names the formula uses (facts, other metrics) are expanded first.
    placed: dict[str, str] = {}
    sql_measures = [m for m in unit.get("measures", [])
                    if m.get("formula_language") == "sql" and m.get("formula")]
    if sql_measures and not native:
        if model is None and logical:
            model = _declared.Model.from_graph(logical, unit.get("join_graph") or [])
        named = sorted({q for m in sql_measures for q in _declared.qualifiers(m["formula"])})
        if model is None and named:
            res.reason = (f"SQL measure reads table qualifier(s) {named} but the model's "
                          f"logical tables were not supplied")
            return res
        if model is not None:
            homes = {str(m.get("home_table") or "").lower() or model.role_of(source)
                     for m in sql_measures}
            if len(homes) != 1 or None in homes:
                res.reason = (f"SQL measures over {sorted(str(h) for h in homes)}: one "
                              f"statement is computed over one table of the model")
                return res
            try:
                exprs, extra, _names = _declared.place_in_statement(
                    model, homes.pop(), [m["formula"] for m in sql_measures], alias,
                    len(joins))
            except _declared.NotPlaced as exc:
                res.reason = f"SQL measure {exc}"
                return res
            placed = {m["name"]: e for m, e in zip(sql_measures, exprs)}
            joins = joins + extra

    # A CALCULATED FIELD used as a grouping column or a filter is an EXPRESSION, not a
    # column: compiled from its formula like a measure, never emitted as `t.<caption>`. Only
    # for a unit whose reader declared its `expression_language`; over a native statement the
    # calc reads the statement's output columns.
    calc_sql: dict[str, str] = {}
    calc_names: set[str] = set()
    # The level-of-detail expressions any formula of this statement registers (`_lod`).
    lod_reg: list[dict] = []

    def _calc(name: str, table: str | None = None) -> str | None:
        key = str(name).lower()
        formula_key = key
        if table and f"{_bare(table)}[{key}]" in (measures or {}):
            formula_key = f"{_bare(table)}[{key}]"
        elif table:
            formula_key = next((k for k in (measures or {})
                                if k == f"{str(table).lower()}[{key}]"), key)
        # A DAX row formula may become a grouping key only in a nested iterator
        # statement. The original visual need not use a calculated grouping.
        language = calc_language or ("dax" if formula_key in (row_formulas or ()) else None)
        if not language or formula_key not in (measures or {}):
            return None
        if colmap is not None and key in colmap:
            return None
        # Read on the table the column is on: the statement's own, or a joined one.
        on = plan.at(name, table) if colmap is None else alias
        if (formula_key, on) not in calc_sql:
            p = _Parser(_tokens(measures[formula_key], language), rules, language,
                        on, dialect, colmap, measures, None, (key, formula_key))
            p.lods = lod_reg
            if language == "dax" and table_of and colmap is None:
                # A calculated column is evaluated on each row of its table (a row context):
                # RELATED reads the related row, through the statement's join.
                cctx = _UnitContext(source)
                cctx.plan, cctx.unplaced = plan, plan.unplaced
                cctx.types = dict(types or {})
                cctx.renames = dict(renames or {})
                p.ctx, p.row_level = cctx, True
                p.home = ({k.lower(): v for k, v in table_of.items()},
                          str(table) if table and on != alias else source)
            sql = p.parse()
            if on != alias and plan.keys.get(on):
                # A calculated column of a JOINED table is evaluated on that table's rows; a
                # fact row the join does not match has no such row, and its value is the
                # blank member's: NULL, not the formula over NULL columns.
                sql = f"CASE WHEN {on}.{plan.keys[on][0]} IS NULL THEN NULL ELSE ({sql}) END"
            calc_sql[(formula_key, on)] = f"({sql})"
            res.rules_used += p.used
            res.provisional_rules += p.provisional
            res.unknown += p.unknown
        calc_names.add(key)
        return calc_sql[(formula_key, on)]

    gb_tables = list(unit.get("group_by_tables") or [])

    def _gcol(g: str, i: int) -> str:
        hint = gb_tables[i] if i < len(gb_tables) else None
        if colmap is not None:
            if g.lower() not in colmap:
                return _calc(g) or f"{alias}.{_ident(g)}"
            return f"{alias}.{_ident(colmap[g.lower()])}"
        return _calc(g, hint) or f"{plan.at(g, hint)}.{_legal(g)}"

    # TEXT GROUPED AS THE MODEL HOLDS IT. A model that compares text without case and
    # without trailing spaces (`text_key`) keeps ONE value for 'Retail', 'retail' and 'Retail '
    # (seen live): such a column is grouped by its folded key and shows one spelling of it.
    # Which spelling the model keeps is the first it loaded, which no statement can know; the
    # statement shows the least (MIN) of the spellings after import removes trailing spaces.
    inv_table = {_bare(v): str(k).lower() for k, v in (table_of or {}).items()}
    folded: set[int] = set()
    # The source groups the text (DirectQuery) and keeps 'Retail' and 'retail' apart, but the
    # model shows ONE spelling per value that differs only in case (seen live, DirectQuery
    # and Dual): the least of the spellings equal without case.
    cased: set[int] = set()
    if (text_key or source_compared) and colmap is None:
        in_branches = {al for br in plan.branches.values() for al in br["aliases"]}
        for i, g in enumerate(unit.get("group_by", [])):
            hint = gb_tables[i] if i < len(gb_tables) else None
            at = plan.at(g, hint)
            if at in in_branches:
                continue
            wt = plan.table_at.get(at) or _bare(source)
            ty = (types or {}).get((inv_table.get(wt, wt), str(g).lower())) or ""
            if re.match(r"(?i)^(string|text|varchar|char|nvarchar|nchar)\b", ty):
                (cased if source_compared else folded).add(i)

    def _gkey(g: str, i: int) -> str:
        """The grouping expression: the column, or its folded key (`folded`)."""
        return _Parser._text_key(_gcol(g, i)) if i in folded else _gcol(g, i)

    select: list[str] = []
    for i, g in enumerate(unit.get("group_by", [])):
        try:
            expr = _gcol(g, i)
        except CompileError as exc:
            res.reason = f"grouping calc {g!r}: {exc}"
            return res
        if i in folded:
            select.append(f"MIN(RTRIM({expr})) AS "
                          f"{_measure_alias(g) if g.lower() in calc_names else _legal(g)}")
            res.rules_used.append("engine.text_key_group")
            continue
        if i in cased:
            select.append(f"MIN({expr}) OVER (PARTITION BY UPPER({expr})) AS "
                          f"{_measure_alias(g) if g.lower() in calc_names else _legal(g)}")
            res.rules_used.append("engine.text_case_label")
            continue
        labels = (unit.get("member_labels") or {}).get(str(g).lower())
        if labels:
            # The view SHOWS a label for some values (aliases): the row is still the stored
            # value's, under its label.
            select.append(_labelled(expr, labels, dialect) + " AS "
                          + (_measure_alias(g) if g.lower() in calc_names else _legal(g)))
            res.rules_used.append("engine.member_labels")
            continue
        select.append(f"{expr} AS {_measure_alias(g)}" if g.lower() in calc_names else expr)

    ctx = _UnitContext(tables[0])
    if native:
        ctx.native_logical = str(native.get("logical") or "").casefold()
    ctx.native_role = (native or {}).get("logical", "").lower()
    ctx.isolated_native = unit.get("_isolated_native") or {}
    ctx.disconnected_filters = unit.get("disconnected_filters") or []
    ctx.lods = lod_reg
    ctx.plan = plan if not native else None
    ctx.source_columns = _columns_of(source, columns)
    ctx.unplaced = plan.unplaced
    ctx.top_n = unit.get("top_n")
    ctx.member_iterator = bool(unit.get("member_iterator"))
    ctx.measure_filtered = any(str(f.get("stage") or "") == "measure" and f.get("measure")
                               for f in unit.get("filters") or [])
    ctx.types = dict(types or {})
    ctx.row_formulas = set(row_formulas or ())
    ctx.relationships_used = userel
    ctx.text_key = text_key
    ctx.source_compared = source_compared
    ctx.renames = dict(renames or {})
    for i, g in enumerate(unit.get("group_by", [])):
        hint = gb_tables[i] if i < len(gb_tables) else None
        at = plan.at(g, hint) if not native else alias
        ctx.groups.append((str(g).lower(), plan.table_at.get(at), _gkey(g, i)))
    for f in unit.get("filters") or []:
        if f.get("column") and _filter_reads_column(f):
            at = plan.at(f["column"], f.get("table")) if not native else alias
            ctx.filters.append((str(f["column"]).lower(), plan.table_at.get(at)))
            ctx.filter_values.append((str(f["column"]).lower(), plan.table_at.get(at),
                                      str(f.get("op") or ""), f.get("value")))
            if str(f.get("op") or "").lower() == "top_n" and isinstance(f.get("value"), dict) \
                    and str(f["value"].get("population") or "") == "filtered":
                ctx.top_n_filters.append((str(f["column"]).lower(), plan.table_at.get(at)))
    if not native:
        ctx.date_keys = _date_keys(graph, tables[0], ctx.types)
        ctx.graph = graph
        ctx.test_source_members = (bool(rowless_names) and not mixed
                                   and bool(_rows_not_on_source(ctx)))

    failed: list[str] = []
    ranked_by = None        # the first measure that compiled: what a Top-N ranks by
    alias_of: dict[str, str] = {}   # compiled expression -> its select alias
    for m in unit.get("measures", []):
        if m["name"] in placed:
            select.append(f"{placed[m['name']]} AS {_measure_alias(m['name'])}")
            alias_of.setdefault(placed[m["name"]], _measure_alias(m["name"]))
            ranked_by = ranked_by or _measure_alias(m["name"])
            continue
        seen_gaps, seen_unknown = len(res.untranslatable), len(res.unknown)
        constant = _constant_share(m, unit, ctx, measures, table_of)
        if constant:
            res.rules_used.append("engine.dax_constant_share")
            failed.append(f"{m.get('name')!r}: {constant}")
            res.untranslatable.append({"construct": "share of total with nothing to remove",
                                       "in_measure": m.get("name") or "", "why": constant})
            continue
        elsewhere = _measure_elsewhere(m, unit, source, columns) if not native else None
        if elsewhere:
            # A shelf aggregation of a column of ANOTHER table: read off this statement's
            # alias it aggregates nothing, or a same-named column of the wrong table.
            failed.append(f"{m.get('name')!r}: {elsewhere}")
            res.untranslatable.append({"construct": "measure of another table",
                                       "in_measure": m.get("name") or "", "why": elsewhere})
            continue
        try:
            expr = _compile_measure(m, rules, alias, dialect, res, colmap, measures,
                                    unit, home=(table_of, source) if table_of and not native
                                    else None, ctx=ctx)
        except _TimeIntelligence:
            if plan.branches:
                res.coverage = REFUSED
                res.reason = ("time intelligence over a many-to-many (or both-ways) path: "
                              "one statement per date set does not carry its distinct members")
                return res
            return _compile_time_unit(unit, rules, dialect, alias=alias, columns=columns,
                                      measures=measures, table_of=table_of, source=source,
                                      plan=plan, joins=joins, ctx=ctx, gcol=_gcol,
                                      calc=_calc, native=native)
        except CompileError as exc:
            # One measure the compiler cannot do must not cost the ones it can. A unit with
            # four measures and one table calculation is three answers plus a declared gap,
            # not zero answers.
            failed.append(f"{m.get('name')!r}: {exc}")
            # THE GAP IS NAMED ON THE RESULT, whatever stopped the measure. Only a declared
            # construct used to leave an `untranslatable` entry; an unknown function or a
            # field that is not a column left none, and a partial unit reached its candidate
            # with nothing saying what it lacks.
            new = res.untranslatable[seen_gaps:]
            for gap in new:
                gap.setdefault("in_measure", m.get("name") or "")
            if not new:
                res.untranslatable.append({
                    "construct": ", ".join(dict.fromkeys(res.unknown[seen_unknown:]))
                                 or "measure",
                    "in_measure": m.get("name") or "", "why": str(exc)})
            continue
        select.append(f"{expr} AS {_measure_alias(m['name'])}")
        alias_of.setdefault(expr, _measure_alias(m["name"]))
        ranked_by = ranked_by or _measure_alias(m["name"])

    # EVERY value the visual shows ignores the same visual filters (each measure is wholly a
    # CALCULATE that replaces or removes them, keeping the visual's grouping): those filters
    # then choose no row of any value, and the statement is the unit without them, every
    # measure compiled over its rows as it stands. An aggregate left outside the CALCULATE
    # reads the visual's rows, filters included, even when it names no column (COUNTROWS is
    # COUNT(*)): DIVIDE([n], CALCULATE([n], ALL(T))) keeps them on its numerator.
    drops = {tuple(sorted(map(str, a["drop"]))) for a in ctx.context_aggs if a.get("drop")}

    def _outside(x: str) -> str:
        return re.sub(r"__CTXAGG\d+__", "", x.rsplit(" AS ", 1)[0])

    if (len(drops) == 1 and not failed and all(a.get("drop") for a in ctx.context_aggs)
            and all(len(a["keep"]) == len(ctx.groups) for a in ctx.context_aggs)
            and all(not re.search(rf"\b{re.escape(alias)}\.|\bj\d+\.|\bOVER\b", _outside(x))
                    and not _agg_call(_outside(x))
                    for x in select[len(unit.get("group_by") or []):])):
        gone = {(str(c).lower(), t) for c, t in ctx.context_aggs[0]["drop"]}
        grouped = {c for c, _t, _s in ctx.groups}

        def _gone(f: dict) -> bool:
            if not (f.get("column") and _filter_reads_column(f)):
                return False
            col = str(f["column"]).lower()
            at = plan.table_at.get(plan.at(f["column"], f.get("table"))) if not native else None
            return col not in grouped and ((col, at) in gone or (col, None) in gone)
        kept = [f for f in unit.get("filters") or [] if not _gone(f)]
        # A column of the filter's own table lists only the values that the filter leaves, whatever
        # the measure reads: those rows are the statement's, and the value is joined to them.
        filtered = {_bare(plan.table_at.get(plan.at(f["column"], f.get("table"))) or source)
                    for f in unit.get("filters") or [] if _gone(f)}
        listed = [not unit.get("listed_elsewhere") and _bare(t or source) in filtered for _c, t, _s in ctx.groups]
        if any(listed) and not all(listed):
            res.coverage = REFUSED
            res.reason = ("the visual lists a column of a table that it also filters, beside one of another table, and its "
                          "measures replace that filter: which rows it lists is not compiled")
            return res
        if len(kept) < len(unit.get("filters") or []) and not any(listed):
            return _compile_unit(dict(unit, filters=kept), rules, dialect, alias=alias,
                                 columns=columns, measures=measures, table_of=table_of,
                                 logical=logical, model=model, model_graph=model_graph,
                                 types=types, row_formulas=row_formulas, text_key=text_key_in,
                                 renames=renames)

    shown = _rows_not_on_source(ctx)
    # A measure NOT BLANK on a row with no rows of the statement's table (a + 0, COALESCE, an
    # IF with an else): the visual then lists every member of the columns it groups by, also
    # those with no rows, with the measure's value on an empty row there.
    on_empty: dict[str, str] = {}
    on_empty_ctx: dict[str, tuple[str, list[dict]]] = {}
    if shown and not native:
        for m in unit.get("measures", []):
            if m.get("formula_language") != "dax" or not m.get("formula") \
                    or m["name"] in placed or any(f.startswith(f"{m.get('name')!r}:")
                                                  for f in failed):
                continue
            verdict = _blank_on_empty(m, rules, alias, dialect, measures, unit, table_of,
                                      source, ctx)
            empty = (_empty_value(m, rules, alias, dialect, measures, unit, table_of, source,
                                  ctx) if verdict is not True else None)
            mine = next((x for x in select if x.endswith(f" AS {_measure_alias(m['name'])}")), "")
            # A Top N FILTER (the members a ranking keeps) narrows the members listed, as
            # any filter on the column's table does; one kept by the statement's LIMIT is not.
            limit_top = bool(unit.get("top_n")) and not ctx.top_n_filters
            if verdict is not True and empty is not None and unit.get("group_by") \
                    and not limit_top and not re.search(r"\bOVER\b|__CTXAGG", mine):
                on_empty[_measure_alias(m["name"])] = empty
                continue
            wider = (_empty_context_value(m, rules, alias, dialect, measures, unit, table_of,
                                          source, ctx)
                     if verdict is not True and unit.get("group_by")
                     and not limit_top else None)
            if wider is not None:
                # Not blank on an empty row because it reads a wider context (a total over
                # ALL, an ALLEXCEPT that removes a dimension's filter): seen live, the
                # visual lists every member, with that context's value there.
                on_empty_ctx[_measure_alias(m["name"])] = wider
                continue
            if verdict is not True:
                res.coverage = REFUSED
                res.untranslatable.append({
                    "construct": "measure not blank on an empty row", "in_measure": m["name"],
                    "why": "the visual then shows rows the statement does not have"})
                res.reason = (
                    f"measure {m['name']!r} is "
                    + ("not BLANK" if verdict is False else "not shown to be BLANK")
                    + f" on a row of the visual with no rows of {source} (a + 0, COALESCE, an "
                    f"IF with an else, a total over ALL), so the visual shows every member of "
                    f"{', '.join(shown)} it groups or filters by, also those with no rows; "
                    f"a statement over {source}'s rows does not have them")
                return res

    # The statement's own table's BLANK member (a key a relationship into it holds and it
    # lacks) has no row of the table, so a statement over its rows lists it nowhere. A measure
    # not BLANK there (a test of the context: ISFILTERED of the grouped column is TRUE on
    # every row the visual lists) shows that row too: its value on an empty row, where every
    # such measure has one that reads no row. Only where no measure of the statement reads a
    # row: an aggregate's value on the blank member is not its value on an empty row (the
    # member's own blank value is one distinct value of each of the table's columns).
    own_blank: dict[str, str] | None = None
    if not shown and not native and unit.get("group_by") and not failed \
            and unit.get("blank_rows") == "hidden" and measures is not None and table_of:
        own_blank = {}
        for m in unit.get("measures", []):
            name = _measure_alias(m["name"])
            # context.py takes over, except on Trino, which has no comparison for blank members.
            if rules.operator("null_safe_eq", dialect) and ("func", "SELECTEDVALUE") in [
                    (k, str(v).upper()) for k, v in _expanded_tokens(m.get("formula") or "", measures)] \
                    and _blank_member_test(source, list(model_graph or graph or [])):
                res.coverage = REFUSED
                res.reason = f"measure {m['name']!r}: SELECTEDVALUE on the row of the members that nobody listed is not compiled in this form"
                return res
            if ctx.lookup_scalars:
                item = next((x for x in select if x.endswith(f" AS {name}")), "")
                if any(lookup in item for lookup in ctx.lookup_scalars) and _constant_item(
                        item, alias, ctx.lookup_scalars):
                    # The virtual blank member sees the same unfiltered lookup as a stored member.
                    own_blank[name] = item.rsplit(" AS ", 1)[0]
                    continue
            if m.get("formula_language") != "dax" or not m.get("formula") \
                    or m["name"] in placed \
                    or _tables_read(m["formula"], measures, table_of, rows_only=True):
                own_blank = None
                break
            if _blank_on_empty(m, rules, alias, dialect, measures, unit, table_of, source,
                               ctx) is True:
                continue
            empty = _empty_value(m, rules, alias, dialect, measures, unit, table_of, source,
                                 ctx)
            if empty is None:
                own_blank = None
                break
            own_blank[_measure_alias(m["name"])] = empty

    if (ctx.lookup_scalars and unit.get("group_by") and unit.get("blank_rows") == "hidden"
            and _blank_member_test(source, list(model_graph or graph or []))
            and (not own_blank or unit.get("top_n") or unit.get("distinct_rows")
                 or any(_blank_in(f) is None for f in unit.get("filters") or []))):
        res.coverage = REFUSED
        res.reason = "the grouped LOOKUPVALUE may expose a blank member whose full row is not compiled"
        return res

    if failed and not any(" AS " in x for x in select):
        # Nothing was translated. PARTIAL means "a statement, with a named gap"; with no
        # statement there is nothing partial about it, and calling it partial would let a
        # unit with no SQL look like one that half-worked.
        res.coverage = REFUSED
        res.reason = "; ".join(f"measure {f}" for f in failed)
        return res
    if failed:
        res.reason = "; ".join(f"measure {f}" for f in failed)

    if not select:
        res.reason = "nothing to select: the unit has neither a measure nor a grouping column"
        return res

    special: dict[str, list] = {"datasource": [], "members": [], "measure_tests": [],
                                "display": []}
    # The language a Top N's ranking measure and a measure filter are read in: the widget's,
    # else its measures'.
    measure_language = calc_language or next(
        (x.get("formula_language") for x in unit.get("measures") or []
         if x.get("formula_language")), None)
    try:
        ctx_preds, dim_preds, deferred = _plan_filters(unit, rules, alias, res, colmap,
                                                       resolve=_calc, dialect=dialect,
                                                       place=plan.at, text_key=text_key,
                                                       special=special, types=types)
    except CompileError as exc:
        res.reason = f"filter calc: {exc}"
        return res
    if deferred:
        # A filter the compiler cannot express must NOT be silently omitted. The widget
        # applies it, so a statement without it computes a different number — and unlike a
        # syntax error, that failure ships. The reason distinguishes the two causes: "no rule
        # for this operator" and "this operator cannot take a list" need different fixes, and
        # a message that conflates them sends the reviewer after the wrong one.
        named = ("multi-value", "not-a-column", "no-value", "measure-stage", "member-filter",
                 "relative-date")
        no_rule = sorted({str(f.get("op")) for f in deferred if f.get("_why") not in named})
        multi = sorted({str(f.get("op")) for f in deferred if f.get("_why") == "multi-value"})
        not_col = sorted({str(f.get("column")) for f in deferred
                          if f.get("_why") == "not-a-column"})
        no_value = sorted({str(f.get("column")) for f in deferred
                           if f.get("_why") == "no-value"})
        after_agg = sorted({str(f.get("column")) for f in deferred
                            if f.get("_why") == "measure-stage"})
        member = sorted({str(f.get("column")) for f in deferred
                         if f.get("_why") == "member-filter"})
        parts = [f"{f.get('_detail')} (on {f.get('column')!r})" for f in deferred
                 if f.get("_why") == "relative-date"]
        if member:
            parts.append(f"filter(s) on {member} keep the members that pass a Top N or a "
                         f"condition, which this statement does not compute")
        if not_col:
            parts.append(f"filter column(s) {not_col} are not columns of the native query")
        if no_value:
            parts.append(f"filter(s) on {no_value} carry no value the BI file recorded")
        if after_agg:
            parts.append(f"measure-stage filter(s) on {after_agg} apply after aggregation "
                         "and are not compiled")
        if no_rule:
            parts.append(f"no operator rule for {', '.join(no_rule)}")
        if multi:
            parts.append(f"{', '.join(multi)} received a multi-value filter and only a "
                         f"membership operator can express one")
        res.coverage = REFUSED
        res.reason = ("; ".join(parts)
                      + f" on {sorted({f['column'] for f in deferred})}; the filter would "
                        f"have been dropped, which changes the number")
        return res

    # DATA SOURCE filters apply to every row before any context filter, Top N or condition:
    # the innermost tier, and context filters next. One on a joined table's column keeps the
    # statement's own rows whose related row passes it: a semi-join (EXISTS over the joins
    # that reach that column) in the population every later step reads. Alone, a data
    # source filter on a joined column is read after the join, the same rows.
    ds_joined = [p for p in special["datasource"] if re.search(r"\bj\d+\.", p)]
    ctx_joined = [p for p in ctx_preds if re.search(r"\bj\d+\.", p)]
    early_joined = []
    if ctx_joined or (ds_joined and (ctx_preds or special["members"] or unit.get("top_n"))):
        try:
            early_joined = [_semi_join(p, joins, alias) for p in ds_joined + ctx_joined]
        except CompileError as exc:
            res.coverage = REFUSED
            res.reason = (f"a data source or context filter on a column of a joined table: "
                          f"{exc}")
            return res
        res.rules_used.append("engine.filter_semi_join")
        ctx_preds = [p for p in ctx_preds if p not in ctx_joined]
        # Read on the joined rows too: a related table's own rows with no row of the
        # statement's table (an outer join) are kept only where they pass it.
        ds_joined = ds_joined + ctx_joined
    dim_preds = ds_joined + dim_preds
    try:
        dim_preds = _branch_split(dim_preds, plan)
    except CompileError as exc:
        res.coverage = REFUSED
        res.reason = str(exc)
        return res
    base_preds = [p for p in special["datasource"] if p not in ds_joined] + ctx_preds
    src = source
    if "engine.dax_grouped_source_onevalue" in res.rules_used:
        # VALUES includes the synthetic blank member when a referencing key is missing.
        # Add its typed NULL row before the grouping and filters, so only the matching
        # blank cell can have one value. This statement holds context tests, no aggregates.
        blank = _blank_member_test(source, list(model_graph or graph or []))
        if blank:
            src = (f"(SELECT * FROM {source} UNION ALL SELECT b_.* "
                   f"FROM (SELECT 1 AS one) z_ LEFT JOIN {source} b_ ON 1 = 0 "
                   f"WHERE ({blank}))")
    elif reached_blank:
        # A typed all-NULL row. The branch's existing INNER JOIN keeps it only in
        # groups that reach the unknown member. VALUES DISTINCTs a physical NULL
        # together with this one, including when the counted column is not the key.
        src = (f"(SELECT * FROM {source} UNION ALL SELECT b_.* FROM (SELECT 1 AS one_) o_ "
               f"LEFT JOIN {source} b_ ON 1 = 0)")
        res.rules_used.append("engine.values_reached_blank_member")
    if early_joined:
        # The semi-joins read the statement's own row by its alias.
        inner = "\n       AND ".join(base_preds + early_joined)
        src = (f"(\n    SELECT {alias}.*\n    FROM   {src} {alias}\n"
               f"    WHERE  {inner}\n  )")
    elif base_preds:
        # Data source and context filters narrow the population BEFORE anything downstream
        # is computed. The boundary is structural: flattening it into the outer WHERE
        # produces a statement that runs and returns a different number.
        inner = "\n       AND ".join(_strip_alias(p, alias) for p in base_preds)
        filtered_source = f"{src} {alias}" if src != source else src
        src = f"(\n    SELECT *\n    FROM   {filtered_source}\n    WHERE  {inner}\n  )"

    def rank_measure(formula: str, into: Result) -> str:
        """The measure that a Top N ranks by, its columns named as their tables read them."""
        wider = [ctx.context_aggs, ctx.lods, ctx.lifts]
        before = [len(x) for x in wider]
        expr = _compile_measure({"name": "top_n_by", "formula": formula, "formula_language": measure_language},
                                rules, alias, dialect, into, colmap, measures, unit,
                                home=(table_of, source) if table_of and not native else None, ctx=ctx)
        if before != [len(x) for x in wider]:
            raise CompileError("it reads a wider context than the row's")
        return expr

    try:
        member_preds, top_done = _member_filters(
            special["members"], unit, rules, alias, dialect, res, src=src, plan=plan,
            measures=measures, calc=_calc, calc_language=calc_language or measure_language,
            dim_preds=dim_preds, joins=joins,
            # Beside an aggregate over a level of detail the statement is re-aggregated, and
            # beside a table calculation the window runs over the kept members only (a Top N
            # keeps them BEFORE table calculations run): either way a Top N is its members,
            # never the outer statement's LIMIT (a LIMIT after the window would compute it
            # over every member).
            limit_ok=not any(r["mode"] == "grain" for r in lod_reg)
            and not any(" OVER (" in x for x in select),
            compile_by=lambda formula: rank_measure(formula, res))
    except CompileError as exc:
        res.coverage = REFUSED
        res.reason = str(exc)
        return res

    if unit.get("top_n") and not top_done and any(" OVER (" in x for x in select):
        # A Top N the member filters did not read (no filter names it) beside a table
        # calculation: the window would run over every member and the LIMIT keep some.
        res.coverage = REFUSED
        res.reason = (f"a table calculation beside a Top {int(unit['top_n'])} that no filter "
                      f"names: the calculation runs over the kept members only")
        return res
    lod_sub: dict[str, str] = {}
    if lod_reg:
        try:
            lod_joins, lod_sub = _lod_parts(lod_reg, src, alias, rules, dialect,
                                            columns.get(source) if not native else None,
                                            [p for p in dim_preds if not _agg_call(p)],
                                            plan=plan, plan_joins=list(joins))
        except CompileError as exc:
            res.coverage = REFUSED
            res.reason = str(exc)
            return res
        joins = joins + lod_joins
    def _rows_without(drop: list) -> tuple[str, list[str]]:
        """The statement's FROM and row predicates with the filters on `drop` taken off
        (what ALL / REMOVEFILTERS of a column the visual filters reads)."""
        gone = {(str(c).lower(), t) for c, t in drop}

        def dropped(f: dict) -> bool:
            if not (f.get("column") and _filter_reads_column(f)):
                return False
            col = str(f["column"]).lower()
            at = plan.table_at.get(plan.at(f["column"], f.get("table"))) if not native else None
            return (col, at) in gone or (col, None) in gone
        if unit.get("top_n") and not top_done:
            raise CompileError("an ALL / REMOVEFILTERS of a filtered column beside a Top N "
                               "kept by the statement's LIMIT")
        kept = [f for f in unit.get("filters") or [] if not dropped(f)]
        sp: dict[str, list] = {"datasource": [], "members": [], "measure_tests": [],
                               "display": []}
        c_p, d_p, deferred_ = _plan_filters(dict(unit, filters=kept), rules, alias, Result(),
                                            colmap, resolve=_calc, dialect=dialect,
                                            place=plan.at, text_key=text_key, special=sp, types=types)
        if deferred_:
            raise CompileError("a filter it keeps does not compile on its own")
        if sp["members"]:
            # A Top N filter it keeps: the SAME members, ranked within every filter of the
            # visual (seen live: ALL(status) beside a top 3 products by the Returned sales
            # reads those three products' rows of every status), so the predicate is the
            # statement's own.
            mem, _done = _member_filters(
                sp["members"], unit, rules, alias, dialect, Result(), src=src, plan=plan,
                measures=measures, calc=_calc,
                calc_language=calc_language or measure_language, dim_preds=dim_preds,
                joins=joins, limit_ok=False,
                compile_by=lambda formula: rank_measure(formula, Result()))
        else:
            mem = []
        ds_j = [p for p in sp["datasource"] if re.search(r"\bj\d+\.", p)]
        base = [p for p in sp["datasource"] if p not in ds_j] + c_p
        from_ = source
        if base:
            inner_ = "\n       AND ".join(_strip_alias(p, alias) for p in base)
            from_ = f"(\n    SELECT *\n    FROM   {source}\n    WHERE  {inner_}\n  )"
        return from_, ds_j + [p for p in d_p if not _agg_call(p)] + mem

    # A predicate over an AGGREGATE (a filter on a calc that sums) is a HAVING, not a WHERE:
    # SQL refuses an aggregate in WHERE, and Tableau applies it after aggregation.
    _agg = re.compile(r"\b(SUM|COUNT|AVG|MIN|MAX)\s*\(", re.I)
    having = [p for p in dim_preds if _agg.search(p)]
    for f in special["measure_tests"]:
        # A test of a measure's value on each row of the view (a filter on a measure): a
        # HAVING over the measure as the statement computes it, an empty value compared as
        # the filter's stand-in where it says so.
        name = str(f["measure"])
        mine = next((x for x in unit.get("measures") or []
                     if str(x.get("name")).lower() == name.lower()), None)
        try:
            if not measure_language and not (mine or {}).get("formula_language"):
                raise CompileError("no formula language to read the measure in")
            wider = [ctx.context_aggs, ctx.lods, ctx.lifts]
            before = [len(x) for x in wider]
            expr = _compile_measure(
                mine or {"name": "measure_filter", "formula": f"[{name}]",
                         "formula_language": measure_language},
                rules, alias, dialect, res, colmap, measures, unit,
                home=(table_of, source) if table_of and not native else None, ctx=ctx)
            if before != [len(x) for x in wider]:
                raise CompileError("it reads a wider context than the row's")
            if " OVER (" in expr:
                raise CompileError("its statement is a window, which a HAVING cannot test")
            pred, why = _test_pred(expr, str(f.get("op") or ""), f.get("value"), f, rules,
                                   dialect, res, force=True)
            if pred is None:
                raise CompileError(why or f"no rule for the test {f.get('op')!r}")
        except CompileError as exc:
            res.coverage = REFUSED
            res.reason = (f"the filter on the measure {name!r} does not compile ({exc}); "
                          f"dropping it would show other rows")
            return res
        res.rules_used.append("engine.measure_filter")
        having.append(pred)
    row_joins = list(joins)         # the statement's joins before any context statement's
    if ctx.context_aggs:
        try:
            if any(_agg_call(p) for p in dim_preds):
                raise CompileError("beside a filter on an aggregate calculation: which rows "
                                   "the wider context holds then depends on its value")
            passing = None
            if having and unit.get("group_by"):
                # The rows a filter on a measure keeps are a filter on the visual's grouping
                # columns: ALLSELECTED keeps it (its statement reads only the rows of the
                # combinations that pass), ALL of a grouped column takes it off.
                gk = [_gkey(g, i) for i, g in enumerate(unit["group_by"])]
                nse_row = rules.operator("null_safe_eq", dialect)
                nse_emit = (nse_row or {}).get("emit") or {}
                nse = ((nse_emit.get("dialect_templates") or {}).get(str(dialect).lower())
                       or nse_emit.get("template"))
                if not nse:
                    raise CompileError(f"the rows a measure filter keeps are matched NULL to "
                                       f"NULL, which has no form for the {dialect} dialect")
                rows_ = [p for p in dim_preds if not _agg_call(p)] + member_preds
                inner = (f"SELECT {', '.join(f'{k} AS p{i}' for i, k in enumerate(gk))}\n"
                         f"FROM   {src} {alias}" + "".join(f"\n{j}" for j in row_joins)
                         + ("\nWHERE  " + "\n  AND  ".join(rows_) if rows_ else "")
                         + f"\nGROUP BY {', '.join(gk)}\nHAVING " + "\n  AND  ".join(having))
                passing = ("EXISTS (\n    SELECT 1 FROM (\n" + _indent(inner, "      ")
                           + "\n    ) p\n    WHERE  " + "\n      AND  ".join(
                               nse.replace("{0}", f"p.p{i}").replace("{1}", k)
                               for i, k in enumerate(gk)) + "\n  )")
                res.rules_used.append("engine.dax_context_beside_measure_filter")
            for a in ctx.context_aggs:
                if a.get("drop"):
                    a["src"], a["where"] = _rows_without(a["drop"])
                if a.get("selected") and passing:
                    a["where"] = ([p for p in dim_preds if not _agg_call(p)] + member_preds
                                  + [passing])
            ctx_joins, ctx_sub = _context_statements(
                ctx.context_aggs, src, alias, joins,
                [p for p in dim_preds if not _agg_call(p)] + member_preds, rules, dialect)
        except CompileError as exc:
            res.coverage = REFUSED
            res.reason = f"a non-additive aggregate over a wider context: {exc}"
            return res
        joins = joins + ctx_joins
        lod_sub.update(ctx_sub)
    if ctx.lifts:
        # A table calculation over another one's result: the grouped rows as a statement of
        # their own, the outer calculation run over them, joined back to each row of this
        # statement on its grouping (one row per group, so no aggregate changes).
        try:
            joins = joins + _lifted_joins(ctx, unit, src, alias, joins, [
                p for p in dim_preds if not _agg.search(p)] + member_preds, having, _gkey,
                rules, dialect, lod_reg)
        except CompileError as exc:
            res.coverage = REFUSED
            res.reason = f"a table calculation over another one: {exc}"
            return res
        res.rules_used.append("engine.table_calc_nested")
    sql = "SELECT " + ",\n       ".join(select) + f"\nFROM   {src} {alias}"
    for j in joins:
        sql += f"\n{j}"
    # A member filter's subquery aggregates inside itself; it is a row predicate.
    dim_preds = [p for p in dim_preds if not _agg.search(p)] + member_preds
    n_groups = len(unit.get("group_by") or [])
    # A measure not BLANK on an empty row has a value of its own where the statement has no row,
    # and may be BLANK where it has one: such a row keeps its place, marked, until the members
    # without rows are beside it (`_on_empty_members`).
    marked = bool((on_empty or on_empty_ctx) and n_groups)
    if marked:
        sql = sql.replace("SELECT ", f"SELECT 1 AS {_ROW_MARK},\n       ", 1)
    elif unit.get("blank_rows") == "hidden" and n_groups:
        # The view leaves out a row whose every value is empty: the statement keeps the rows
        # where at least one of its values is not NULL (`engine.blank_rows_hidden`). Each
        # term is a projection's own expression, which a reader of the statement recognises
        # as hiding empty rows, not as a restriction of the population.
        hide = _blank_rows_having(select[n_groups:])
        if hide:
            having.append(hide)
            res.rules_used.append("engine.blank_rows_hidden")
    windowed = any(" OVER (" in x for x in select)
    # A value computed across the visual's rows (a window) cannot be tested by a HAVING: the
    # empty rows are left out of the finished rows instead (`_hide_blank_rows_after`).
    hide_after = (unit.get("blank_rows") == "hidden" and n_groups and windowed
                  and len(select) > n_groups and not marked)
    if special["display"] and not windowed:
        # Hidden members with nothing computed across the view's rows: leaving their rows out
        # of the statement leaves every other row as it is.
        dim_preds = dim_preds + special["display"]
        res.rules_used.append("engine.hidden_members")
    try:
        padded = _padded_crosstab(unit, select, src, alias, joins, dim_preds, having, lod_reg,
                                  windowed, rules, dialect, _gkey)
    except CompileError as exc:
        res.coverage = REFUSED
        res.reason = str(exc)
        return res
    if padded:
        sql = padded
        res.rules_used.append("engine.table_calc_densify")
    if dim_preds and not padded:
        sql += "\nWHERE  " + "\n  AND  ".join(dim_preds)
    if unit.get("group_by") and not padded:
        sql += "\nGROUP BY " + ", ".join(_gkey(g, i) for i, g in enumerate(unit["group_by"]))
    if having:
        sql += "\nHAVING " + "\n  AND  ".join(having)
    if hide_after and not padded:
        if unit.get("top_n") and not top_done:
            res.coverage = REFUSED
            res.reason = ("a Top N kept by the statement's LIMIT beside a value computed "
                          "across the visual's rows: the rows with every value empty are "
                          "left out before the ranking, which this statement cannot order")
            return res
        if any(r["mode"] == "grain" for r in lod_reg):
            res.coverage = REFUSED
            res.reason = ("an aggregate over a level-of-detail expression beside a value "
                          "computed across the visual's rows, with empty rows hidden")
            return res
        sql = _hide_blank_rows_after(sql, select, n_groups)
        res.rules_used.append("engine.blank_rows_hidden")
    def _with_wider(sql_: str) -> str:
        """The every-member statement with the value on an empty row of each measure that
        reads a wider context (`on_empty_ctx`): that context's own statement, grouped by the
        columns it keeps and joined to each row on them (NULL matching NULL), or one value."""
        if not on_empty_ctx:
            return sql_
        op = rules.operator("null_safe_eq", dialect)
        if op is None:
            raise CompileError(f"it joins the wider context to the rows, NULL matching NULL, "
                               f"which has no form for the {dialect} dialect")
        emit_ = op.get("emit") or {}
        tmpl = (emit_.get("dialect_templates") or {}).get(str(dialect).lower()) \
            or emit_["template"]
        gb = list(unit["group_by"])
        names = [(x.rsplit(" AS ", 1)[1] if " AS " in x else x.rsplit(".", 1)[-1]).strip()
                 for x in select[:n_groups]]
        gks = [_gkey(g, i) for i, g in enumerate(gb)]
        gcs = [_gcol(g, i) for i, g in enumerate(gb)]

        def outer(expr: str) -> str:
            for i, (k, c) in enumerate(zip(gks, gcs)):
                if expr == k:
                    return k.replace(c, f"w.{names[i]}") if c in k else f"w.{names[i]}"
            raise CompileError(f"a wider context kept by {expr!r}, which the rows do not show")
        extra, exprs, n = [], {}, 0
        for name, (esql, aggs) in on_empty_ctx.items():
            for a in aggs:
                n += 1
                if a["drop"]:
                    src_a, where_a = _rows_without(a["drop"])
                else:
                    src_a, where_a = src, list(dim_preds)
                body = f"FROM   {src_a} {alias}" + "".join(f"\n{j}" for j in row_joins)
                if where_a:
                    body += "\nWHERE  " + "\n  AND  ".join(where_a)
                body = body.replace("\n", "\n    ")
                if a["keep"]:
                    keys_ = ", ".join(f"{k} AS k{i}" for i, k in enumerate(a["keep"]))
                    on = "\n   AND ".join(tmpl.replace("{0}", f"e{n}.k{i}")
                                          .replace("{1}", outer(k))
                                          for i, k in enumerate(a["keep"]))
                    extra.append(f"LEFT JOIN (\n    SELECT {keys_}, {a['sql']} AS v\n    {body}"
                                 f"\n    GROUP BY {', '.join(a['keep'])}\n  ) e{n}\n    ON {on}")
                else:
                    extra.append(f"CROSS JOIN (\n    SELECT {a['sql']} AS v\n    {body}\n  ) e{n}")
                esql = esql.replace(f"__EMPTYAGG{a['n']}__", f"e{n}.v")
            exprs[name] = esql
        cols = names + [x.rsplit(" AS ", 1)[1].strip() for x in select[n_groups:]]
        sel = [f"CASE WHEN w.{_ROW_MARK} IS NULL THEN {exprs[c]} ELSE w.{c} END AS {c}" if c in exprs
               else f"w.{c}" for c in cols]
        res.rules_used.append("engine.value_on_empty_rows_wider")
        return ("SELECT " + ",\n       ".join(sel) + "\nFROM   (\n" + _indent(sql_)
                + "\n) w\n" + "\n".join(extra))

    def _on_empty_members(sql_: str) -> str:
        """The every-member statement with each measure's own value where the member has no row."""
        for name, empty in on_empty.items():
            sql_ = re.sub(rf"(?m)^(\s*)v\.{re.escape(name)}(,?)$",
                          lambda mm, e=empty, n=name: (f"{mm.group(1)}CASE WHEN v.{_ROW_MARK} IS NULL THEN {e} "
                                                       f"ELSE v.{n} END AS {n}{mm.group(2)}"), sql_, count=1)
        return (sql_.replace("SELECT ", f"SELECT v.{_ROW_MARK},\n       ", 1) if on_empty_ctx else sql_)

    if (on_empty or on_empty_ctx) and unit.get("blank_rows") != "shown":
        try:
            sql = _with_every_member(sql, select, n_groups, [_gcol(g, i) for i, g in
                                     enumerate(unit["group_by"])], src, alias,
                                     [j for j in plan.clauses if not j.startswith("__")],
                                     [p for p in dim_preds if p not in member_preds], rules,
                                     dialect, graph=list(model_graph or graph or []),
                                     members=member_preds, folded=set(folded))
        except CompileError as exc:
            res.coverage = REFUSED
            res.reason = (f"a measure not BLANK on an empty row makes the visual list every "
                          f"member of its grouping columns: {exc}")
            return res
        try:
            sql = _with_wider(_on_empty_members(sql))
        except CompileError as exc:
            res.coverage = REFUSED
            res.reason = (f"a measure not BLANK on an empty row makes the visual list every "
                          f"member of its grouping columns: {exc}")
            return res
        if unit.get("blank_rows") == "hidden" and len(select) > n_groups:
            sql = _hide_blank_rows_after(sql, select, n_groups)
            res.rules_used.append("engine.blank_rows_hidden")
        res.rules_used.append("engine.value_on_empty_rows")
    if unit.get("blank_rows") == "shown" and n_groups:
        try:
            if unit.get("top_n") and not top_done:
                raise CompileError("beside a Top N kept by the statement's LIMIT, whose "
                                   "members are ranked over the rows")
            # A Top N FILTER keeps the members a ranking keeps: a filter on the column's own
            # table, which narrows that table's members (and the fact's).
            sql = _with_every_member(sql, select, n_groups, [_gcol(g, i) for i, g in
                                     enumerate(unit["group_by"])], src, alias, joins,
                                     [p for p in dim_preds if p not in member_preds], rules,
                                     dialect, graph=list(model_graph or graph or []),
                                     members=member_preds, folded=set(folded))
        except CompileError as exc:
            res.coverage = REFUSED
            res.reason = f"the visual shows items with no data: {exc}"
            return res
        try:
            # A member with no rows shows the measure's value on an empty row there too.
            sql = _with_wider(_on_empty_members(sql))
        except CompileError as exc:
            res.coverage = REFUSED
            res.reason = f"the visual shows items with no data: {exc}"
            return res
        res.rules_used.append("engine.every_member")
    if unit.get("top_n") and not top_done:
        # A LIMIT with no ORDER BY returns ANY n rows: a different answer on every run. The
        # BI Top-N ranks by its measure, largest first; the order the file names wins.
        if unit.get("sort"):
            # The sort the BI file names is AUTHOR-CONTROLLED TEXT in the vendor's formula
            # language. It is compiled like a measure — never pasted into the statement —
            # and a sort the compiler cannot read refuses the unit: ordering by some other
            # measure returns a different n rows.
            try:
                order = _top_n_order(
                    str(unit["sort"]), unit, rules, alias, dialect, res, colmap, measures,
                    alias_of, group_expr=lambda n: next(
                        (_gkey(g, i) for i, g in enumerate(unit.get("group_by") or [])
                         if str(g).lower() == n), None))
            except CompileError as exc:
                res.coverage = REFUSED
                res.reason = (f"the Top {int(unit['top_n'])} ranks by {unit['sort']!r}, "
                              f"which does not compile ({exc}); ordering by another measure "
                              f"would return different rows")
                return res
            sql += f"\nORDER BY {order}"
            res.rules_used.append("engine.top_n_by_sort")
        elif ranked_by:
            sql += f"\nORDER BY {ranked_by} DESC"
            res.rules_used.append("engine.top_n_by_first_measure")
        else:
            res.coverage = REFUSED
            res.reason = (f"a Top {int(unit['top_n'])} with no measure to rank by: a LIMIT "
                          "without an order returns arbitrary rows")
            return res
        sql += "\n" + _limit(int(unit["top_n"]), dialect)

    grain = [r for r in lod_reg if r["mode"] == "grain"]
    if grain:
        # An aggregate over a FIXED or INCLUDE level of detail reads the view's rows at the
        # level of detail's dimensions too: a statement at that grain, aggregated again.
        try:
            if having or (unit.get("top_n") and not top_done):
                raise CompileError("beside a measure filter or a Top N kept by LIMIT")
            nse_row = rules.operator("null_safe_eq", dialect)
            nse_emit = (nse_row or {}).get("emit") or {}
            nse = ((nse_emit.get("dialect_templates") or {}).get(str(dialect).lower())
                   or nse_emit.get("template"))
            sql = _grain_statement(select, [_gcol(g, i) for i, g in
                                            enumerate(unit.get("group_by") or [])],
                                   grain, src, alias, joins, dim_preds, lod_sub, nse, dialect)
        except CompileError as exc:
            res.coverage = REFUSED
            res.reason = f"an aggregate over a level-of-detail expression: {exc}"
            return res
        res.rules_used.append("engine.tableau_lod_grain")
    if special["display"] and windowed:
        # Hidden members beside a calculation across the view's rows (a running sum, a percent
        # of total): their rows are computed with the others, then left out of the view.
        shown = [re.sub(rf"\b(?:{re.escape(alias)}|j\d+)\.", "h.", p)
                 for p in special["display"]]
        cols = ",\n       ".join(f"h.{_out_name(x)}" for x in select)
        sql = (f"SELECT {cols}\nFROM   (\n" + sql + "\n) h\nWHERE  "
               + "\n  AND  ".join(shown))
        res.rules_used.append("engine.hidden_members")
    for key, val in lod_sub.items():
        sql = sql.replace(key, val)
    try:
        sql = _expand_branches(sql, plan, rules, dialect)
    except CompileError as exc:
        res.coverage = REFUSED
        res.reason = str(exc)
        return res
    if unit.get("distinct_rows") and n_groups and not unit.get("measures") and not native \
            and not joins and not unit.get("top_n"):
        # A table of one table's columns only lists that table's BLANK member too when a
        # relationship into it has a key it lacks (seen live: from a second many-side table,
        # from an inactive relationship's empty keys, and through a chain: every product's
        # category exists, a sale's product does not, and the categories list a blank).
        test = _blank_member_test(source, list(model_graph or graph or []))
        kept_blank = [_blank_in(f) for f in unit.get("filters") or []]
        passes = all(k is True for k in kept_blank)
        if test and passes:
            nulls = ", ".join(f"NULL AS {_out_name(x)}" for x in select[:n_groups])
            sql = f"{sql}\nUNION\nSELECT {nulls}\nFROM   (SELECT 1 AS one) z\nWHERE  {test}"
            res.rules_used.append("engine.blank_member_of_a_table")
        elif test and None in kept_blank:
            res.gotchas.append("the table's blank member is not listed: a filter of the "
                               "visual whose test of a blank is not read here")

    if own_blank and n_groups and not windowed and not padded and not grain \
            and not unit.get("top_n") and not unit.get("distinct_rows"):
        test = _blank_member_test(source, list(model_graph or graph or []))
        kept_blank = [_blank_in(f) for f in unit.get("filters") or []]
        names = [_out_name(x) for x in select]
        if test and all(k is True for k in kept_blank) and len(set(names)) == len(names):
            # One blank row, as the visual shows one: where the table's own rows already
            # make a row of empty grouping values, the blank member is that row.
            cols = [f"NULL AS {n}" for n in names[:n_groups]] \
                + [f"{own_blank.get(n, 'NULL')} AS {n}" for n in names[n_groups:]]
            is_blank = " AND ".join(f"r_.{n} IS NULL" for n in names[:n_groups])
            some = " OR ".join(f"b_.{n} IS NOT NULL" for n in names[n_groups:])
            sql = (f"SELECT r_.*\nFROM   (\n{sql}\n) r_\nUNION ALL\nSELECT b_.*\nFROM   (\n"
                   f"SELECT {', '.join(cols)}\n) b_\nWHERE  ({test})\n  AND  ({some})"
                   f"\n  AND  NOT EXISTS (\nSELECT 1\nFROM   (\n{sql}\n) r_\nWHERE  {is_blank})")
            res.rules_used.append("engine.blank_member_value")
        elif test and None in kept_blank:
            res.gotchas.append("the table's blank member is not listed: a filter of the "
                               "visual whose test of a blank is not read here")
    if not n_groups and select and not windowed and not unit.get("top_n") \
            and not unit.get("distinct_rows") and all(
                _constant_item(x, alias, ctx.lookup_scalars) for x in select):
        # A card of measures that read no row (a constant, a parameter written in as its
        # value, a context test): one value, as the visual shows it, never one per row of the
        # table the statement would otherwise read.
        sql = "SELECT " + ",\n       ".join(select)
        res.rules_used.append("engine.constant_measure")
    res.sql = sql
    res.coverage = PARTIAL if (res.untranslatable or failed) else TRANSLATED
    if res.coverage == PARTIAL and not res.reason:
        # A partial with no failed measure: a declared construct outside the measures (a
        # filter that switches the view rather than the rows). Said, never left blank.
        res.reason = "; ".join(
            f"{g.get('construct')}: {g.get('why')}" if g.get("why") else str(g.get("construct"))
            for g in res.untranslatable)
    return res


def _lifted_joins(ctx: "_UnitContext", unit: dict, src: str, alias: str, joins: list[str],
                  preds: list[str], having: list[str], gkey, rules, dialect: str,
                  lods: list[dict]) -> list[str]:
    """The joins of each lifted table calculation (`ctx.lifts`): `lw<n>`, the statement's
    grouped rows (its FROM, WHERE, GROUP BY and HAVING) with the calculation's arguments as
    columns, the window over them, keyed by the grouping columns NULL matching NULL."""
    groups = list(unit.get("group_by") or [])
    if any((m.get("table_calc") or {}).get("pad") for m in unit.get("measures") or []):
        raise CompileError("on a densified crosstab (the empty cells are not grouped rows)")
    if any(r.get("mode") == "grain" for r in lods):
        raise CompileError("beside an aggregate over a level of detail read at its grain")
    keys = [gkey(g, i) for i, g in enumerate(groups)]
    op = rules.operator("null_safe_eq", dialect)
    emit = (op or {}).get("emit") or {}
    nse = (emit.get("dialect_templates") or {}).get(str(dialect).lower()) or emit.get("template")
    if groups and not nse:
        raise CompileError(f"its join on the grouping, NULL matching NULL, has no form for "
                           f"the {dialect} dialect")
    body = f"FROM   {src} {alias}" + "".join(f"\n{j}" for j in joins)
    if preds:
        body += "\nWHERE  " + "\n  AND  ".join(preds)
    if groups:
        body += "\nGROUP BY " + ", ".join(keys)
    if having:
        body += "\nHAVING " + "\n  AND  ".join(having)
    out = []
    for lift in ctx.lifts:
        n = lift["n"]
        cols = ([f"{k} AS k{i}" for i, k in enumerate(keys)]
                + [f"{a} AS a{i}" for i, a in enumerate(lift["args"])]
                + [f"{x} AS {name}" for name, x in lift["sorts"]])
        inner = "SELECT " + ",\n       ".join(cols) + "\n" + body
        if lift.get("recursive"):
            outer = _recursive_rows(lift["recursive"], inner, len(keys), len(lift["args"]),
                                    nse)
        else:
            outer = ("SELECT " + "".join(f"__q.k{i} AS k{i}, " for i in range(len(keys)))
                     + f"{lift['window']} AS v\nFROM   (\n" + _indent(inner) + "\n) __q")
        if keys:
            on = "\n   AND ".join(nse.replace("{0}", f"lw{n}.k{i}").replace("{1}", k)
                                   for i, k in enumerate(keys))
            out.append(f"LEFT JOIN (\n{_indent(outer)}\n) lw{n}\n    ON {on}")
        else:
            out.append(f"CROSS JOIN (\n{_indent(outer)}\n) lw{n}")
    return out


def _recursive_rows(rec: dict, inner: str, nkeys: int, nargs: int, nse: str | None) -> str:
    """The grouped rows (`inner`: k<i> the grouping, a<i> the formula's parts) numbered
    along the compute-using within each partition (`__b`), and the recursion over them
    (`__r`): the first row of each partition from its anchor, every next row from the row
    before (`__r.v`). One row per grouped row: k<i> and v."""
    ks = [f"k{i}" for i in range(nkeys)]
    part = [f"__q.k{p}" for p in rec["partition"]]
    pby = f"PARTITION BY {', '.join(part)} " if part else ""
    numbered = ("SELECT " + "".join(f"__q.{k}, " for k in ks)
                + "".join(f"__q.a{i}, " for i in range(nargs))
                + f"ROW_NUMBER() OVER ({pby}ORDER BY {rec['order']}) AS rn\n"
                + "FROM   (\n" + _indent(inner) + "\n) __q")
    carry = "".join(f"__b.{k}, " for k in ks)
    on = [f"__b.rn = __r.rn + 1"] + [
        (nse or "{0} = {1}").replace("{0}", f"__b.k{p}").replace("{1}", f"__r.k{p}")
        for p in rec["partition"]]
    # A dialect that caps a recursion's depth by default states its own cap on `__r`
    # (`recursion_clause`, e.g. MAX RECURSION LEVEL): one level per row of a partition.
    level = f" {rec['level']}" if rec.get("level") else ""
    text = (f"__b AS (\n{_indent(numbered)}\n), __r{level} AS (\n"
            f"    SELECT {carry}__b.rn, {rec['anchor']} AS v\n"
            f"    FROM   __b\n    WHERE  __b.rn = 1\n"
            f"    UNION ALL\n"
            f"    SELECT {carry}__b.rn, {rec['step']} AS v\n"
            f"    FROM   __r\n    JOIN   __b\n      ON " + "\n     AND ".join(on) + "\n)\n",
            "SELECT " + "".join(f"__r.{k} AS {k}, " for k in ks) + "__r.v AS v\nFROM   __r")
    if not rec.get("hoist"):
        return f"{rec['with']} {text[0]}{text[1]}"
    # A dialect that allows a WITH only at the top of a statement (`hoist`): the CTEs, named
    # for this recursion, are marked here and moved to the top (`_hoist_recursions`).
    n = rec["n"]
    named = [re.sub(r"\b__([br])\b", rf"__\g<1>{n}", t) for t in text]
    return f"/*__rec{n}__*/{named[0]}/*__sel{n}__*/{named[1]}/*__end{n}__*/"


def _hoist_recursions(sql: str, opener: str, suffix: str) -> str:
    """The recursions marked in `sql` (`_recursive_rows` with `hoist`) as CTEs at the top of
    the statement, each subquery reading its recursion's own CTE, and the statement's
    `suffix` (a dialect's recursion cap, e.g. OPTION (MAXRECURSION 0)) at its end."""
    defs: list[str] = []
    for m in list(re.finditer(r"/\*__rec(\d+)__\*/", sql)):
        n = m.group(1)
        start = sql.index(f"/*__rec{n}__*/")
        mid = sql.index(f"/*__sel{n}__*/", start)
        end = sql.index(f"/*__end{n}__*/", mid)
        defs.append(sql[start + len(f"/*__rec{n}__*/"):mid].rstrip())
        sql = sql[:start] + sql[mid + len(f"/*__sel{n}__*/"):end] + sql[end + len(f"/*__end{n}__*/"):]
    if not defs:
        return sql
    head = f"{opener} " + ",\n".join(defs)
    if re.match(r"(?is)^\s*WITH\s", sql):
        sql = head + ",\n" + re.sub(r"(?is)^\s*WITH\s+", "", sql, count=1)
    else:
        sql = head + "\n" + sql
    return sql + (f"\n{suffix}" if suffix else "")


def _labelled(expr: str, labels: list[dict], dialect: str | None) -> str:
    """A grouping column shown with its labels: each labelled value as its label, every
    other value as it is (as text, when a label makes the column text)."""
    whens = []
    for lab in labels:
        v = lab.get("value")
        test = f"{expr} IS NULL" if v is None else f"{expr} = {_literal(v, dialect)}"
        whens.append(f"WHEN {test} THEN {_quote(str(lab.get('label') or ''), dialect)}")
    numeric = any(lab.get("value") is not None and _number_like(lab["value"]) for lab in labels)
    rest = as_text(expr, dialect) if numeric else expr
    return "CASE " + " ".join(whens) + f" ELSE {rest} END"


def _out_name(item: str) -> str:
    """The column name a select item yields: its alias, else its column."""
    if " AS " in item:
        return item.rsplit(" AS ", 1)[1].strip()
    return item.rsplit(".", 1)[-1].strip()


def _blend_parts(unit: dict, source: str, columns: dict[str, set[str]]) -> dict | None:
    """The unit split at its BLEND edges (`kind: blend`, from the statement's table): the
    primary unit (every measure, filter and table but the blended ones) and, per secondary
    table, its unit: the measures that aggregate its columns and the filters on it, grouped
    by the links whose primary column the view groups by (the active links). None when no
    measure or filter reads a blended table."""
    tables = list(unit.get("warehouse_tables") or [])
    blends = [e for e in unit.get("join_graph") or [] if str(e.get("kind")) == "blend"]
    # The PRIMARY is the table the blend edges start from, wherever the unit lists it (a
    # view that shows only the secondary's measures lists the secondary first).
    starts = {_bare(e.get("from_table")) for e in blends
              if any(_bare(t) == _bare(e.get("from_table")) for t in tables)}
    if len(starts) == 1 and _bare(source) not in starts:
        source = next(t for t in tables if _bare(t) in starts)
    edges = [e for e in blends if _bare(e.get("from_table")) == _bare(source)]
    if not edges:
        return None
    src_cols = _columns_of(source, columns)
    gb = [str(g).lower() for g in unit.get("group_by") or []]
    gbt = list(unit.get("group_by_tables") or [])
    parts: dict[str, dict] = {}
    taken: set[int] = set()
    for sec in dict.fromkeys(e["to_table"] for e in edges):
        sec_cols = _columns_of(sec, columns)
        def on_secondary(m: dict) -> bool:
            # A shelf aggregate of a column only the secondary holds, or a calc of the
            # secondary's (every field its formula names is the secondary's alone).
            if not m.get("formula"):
                name = str(m.get("name") or "").lower()
                return name in sec_cols and name not in src_cols
            # A calc's pill carries a compute-using whether or not its formula calls a
            # table calculation; only one that calls one runs over the blended rows.
            refs = {r.lower() for r in re.findall(r"\[([^\[\]]+)\]", str(m["formula"]))}
            return bool(refs) and refs <= sec_cols and not refs & src_cols \
                and not (m.get("table_calc") and _calls_table_calc(str(m["formula"])))
        ms = [m for m in unit.get("measures") or [] if on_secondary(m)]
        # Its compute-using names the PRIMARY's view fields; a calc of the secondary that
        # calls no table calculation is a plain aggregate over the secondary's rows.
        sec_ms = [{k: v for k, v in m.items() if k != "table_calc"} for m in ms]
        fs = [f for f in unit.get("filters") or []
              if f.get("table") and _bare(f["table"]) == _bare(sec)]
        # A grouping column only the secondary holds: shown, never grouped by (its one value
        # per row of the primary, or '*').
        dims = [g for i, g in enumerate(unit.get("group_by") or [])
                if str(g).lower() in sec_cols and str(g).lower() not in src_cols
                and (not (i < len(gbt) and gbt[i]) or _bare(gbt[i]) == _bare(sec))]
        if not ms and not fs and not dims:
            continue
        links = []
        for e in edges:
            if e["to_table"] != sec:
                continue
            col = str(e.get("from_column") or "").lower()
            if col in gb:
                i = gb.index(col)
                hint = gbt[i] if i < len(gbt) else None
                if not hint or _bare(hint) == _bare(source):
                    links.append((unit["group_by"][i], str(e["to_column"])))
        parts[sec] = {"measures": sec_ms, "filters": fs, "links": links, "dims": dims}
        taken |= {id(x) for x in ms + fs}
    if not parts:
        return None
    blended = set(parts)
    shown = {str(g).lower() for p in parts.values() for g in p["dims"]}
    keep = [i for i, g in enumerate(unit.get("group_by") or []) if str(g).lower() not in shown]
    primary = dict(unit, measures=[m for m in unit.get("measures") or [] if id(m) not in taken],
                   filters=[f for f in unit.get("filters") or [] if id(f) not in taken],
                   group_by=[unit["group_by"][i] for i in keep],
                   group_by_tables=[gbt[i] if i < len(gbt) else None for i in keep]
                   if gbt else gbt,
                   warehouse_tables=[source] + [t for t in tables
                                                if t not in blended and t != source],
                   join_graph=[e for e in unit.get("join_graph") or []
                               if str(e.get("kind")) != "blend"])
    return {"primary": primary, "secondary": parts}


def _blend_statement(unit: dict, blended: dict, again, rules, dialect: str) -> Result:
    """A BLEND as one statement: the primary unit's rows (`p`), and each secondary table's
    measures aggregated over the active links under its own filters (`s1`, ...), LEFT JOINed
    on the links, NULL matching NULL (seen live: a NULL member of the primary gets the
    secondary's NULL member; a member only the secondary has is not shown). A filter on the
    secondary also drops the primary's rows whose links it leaves no row for (an inner join).
    A dimension of the secondary never splits the primary's rows: each shows its one value
    there, or '*' (`agg.single_value`). With no active link the secondary's one total row is
    beside every row (seen live)."""
    res = Result()
    primary = blended["primary"]
    gb = list(primary.get("group_by") or [])
    p_res = again(primary) if (gb or primary.get("measures")) else None
    if p_res is not None and not p_res.sql:
        return p_res
    op = rules.operator("null_safe_eq", dialect)
    if op is None:
        res.coverage = REFUSED
        res.reason = (f"a data blend joins the secondary on its links, NULL matching NULL, "
                      f"which has no form for {dialect}")
        return res
    emit = op.get("emit") or {}
    tmpl = (emit.get("dialect_templates") or {}).get(str(dialect).lower()) or emit["template"]
    names_of: dict[str, str] = {}
    froms: list[str] = []
    if p_res is not None:
        pg, pv = _leaf_names(p_res, primary)
        names_of.update({v: f"p.{v}" for v in pv})
        froms.append(f"(\n{p_res.sql}\n) p")
        for k in ("rules_used", "provisional_rules", "unknown", "untranslatable", "gotchas"):
            getattr(res, k).extend(getattr(p_res, k))
    for k, (sec, part) in enumerate(blended["secondary"].items(), start=1):
        links = part["links"]
        attrs = [{"name": d, "formula": None, "formula_language": None,
                  "aggregation": "single_value"} for d in part["dims"]]
        sub = dict(unit, measures=part["measures"] + attrs, filters=part["filters"],
                   warehouse_tables=[sec], join_graph=[],
                   group_by=[c for _g, c in links], group_by_tables=[sec for _ in links],
                   top_n=None, sort=None)
        sub.pop("totals", None)
        r = again(sub)
        if not r.sql:
            res.coverage = REFUSED
            res.reason = f"the blend's secondary table {sec}: {r.reason}"
            return res
        sg, sv = _leaf_names(r, sub)
        names_of.update({v: f"s{k}.{v}" for v in sv})
        if p_res is None:
            froms.append(f"(\n{r.sql}\n) s{k}")
        elif links:
            on = " AND ".join(tmpl.format(f"p.{pg[gb.index(g)]}", f"s{k}.{sg[i]}")
                              for i, (g, _c) in enumerate(links))
            # A filter on the secondary also leaves out the primary's rows whose links keep
            # no secondary row (seen live): the join keeps only linked rows then.
            kind = "INNER JOIN" if part["filters"] else "LEFT JOIN"
            froms.append(f"{kind} (\n{r.sql}\n) s{k} ON {on}")
        else:
            froms.append(f"CROSS JOIN (\n{r.sql}\n) s{k}")
        for x in ("rules_used", "provisional_rules", "unknown", "untranslatable", "gotchas"):
            getattr(res, x).extend(getattr(r, x))
    keyed = dict(zip([str(g).lower() for g in gb], pg if p_res is not None else []))
    keys = []
    for g in unit.get("group_by") or []:
        if str(g).lower() in keyed:
            keys.append(f"p.{keyed[str(g).lower()]}")
        elif _measure_alias(g) in names_of:
            keys.append(f"{names_of[_measure_alias(g)]} AS {g}")
    vals = [names_of[_measure_alias(m["name"])] + f" AS {_measure_alias(m['name'])}"
            for m in unit.get("measures") or [] if _measure_alias(m["name"]) in names_of]
    res.sql = "SELECT " + ",\n       ".join(keys + vals) + "\nFROM   " + "\n".join(froms)
    res.rules_used.append("engine.blend")
    res.coverage = PARTIAL if res.untranslatable else TRANSLATED
    return res


def _leaf_names(res: Result, unit: dict) -> tuple[list[str], list[str]]:
    """The output names of a compiled unit's grouping columns and of the measures it holds."""
    sql = res.sql or ""
    groups = [(_measure_alias(g) if re.search(rf"\bAS {re.escape(_measure_alias(g))}\b", sql)
               else _legal(str(g))) for g in unit.get("group_by") or []]
    vals = [_measure_alias(m["name"]) for m in unit.get("measures") or []
            if re.search(rf"\bAS {re.escape(_measure_alias(m['name']))}\b", sql)]
    return groups, vals


def _filtered_by(graph: list[dict], table: str) -> set[str]:
    """The tables whose filters reach `table` (it included): along active relationships from
    the one side to the many side, both ways where the relationship filters both ways, and
    along a many-to-many one (or one whose multiplicity the model does not state) from its
    `to` table to its `from` table, the direction the join plan walks it (`_plan_joins`)."""
    out, frontier = {_bare(table)}, [_bare(table)]
    while frontier:
        cur = frontier.pop()
        for e in graph:
            if e.get("is_active") is False \
                    or str(e.get("kind") or "relationship") in _NOT_WALKED:
                continue
            fs, ts = _card_ends(e.get("cardinality"))
            a, b = _bare(e.get("from_table")), _bare(e.get("to_table"))
            both = str(e.get("cross_filter") or "").lower() in ("both", "bothdirections")
            for near, far, near_end, far_end, forward in ((a, b, fs, ts, True),
                                                          (b, a, ts, fs, False)):
                if near != cur or far in out:
                    continue
                unstated = far_end is None or (far_end == "many" and near_end == "many")
                if far_end == "one" or both or (forward and unstated):
                    out.add(far)
                    frontier.append(far)
    return out


def _context_tested(formula: str, measures: dict[str, str] | None,
                    table_of: dict[str, str] | None) -> set[str]:
    """The warehouse tables (bare) whose context a DAX formula tests (`_CONTEXT_TESTS`),
    through the measures it names."""
    tmap = {k.lower(): v for k, v in (table_of or {}).items()}
    out: set[str] = set()
    try:
        toks = _expanded_tokens(formula, measures)
    except CompileError:
        return out
    for i, (k, v) in enumerate(toks):
        if not (k == "func" and v.upper() in _CONTEXT_TESTS and i + 1 < len(toks)
                and toks[i + 1][0] == "lparen"):
            continue
        end, args = _call_args(toks, i + 1)
        for ak, av in (args[0] if end is not None and args else []):
            t = None
            if ak in ("qualified", "quoted_qualified"):
                t = _table_ref(av)
            elif ak == "str" and av.startswith("'"):
                t = av[1:-1].replace("''", "'")
            elif ak == "func" and av.lower() in tmap:
                t = av
            phys = tmap.get(str(t or "").lower())
            if phys:
                out.add(_bare(phys))
    return out


def _detached_statement(unit: dict, plan: _JoinPlan, graph: list[dict], again,
                        measures: dict[str, str] | None = None,
                        table_of: dict[str, str] | None = None) -> Result:
    """A visual that groups by a column of a table its measures' rows do not reach in the
    direction filters flow (one-to-many against a single-direction relationship, or along an
    inactive one). That table filters nothing: every measure has the value of the rows the
    other columns and filters choose, beside EVERY member of the column (the members its own
    table's filters leave, its blank member included), as a grouping over unrelated tables
    crosses their members. A filter on such a table narrows only its members."""
    det = plan.detached
    gb, gbt = list(unit.get("group_by") or []), list(unit.get("group_by_tables") or [])

    def detached_at(col: str, hint: Any) -> str | None:
        hit = det.get(str(col).lower())
        if hit is None:
            return None
        if hint and hit[1] and _bare(hint) != _bare(hit[1]):
            return None
        return hit[0]
    leaf_gb: list = []
    leaf_gbt: list = []
    own: list = []
    for i, g in enumerate(gb):
        t = detached_at(g, gbt[i] if i < len(gbt) else None)
        if t is None:
            leaf_gb.append(g)
            leaf_gbt.append(gbt[i] if i < len(gbt) else None)
        else:
            own.append((i, g, t))
    on_table: dict[str, list[dict]] = {}
    leaf_filters = []
    for f in unit.get("filters") or []:
        t = detached_at(f.get("column"), f.get("table")) if f.get("column") else None
        if t is None:
            leaf_filters.append(f)
        else:
            on_table.setdefault(_bare(t), []).append(f)
    # A test of the visual's context (ISFILTERED, HASONEVALUE, ...) reads the grouping and
    # the filters the leaf statement is compiled without. That changes nothing for a table
    # the detached tables do not filter (the statement's own, by definition); for one they do
    # filter, the detached table itself included, the test would read a context without
    # them: refused by name.
    apart = {_bare(t) for _i, _g, t in own} | set(on_table)
    for m in unit.get("measures") or []:
        if m.get("formula_language") != "dax" or not m.get("formula"):
            continue
        for tested in sorted(_context_tested(m["formula"], measures, table_of)):
            if apart & _filtered_by(graph, tested):
                res = Result()
                res.coverage = REFUSED
                res.reason = (f"measure {m['name']!r} tests the context of {tested} (ISFILTERED, "
                              f"HASONEVALUE, SELECTEDVALUE and their kin) beside a column of "
                              f"{sorted(apart & _filtered_by(graph, tested))[0]}, which does "
                              f"not filter the measure's rows and is listed apart from them")
                return res
    leaf_unit = dict(unit, group_by=leaf_gb, filters=leaf_filters)
    leaf_unit.pop("group_by_tables", None)
    if any(leaf_gbt):
        leaf_unit["group_by_tables"] = leaf_gbt
    if unit.get("top_n"):
        res = Result()
        res.coverage = REFUSED
        res.reason = ("a Top N beside a column of a table that does not filter the measures: "
                      "the ranking would run over members that all share one value")
        return res
    leaf = again(leaf_unit)
    if not leaf.sql or not own:
        # Only filters on such tables: they choose no row of the measures.
        return leaf
    lgroups, lvals = _leaf_names(leaf, leaf_unit)
    parts, cols = [], {}
    tables = list(dict.fromkeys(t for _i, _g, t in own))
    for k, t in enumerate(tables):
        mine = [(i, g) for i, g, tt in own if tt == t]
        mu = {"unit_id": f"{unit.get('unit_id')}::members", "title": unit.get("title"),
              "measures": [], "group_by": [g for _i, g in mine],
              "group_by_tables": [t] * len(mine), "filters": on_table.get(_bare(t), []),
              "warehouse_tables": [t], "join_graph": []}
        m = again(mu)
        if not m.sql:
            return m
        body = m.sql
        blank = _blank_member_test(t, graph)
        if blank and f"FROM   {t} t" in body:
            # Its BLANK member: a row of the table with every column empty, kept by the
            # table's own filters as any row is.
            b = body.replace(f"FROM   {t} t",
                             f"FROM   (SELECT 1 AS one_) o_\nLEFT JOIN {t} t ON 1 = 0", 1)
            head, sep, tail = b.partition("\nGROUP BY")
            head += ("\n  AND  " if "\nWHERE  " in head else "\nWHERE  ") + f"({blank})"
            body = f"{body}\nUNION\n{head}{sep}{tail}"
        parts.append(f"(\n{body}\n) d{k}")
        for (i, g), name in zip(mine, _leaf_names(m, mu)[0]):
            cols[i] = f"d{k}.{name}"
    li = iter(lgroups)
    keys = [cols[i] if i in cols else f"v.{next(li)}" for i in range(len(gb))]
    sql = ("SELECT " + ",\n       ".join(keys + [f"v.{x}" for x in lvals])
           + "\nFROM   " + "\nCROSS JOIN ".join(parts)
           + "\nCROSS JOIN (\n" + leaf.sql + "\n) v")
    if lvals and unit.get("blank_rows") != "shown":
        sql += "\nWHERE  (" + "\n    OR ".join(f"v.{x} IS NOT NULL" for x in lvals) + ")"
    leaf.sql = sql
    leaf.rules_used = list(leaf.rules_used) + ["engine.detached_members"]
    return leaf


# Scalar functions a composite measure is computed through, over its parts' values.
_SCALAR_WRAPPERS = {"IF", "DIVIDE", "ISBLANK", "COALESCE", "ABS", "ROUND", "ROUNDUP",
                    "ROUNDDOWN", "TRUNC", "INT", "NOT", "AND", "OR", "SWITCH", "BLANK", "TRUE", "FALSE",
                    "IFERROR", "SIGN", "POWER", "SQRT", "MOD", "IF.EAGER", "DATEDIFF"}


def _projected_set_form(formula: str) -> dict | None:
    """A count over two projected, nonblank key columns, in the current filter context."""
    if "SELECTCOLUMNS" not in formula.upper():
        return None
    try:
        tokens = tokenize(formula)
    except CompileError:
        return None
    # Variables here stand for tables in this same context. Only a whole operand may be
    # replaced by its binding, never a variable under an iterator or CALCULATE.
    bindings = {}
    while tokens[:1] and tokens[0][1].upper() == "VAR":
        if len(tokens) < 5 or tokens[1][0] != "func" or tokens[2] != ("op", "="):
            return None
        end = next((i for i in range(3, len(tokens)) if tokens[i][0] == "func"
                    and tokens[i][1].upper() in ("VAR", "RETURN")), None)
        if end is None:
            return None
        name = tokens[1][1].lower()
        if name in bindings:
            return None
        bindings[name] = tokens[3:end]
        tokens = tokens[end:] if tokens[end][1].upper() == "VAR" else tokens[end + 1:]

    def call(t):
        if len(t) == 1 and t[0][0] == "func":
            t = bindings.get(t[0][1].lower(), t)
        head, inner = _call_head(t)
        return head, _split_top(inner)

    head, args = call(tokens)
    zero = head == "COALESCE" and len(args) == 2 and args[1] == [("num", "0")]
    if zero:
        head, args = call(args[0])
    if head != "COUNTROWS" or len(args) != 1:
        return None
    head, args = call(args[0])
    distinct = head == "DISTINCT" and len(args) == 1
    if distinct:
        head, args = call(args[0])
    if len(args) != 2 or head not in (("UNION", "INTERSECT", "EXCEPT") if distinct else ("UNION",)):
        return None
    sides = []
    for arg in args:
        fn, parts = call(arg)
        if fn != "SELECTCOLUMNS" or len(parts) != 3 or len(parts[1]) != 1 or not (
                parts[1][0][0] == "str" and parts[1][0][1].startswith('"')):
            return None
        key = parts[2]
        if len(key) != 1 or key[0][0] not in ("qualified", "quoted_qualified"):
            return None
        logical = _table_ref(key[0][1]).lower()
        fn, filters = call(parts[0])
        if fn != "FILTER" or len(filters) != 2 or len(filters[0]) != 1:
            return None
        kind, name = filters[0][0]
        if kind == "str" and name.startswith("'"):
            name = name[1:-1].replace("''", "'")
        elif kind != "func":
            return None
        pred = filters[1]
        if name.lower() != logical or not pred or pred[0][1].upper() != "NOT":
            return None
        blank, value = _call_head(_strip_parens(pred[1:]))
        if blank != "ISBLANK" or len(value) != 1 or value[0][1].lower() != key[0][1].lower():
            return None
        sides.append((logical, _column_ref(key[0][1]).lower()))
    return {"operation": head, "distinct": distinct, "zero": zero, "sides": sides}


def _projected_set_statement(unit, spec, rules, dialect, columns, table_of,
                             graph, types, renames, row_formulas, text_key) -> Result:
    """Append both fact projections, carrying the keys of their shared dimensions. The
    outer aggregate applies the visual's filters and grain before counting distinct keys.
    No join pairs the two fact tables, and a key seen in two periods counts once at a total."""
    refused = Result()
    refused.reason = ("projected set counts require like-typed stored keys and explicit "
                      "groups and filters on common, active many-to-one dimensions")
    groups = unit.get("group_by") or []
    group_tables = unit.get("group_by_tables") or []
    filters = unit.get("filters") or []
    if len(groups) != len(group_tables) or any(f.get("stage") != "dimension" for f in filters):
        return refused
    dimensions = list(dict.fromkeys([*group_tables, *(f.get("table") for f in filters)]))
    if None in dimensions or any(not d for d in dimensions):
        return refused
    virtual = "__projected_set_rows"
    if virtual in table_of or virtual in {_bare(t) for t in table_of.values()}:
        return refused
    queries, edges, key_types = [], [], []
    for side, (logical, key) in enumerate(spec["sides"]):
        home = table_of.get(logical)
        dtype = types.get((logical, key))
        if not home or not dtype or f"{logical}[{key}]" in row_formulas:
            return refused
        key_types.append(dtype.lower())
        col = renames.get((_bare(home), key), key)
        if col.lower() not in columns.get(home, set()):
            return refused
        selects = [f"p.{_legal(col)} AS member_key", f"{side} AS set_side"]
        side_edges = []
        for i, dim in enumerate(dimensions):
            links = [e for e in graph if e.get("from_table") == home and e.get("to_table") == dim
                     and e.get("is_active") is not False]
            if len(links) != 1:
                return refused
            edge = links[0]
            if _card_ends(edge.get("cardinality")) != ("many", "one") or edge.get("columns") or (
                    str(edge.get("cross_filter") or "single").lower() != "single"
                    or (edge.get("kind") or "relationship") != "relationship"):
                return refused
            fk = edge["from_column"]
            selects.append(f"p.{_legal(fk)} AS set_link_{i}")
            side_edges.append({"from_table": virtual, "from_column": f"set_link_{i}",
                               "to_table": dim, "to_column": edge["to_column"],
                               "cardinality": "M:1", "kind": "relationship", "is_active": True})
        if side and side_edges != edges:
            return refused
        edges = side_edges
        queries.append(f"SELECT {', '.join(selects)} FROM {home} p WHERE p.{_legal(col)} IS NOT NULL")
    if key_types[0] != key_types[1]:
        return refused
    key = f"{virtual}[member_key]"
    population = f"DISTINCTCOUNTNOBLANK({key})"
    if not spec["distinct"]:
        expr = f"COUNTROWS({virtual})"
    elif spec["operation"] == "UNION":
        expr = population
    else:
        # INTERSECT/EXCEPT keep duplicates from the left. Only their distinct results
        # were accepted above, so inclusion/exclusion counts precisely those keys.
        a, b = [f"COALESCE(CALCULATE({population}, {virtual}[set_side] = {i}), 0)"
                for i in range(2)]
        union = f"COALESCE({population}, 0)"
        count = f"{a} + {b} - {union}" if spec["operation"] == "INTERSECT" else f"{union} - {b}"
        expr = f"IF(({count}) > 0, ({count}), BLANK())"
    if spec["zero"]:
        expr = f"COALESCE({expr}, 0)"
    m = unit["measures"][0]
    sub = dict(unit, warehouse_tables=[virtual, *dimensions], join_graph=edges,
               measures=[dict(m, formula=expr)])
    schema = {"member_key", "set_side", *(e["from_column"] for e in edges)}
    result = _compile_unit(sub, rules, dialect, columns={**columns, virtual: schema},
                           table_of={**table_of, virtual: virtual}, model_graph=edges,
                           types={**types, (virtual, "member_key"): key_types[0],
                                  (virtual, "set_side"): "int64"}, text_key=text_key)
    if result.sql:
        from .units import _read_statements
        result.sql = _read_statements(result.sql, {virtual: "\nUNION ALL\n".join(queries)})
        result.rules_used.append("engine.dax_projected_set_count")
    return result


def _statement_form(formula: str, measures: dict[str, str], table_of: dict[str, str],
                    graph: list[dict], row_formulas: set[str], types: dict | None = None) -> bool:
    """Whether a formula compiles only as a statement of its own (a rank, a window, a member
    iterator, a filter up to a value of the row over the measure's own table)."""
    return bool(_projected_set_form(formula)
                or _own_bound_form(formula, measures, table_of, row_formulas, types)
                or _rank_form(formula, measures, table_of, row_formulas, graph=graph)
                or _window_form(formula, measures, table_of, row_formulas)
                or _member_grain(formula, measures, table_of, graph, row_formulas)
                or _treatas_form(formula, measures, table_of, graph))


def _treatas_columns(parts: list) -> tuple[str, str] | None:
    """The source and target column tokens of TREATAS(VALUES(T[c]), F[x]) or DISTINCT."""
    if len(parts) != 2 or len(parts[1]) != 1:
        return None
    head, values = _call_head(parts[0])
    if head not in ("VALUES", "DISTINCT") or len(values) != 1:
        return None
    if any(kind not in ("qualified", "quoted_qualified") or not _table_ref(token)
           for kind, token in (values[0], parts[1][0])):
        return None
    return values[0][1], parts[1][0][1]


def treatas_sources(formula: str, measures: dict[str, str]) -> set[str]:
    """Logical tables whose filtered members a TREATAS reads, including referenced measures."""
    toks = _expanded_tokens(formula, measures)
    sources = set()
    for i, (kind, token) in enumerate(toks):
        if kind == "func" and token.upper() == "TREATAS" and toks[i + 1:i + 2] == [("lparen", "(")]:
            _, args = _call_args(toks, i + 1)
            pair = _treatas_columns(args)
            if pair:
                sources.add(_table_ref(pair[0]).lower())
    return sources


def captured_key_sum(toks: list) -> tuple[str, str, str] | None:
    """A single VALUES variable used to intersect the related one-side key for a SUM."""
    toks = [(k, v.upper() if k == "func" else v) for k, v in toks]
    if len(toks) < 11 or toks[0] != ("func", "VAR") or toks[1][0] != "func" \
            or toks[2] != ("op", "=") or toks[3:5] != [("func", "VALUES"), ("lparen", "(")] \
            or toks[5][0] not in ("qualified", "quoted_qualified") \
            or toks[6:8] != [("rparen", ")"), ("func", "RETURN")]:
        return None
    head, body = _call_head(toks[8:])
    args = _split_top(body)
    if head != "CALCULATE" or len(args) != 2:
        return None
    agg, amount = _call_head(args[0])
    keep, inner = _call_head(args[1])
    treat, keys = _call_head(inner)
    pair = _split_top(keys)
    qualified = ("qualified", "quoted_qualified")
    if agg != "SUM" or len(amount) != 1 or amount[0][0] not in qualified \
            or keep != "KEEPFILTERS" or treat != "TREATAS" or len(pair) != 2 \
            or len(pair[0]) != 1 or pair[0][0][0] != "func" \
            or pair[0][0][1].lower() != toks[1][1].lower() \
            or len(pair[1]) != 1 or pair[1][0][0] not in qualified:
        return None
    fk, pk = toks[5][1], pair[1][0][1]
    if str(_table_ref(amount[0][1])).lower() != str(_table_ref(pk)).lower():
        return None
    return fk, pk, _text_of(args[0])


def _captured_related_keys(toks: list, table_of: dict, graph: list) -> dict | None:
    capture = captured_key_sum(toks)
    if capture is None:
        return None
    fk, pk, formula = capture
    detail = table_of.get(str(_table_ref(fk)).lower())
    parent = table_of.get(str(_table_ref(pk)).lower())
    if not detail or not parent or detail == parent:
        return None
    # A filter of the one side already restricts VALUES on the many side. With this
    # isolated relationship, intersecting its keys is the distinct join of the two sides.
    edges = [e for e in graph if {e.get("from_table"), e.get("to_table")} & {detail, parent}]
    if not edges or not all(e.get("from_table") == detail and e.get("to_table") == parent
                            and _card_ends(e.get("cardinality")) == ("many", "one")
                            and str(e.get("cross_filter") or "single").lower() == "single"
                            and e.get("is_active", True) and not e.get("columns")
                            and e.get("kind", "relationship") == "relationship" for e in edges):
        return None
    return {"capture": (fk, pk), "edge_keys": {(str(e["from_column"]).lower(),
                                                str(e["to_column"]).lower()) for e in edges},
            "formula": formula, "detail": detail, "parent": parent}


def _treatas_form(formula: str, measures: dict[str, str], table_of: dict[str, str],
                  graph: list[dict], depth: int = 0) -> dict | None:
    """`CALCULATE(e, TREATAS(VALUES(T[c]), F[x]), ...)` where T is a table no relationship of
    the model touches (a target table at another grain): {formula, edges, members, over}, or
    None. The formula is the CALCULATE without its TREATAS arguments; each becomes a virtual
    relationship F[x] -> T[c] (`edges`) that only this measure joins along, and T's members are
    always joined (`members`): seen live, the measure reads the rows whose F[x] is one of the
    values T holds in the row's context (its grouping and its own filters; a blank value
    matches the blank), and it replaces the visual's filter on F[x] (`over`)."""
    try:
        toks = _strip_parens(tokenize(formula or ""))
    except CompileError:
        return None
    if len(toks) == 1 and toks[0][0] == "col" and depth < 8:
        key = _column_ref(toks[0][1]).lower()
        if key in measures:
            return _treatas_form(measures[key], measures, table_of, graph, depth + 1)
        return None
    if toks and toks[0][0] == "func" and toks[0][1].upper() == "VAR":
        return _captured_related_keys(toks, table_of, graph)
    head, inner = _call_head(toks)
    if head != "CALCULATE":
        return None
    parts = _split_top(inner)
    tmap = {k.lower(): v for k, v in table_of.items()}
    touched = {_bare(e.get(k)) for e in graph or [] for k in ("from_table", "to_table")}
    keep, edges, members, over = [parts[0]], [], [], []
    for arg in parts[1:]:
        th, tin = _call_head(arg)
        if th != "TREATAS":
            keep.append(arg)
            continue
        pair = _treatas_columns(_split_top(tin))
        if not pair:
            return None
        src, dst = pair
        t_phys = tmap.get(_table_ref(src).lower())
        f_phys = tmap.get(_table_ref(dst).lower())
        if not t_phys or not f_phys or _bare(t_phys) in touched \
                or _bare(t_phys) == _bare(f_phys):
            return None
        c, x = _column_ref(src), _column_ref(dst)
        edges.append({"from_table": f_phys, "from_column": x, "to_table": t_phys,
                      "to_column": c, "cardinality": "M:M", "kind": "relationship",
                      "is_active": True, "join_type": "inner",
                      "name": f"TREATAS {_bare(t_phys)}.{c} -> {_bare(f_phys)}.{x}"})
        members.append((c, t_phys))
        over.append((x, f_phys))
    if not edges:
        return None
    body = keep[0] if len(keep) == 1 else (
        [("func", "CALCULATE"), ("lparen", "(")]
        + [t for i, a in enumerate(keep) for t in ([("comma", ",")] if i else []) + a]
        + [("rparen", ")")])
    return {"formula": _text_of(body), "edges": edges, "members": members, "over": over}


def _captured_key_statement(unit, measure, form, again, renames, types, text_key, rules,
                            dialect) -> Result:
    """Sum one-side amounts after joining the visible key sets at each visual group."""
    res = Result()
    detail, parent = form["detail"], form["parent"]
    keys = {}
    model = {}
    for table, token in zip((detail, parent), form["capture"]):
        model[table] = str(_table_ref(token)).lower()
        col = _column_ref(token).lower()
        keys[table] = renames.get((_bare(table), col), col)
    if form["edge_keys"] != {(keys[detail].lower(), keys[parent].lower())}:
        res.reason = "the captured and target columns are not this relationship's keys"
        return res

    # Separate each table's own grouping columns and filters before the join. A group
    # containing a detail key several times contributes one parent amount for that key.
    groups = list(unit.get("group_by") or [])
    homes = list(unit.get("group_by_tables") or [])
    filters = list(unit.get("filters") or [])
    if groups and unit.get("blank_rows") == "shown":
        res.reason = "showing empty groups of a captured key set requires the group's full domain"
        return res
    if len(groups) != len(homes) or any(t not in keys for t in homes) or any(
            f.get("table") not in keys or not f.get("column")
            or isinstance(f.get("value"), dict) or f.get("stage", "dimension") != "dimension" for f in filters):
        res.reason = "a grouping or filter of the captured key set has no single table"
        return res
    eq = rules.operator("null_safe_eq", dialect)
    if not eq:
        res.reason = f"no blank-safe comparison for a captured key in {dialect}"
        return res
    template = eq["emit"].get("dialect_templates", {}).get(dialect) or eq["emit"]["template"]

    def folded(table, col):
        return text_key and re.match(r"(?i)^(string|text|varchar|char|nvarchar|nchar)\b",
                                     types.get((model[table], col.lower())) or "")

    def key_expr(table, expr, col):
        return _Parser._text_key(expr) if folded(table, col) else expr

    sides, join_keys, names = {}, {}, {}
    for table, alias in ((detail, "k"), (parent, "v")):
        original = [g for g, t in zip(groups, homes) if t == table]
        key = keys[table]
        local = list(dict.fromkeys([*original, key]))
        values = [] if table == detail else [{**measure, "formula": form["formula"]}]
        sub = dict(unit, group_by=local, group_by_tables=[table] * len(local),
                   measures=values, filters=[f for f in filters if f["table"] == table],
                   warehouse_tables=[table], totals=[], top_n=None, sort=None)
        r = again(sub)
        if not r.sql or r.coverage != TRANSLATED:
            res.reason = r.reason or "the complete captured key population could not be compiled"
            return res
        res.rules_used += r.rules_used
        res.gotchas += r.gotchas
        group_cols, value_cols = _leaf_names(r, sub)
        out = dict(zip(local, group_cols))
        key_col = _legal(out[key])
        key_model = _column_ref(form["capture"][0 if table == detail else 1])
        join_keys[table] = key_expr(table, f"{alias}.{key_col}", key_model)
        for g in original:
            names[table, g] = _legal(out[g])
        sides[table] = r.sql
        if table == parent:
            if len(value_cols) != 1:
                res.reason = "the related amount did not compile"
                return res
            amount = f"v.{value_cols[0]}"
    output, group_keys = [], []
    for g, table in zip(groups, homes):
        col = names[table, g]
        expr = ("k." if table == detail else "v.") + col
        group_keys.append(key_expr(table, expr, g))
        output.append((f"MIN({expr})" if folded(table, g) else expr) + f" AS {col}")
    output.append(f"SUM({amount}) AS {_measure_alias(measure['name'])}")
    on = template.format(join_keys[detail], join_keys[parent])
    res.sql = ("SELECT " + ", ".join(output) + "\nFROM (\n" + sides[detail] + "\n) k"
               + "\nINNER JOIN (\n" + sides[parent] + "\n) v ON " + on)
    if groups:
        res.sql += "\nGROUP BY " + ", ".join(group_keys)
        if unit.get("blank_rows") == "hidden":
            res.sql += f"\nHAVING SUM({amount}) IS NOT NULL"
    res.coverage = TRANSLATED
    res.rules_used.append("engine.dax_treatas_table")
    return res


def _treatas_statement(unit: dict, m: dict, tr: dict, again, *, renames=None,
                       types=None, text_key=False, rules=None, dialect=None) -> Result:
    """One measure of `_treatas_form` as a statement: the unit with the measure's virtual
    relationships added to its graph, the target tables' members always joined (inner, a
    blank matching a blank), and the visual's filters on the replaced columns taken off."""
    if tr.get("capture"):
        return _captured_key_statement(unit, m, tr, again, renames or {}, types or {},
                                       text_key, rules, dialect)
    if len({_bare(t) for _c, t in tr["members"]}) < len(tr["members"]):
        res = Result()
        res.reason = (f"measure {m['name']!r}: two TREATAS of one table's columns in one "
                      f"CALCULATE are each a set of their own (every pair of their values, not "
                      f"the table's rows), which one join of the table's members does not hold")
        return res
    over = {(str(x).lower(), _bare(t)) for x, t in tr["over"]}
    gb = [str(g).lower() for g in unit.get("group_by") or []]
    gbt = list(unit.get("group_by_tables") or [])
    tables = list(unit.get("warehouse_tables") or [])
    grouped = [i for i, g in enumerate(gb)
               if (g, _bare(gbt[i] if i < len(gbt) and gbt[i] else tables[0])) in over]
    if grouped:
        # The visual groups by a column TREATAS replaces: the measure has the value of the
        # row's other columns beside every member of it the visual lists (seen live: every
        # channel row shows the same value; a filter on the channel leaves its members).
        ug = dict(unit, group_by=[g for i, g in enumerate(unit["group_by"]) if i not in grouped],
                  totals=[])
        if gbt:
            ug["group_by_tables"] = [t for i, t in enumerate(gbt) if i not in grouped]
        r = _treatas_statement(ug, m, tr, again)
        if not r.sql:
            return r
        mu = dict(unit, measures=[], totals=[], top_n=None,
                  group_by=[unit["group_by"][i] for i in grouped])
        if gbt:
            mu["group_by_tables"] = [gbt[i] for i in grouped]
        mem = again(mu)
        if not mem.sql:
            return mem
        lg, lv = _leaf_names(r, ug)
        mg = _leaf_names(mem, mu)[0]
        li, mi = iter(lg), iter(mg)
        keys = [f"d.{next(mi)}" if i in grouped else f"v.{next(li)}" for i in range(len(gb))]
        r.sql = ("SELECT " + ",\n       ".join(
            [f"{k} AS {_out_name(k.split('.', 1)[1])}" for k in keys] + [f"v.{x}" for x in lv])
            + "\nFROM   (\n" + _indent(mem.sql) + "\n) d\nCROSS JOIN (\n" + _indent(r.sql)
            + "\n) v" + ("\nWHERE  (" + "\n    OR ".join(f"v.{x} IS NOT NULL" for x in lv)
                          + ")" if lv else ""))
        r.rules_used.append("engine.detached_members")
        return r

    def replaced(f: dict) -> bool:
        return bool(f.get("column")) and (str(f["column"]).lower(), _bare(
            f.get("table") or tables[0])) in over
    homes = [t for t in dict.fromkeys(e["from_table"] for e in tr["edges"])]
    sub = dict(unit, measures=[{**m, "formula": tr["formula"]}],
               filters=[f for f in unit.get("filters") or [] if not replaced(f)],
               join_graph=list(unit.get("join_graph") or []) + tr["edges"],
               warehouse_tables=homes + [t for t in dict.fromkeys(
                   tables + [t for _c, t in tr["members"]]) if t not in homes],
               member_joins=[{"column": c, "table": t} for c, t in tr["members"]])
    r = again(sub)
    if r.sql:
        r.rules_used.append("engine.dax_treatas_table")
        r.gotchas.append(
            f"{m['name']}: TREATAS of "
            + ", ".join(f"{_bare(t)}.{c}" for c, t in tr["members"])
            + ": the rows whose "
            + ", ".join(f"{_bare(t)}.{x}" for x, t in tr["over"])
            + " is one of the values that table holds in the row's context (a blank matches "
              "a blank); the visual's own filter on that column is replaced")
    return r


# Tests of the visual's context: they read which values a column has in the row's context, not
# the rows of its table, so a measure whose only reference to a table is one of these does not
# aggregate that table (`_row_tokens`).
_CONTEXT_TESTS = {"SELECTEDVALUE", "HASONEVALUE", "ISFILTERED", "ISINSCOPE", "ISCROSSFILTERED"}


def _row_tokens(toks: list) -> list:
    """`toks` as far as they name the tables whose rows they aggregate: without the arguments
    of context tests or a RELATED lookup on the current row, and without a CALCULATE
    filter argument
    (a filter on a dimension's column is read through the relationship from the table the
    expression aggregates, not as rows of the dimension)."""
    out, i = [], 0
    while i < len(toks):
        k, v = toks[i]
        if k == "func" and i + 1 < len(toks) and toks[i + 1][0] == "lparen":
            up = v.upper()
            if up == "RELATED":
                end, args = _call_args(toks, i + 1)
                if end is not None and len(args) == 1 and len(args[0]) == 1 \
                        and args[0][0][0] in ("qualified", "quoted_qualified"):
                    i = end + 1
                    continue
            if up in _CONTEXT_TESTS or up in ("CALCULATE", "CALCULATETABLE"):
                end, args = _call_args(toks, i + 1)
                if end is not None:
                    if up not in _CONTEXT_TESTS and args:
                        out += [toks[i], toks[i + 1]] + _row_tokens(args[0]) + [toks[end]]
                    i = end + 1
                    continue
        out.append(toks[i])
        i += 1
    return out


def _tables_read(formula: str, measures: dict[str, str], table_of: dict[str, str],
                 rows_only: bool = False) -> set[str]:
    """The warehouse tables (bare) a DAX formula's columns and table names read, through
    the measures it names; with `rows_only`, those whose ROWS it reads (a context test such
    as SELECTEDVALUE reads none)."""
    tmap = {k.lower(): v for k, v in table_of.items()}
    out: set[str] = set()
    try:
        toks = _expanded_tokens(formula, measures)
    except CompileError:
        return out
    if rows_only:
        toks = _row_tokens(toks)
    for k, v in toks:
        t = None
        if k in ("qualified", "quoted_qualified"):
            t = _table_ref(v)
        elif k == "str" and v.startswith("'"):
            t = v[1:-1].replace("''", "'")
        elif k == "func" and v.lower() in tmap:
            t = v
        phys = tmap.get(str(t or "").lower())
        if phys:
            out.add(_bare(phys))
    return out


# Aggregates a composite measure's part may compute over another table than the statement's.
_FOREIGN_AGGREGATES = {"MIN", "MAX", "SUM", "AVERAGE", "COUNT", "COUNTA", "COUNTROWS",
                       "DISTINCTCOUNT", "DISTINCTCOUNTNOBLANK", "COUNTBLANK", "SUMX",
                       "AVERAGEX", "MINX", "MAXX", "COUNTX", "CALCULATE", "FIRSTDATE",
                       "LASTDATE"}


def _inline_vars(toks: list) -> list | None:
    """`VAR a = e1 VAR b = e2 RETURN body` as `body` with each variable replaced by its
    parenthesised expression, where that is the same measure: every use of a variable is
    outside any function that changes the context it is evaluated in (only scalar wrappers,
    `_SCALAR_WRAPPERS`, lie between it and the top). A variable is evaluated where it is
    defined, so inside a CALCULATE or an iterator its value would change, and that formula
    is None. A formula without variables is returned as it is."""
    if not toks or toks[0] != ("func", "VAR"):
        return toks
    vars_: dict[str, list] = {}

    def subst(t: list) -> list | None:
        out, stack = [], []
        for i, (k, v) in enumerate(t):
            nxt = t[i + 1] if i + 1 < len(t) else None
            if k == "func" and nxt is not None and nxt[0] == "lparen":
                stack.append(v.upper())
                out.append((k, v))
                continue
            if k == "lparen" and (not out or out[-1][0] != "func"):
                stack.append("(")
            elif k == "rparen" and stack:
                stack.pop()
            if k == "func" and v.upper() in vars_:
                if any(f not in _SCALAR_WRAPPERS and f != "(" for f in stack):
                    return None
                out += [("lparen", "(")] + vars_[v.upper()] + [("rparen", ")")]
                continue
            out.append((k, v))
        return out
    i, n = 0, len(toks)
    while i < n and toks[i] == ("func", "VAR"):
        if i + 2 >= n or toks[i + 1][0] != "func" or toks[i + 2] != ("op", "="):
            return None
        name, j, depth = toks[i + 1][1].upper(), i + 3, 0
        while j < n:
            k, _v = toks[j]
            if k == "lparen":
                depth += 1
            elif k == "rparen":
                depth -= 1
            elif depth == 0 and toks[j] in (("func", "VAR"), ("func", "RETURN")):
                break
            j += 1
        expr = subst(toks[i + 3:j])
        if expr is None or not expr:
            return None
        vars_[name] = expr
        i = j
    if i >= n or toks[i] != ("func", "RETURN"):
        return None
    return subst(toks[i + 1:])


def _filter_reaches(filter_tables: set[str], target: str, graph: list[dict]) -> bool:
    """Whether a filter on any of `filter_tables` (bare) filters `target`'s rows: along active
    relationships from the one side to the many side, both ways where one filters both."""
    seen, todo = {_bare(target)}, [_bare(target)]
    while todo:
        cur = todo.pop()
        for e in graph:
            if e.get("is_active") is False or str(e.get("kind") or "") in _NOT_WALKED:
                continue
            fs, ts = _card_ends(e.get("cardinality"))
            a, b = _bare(e.get("from_table")), _bare(e.get("to_table"))
            both = str(e.get("cross_filter") or "").lower() in ("both", "bothdirections")
            for near, far, far_end in ((a, b, ts), (b, a, fs)):
                if near == cur and (far_end == "one" or both) and far not in seen:
                    seen.add(far)
                    todo.append(far)
    return bool(seen & {_bare(t) for t in filter_tables})


def _distributed(toks: list, measures: dict[str, str], table_of: dict[str, str],
                 graph: list[dict]) -> list:
    """`CALCULATE(expr, filters)` whose `expr` is scalar wrappers and operators over leaves (a
    measure, an aggregate, a literal) as `expr` with each leaf in its own `CALCULATE(leaf,
    filters)`: a scalar function does not read the context, so the two are the same measure,
    and the leaves can then be read over different tables (`_composite_form`). A filter that
    does not reach a leaf's table (no relationship carries it there) is not given to that
    leaf: in DAX it filters nothing there either. Anything else is returned as it is."""
    head, inner = _call_head(toks)
    if head != "CALCULATE":
        return toks
    args = _split_top(inner)
    if len(args) < 2:
        return toks
    expr, filters = args[0], args[1:]
    if any(k in ("qualified", "quoted_qualified") or (k == "func" and v.upper() == "VAR")
           for k, v in expr):
        return toks
    ftabs = [_tables_read(_text_of(f), measures, table_of) for f in filters]

    def wrap(leaf: list) -> list:
        own = _tables_read(_text_of(leaf), measures, table_of, rows_only=True)
        keep = [f for f, ft in zip(filters, ftabs)
                if not (len(own) == 1 and ft and graph
                        and not _filter_reaches(ft, next(iter(own)), graph))]
        if not keep:
            return leaf
        out = [("func", "CALCULATE"), ("lparen", "(")] + leaf
        for f in keep:
            out += [("comma", ",")] + f
        return out + [("rparen", ")")]

    def walk(t: list) -> list | None:
        out, i = [], 0
        while i < len(t):
            k, v = t[i]
            if k == "func" and i + 1 < len(t) and t[i + 1][0] == "lparen":
                end, fargs = _call_args(t, i + 1)
                if end is None:
                    return None
                if v.upper() in _SCALAR_WRAPPERS:
                    out += [t[i], t[i + 1]]
                    for j, a in enumerate(fargs):
                        w = walk(a)
                        if w is None:
                            return None
                        out += ([("comma", ",")] if j else []) + w
                    out.append(("rparen", ")"))
                else:
                    out += wrap(t[i:end + 1])
                i = end + 1
                continue
            if k == "col":
                out += wrap([t[i]])
            else:
                out.append(t[i])
            i += 1
        return out
    done = walk(expr)
    return done if done is not None else toks


def _composite_form(formula: str, measures: dict[str, str], table_of: dict[str, str],
                    graph: list[dict], row_formulas: set[str], home: str | None = None,
                    types: dict | None = None, also=None) -> tuple[list, list[str]] | None:
    """A measure that is a scalar expression over parts, at least one of which compiles only
    as a statement of its own: (the expression's tokens with each part replaced by a
    `[__part<k>]` reference, each part's formula). None for any other formula (a top-level
    form, one with a variable or a bare column, or one whose parts are all plain).

    With `home` (the statement's table), a part that aggregates ONE other table only
    (`MIN(Date[Date])` beside a measure of the fact) is such a part too: in DAX it is that
    table's aggregate in the row's context, which a statement over that table computes
    (`_measure_homes`), joined on the visual's rows."""
    try:
        toks = _strip_parens(tokenize(formula or ""))
    except CompileError:
        return None
    if _statement_form(formula, measures, table_of, graph, row_formulas, types):
        return None
    toks = _without_bound_variables(formula, measures, table_of, row_formulas, types) or toks
    if home is not None and len(_tables_read(formula, measures, table_of, rows_only=True)) < 2:
        home = None
    if home is not None:
        # A measure over two fact tables is as often written with variables or inside one
        # CALCULATE (`VAR v = [Sales] - [Budget] RETURN ...`, `CALCULATE(DIVIDE([Orders],
        # [Sessions]), filter)`) as plainly; both are rewritten to the plain form where that
        # is the same measure (`_inline_vars`, `_distributed`).
        toks = _inline_vars(toks)
        if toks is None:
            return None
        toks = _distributed(toks, measures, table_of, graph)
    parts: list[str] = []
    expanding: list[str] = []

    def several(f: str) -> bool:
        return len(_tables_read(f, measures, table_of, rows_only=True)) >= 2

    def expanded(t: list) -> list | None:
        """Inline a supported composite so its window or cross-table aggregates are
        compiled as statements before the outer scalar expression reads their values."""
        if len(t) == 1 and t[0][0] == "col":
            key = _column_ref(t[0][1]).lower()
            if key not in measures or key in row_formulas or key in expanding or len(expanding) > 8:
                return None
            if home is None and "ISINSCOPE" not in measures[key].upper():
                return None
            try:
                inner = _strip_parens(tokenize(measures[key]))
            except CompileError:
                return None
            if home is not None and several(measures[key]):
                inner = _inline_vars(inner)
                if inner is None:
                    return None
                inner = _distributed(inner, measures, table_of, graph)
            else:
                # An outer expression may refer to a previous/rolling value which is
                # blank outside the visual's axis. Keep its IF and scope test around
                # the window result, including on a total where the test is false.
                head, body = _call_head(inner)
                args = _split_top(body) if head == "IF" else []
                if (len(args) != 2 or _call_head(args[0])[0] != "ISINSCOPE"
                        or not _window_form(_text_of(args[1]), measures, table_of, row_formulas)):
                    return None
            expanding.append(key)
            try:
                w = walk(inner)
            finally:
                expanding.pop()
            return None if w is None else [("lparen", "(")] + w + [("rparen", ")")]
        if home is None:
            return None
        head, inner = _call_head(t)
        if head != "CALCULATE" or not several(_text_of(t)):
            return None
        args = _split_top(inner)
        if len(args) < 2:
            return None
        body = []
        for k, v in args[0]:
            if k == "col":
                key = _column_ref(v).lower()
                if key in measures and key not in row_formulas and several(measures[key]):
                    try:
                        sub = _inline_vars(_strip_parens(tokenize(measures[key])))
                    except CompileError:
                        return None
                    if sub is None:
                        return None
                    body += [("lparen", "(")] + sub + [("rparen", ")")]
                    continue
            body.append((k, v))
        new = [("func", "CALCULATE"), ("lparen", "(")] + body
        for f in args[1:]:
            new += [("comma", ",")] + f
        new.append(("rparen", ")"))
        dist = _distributed(new, measures, table_of, graph)
        if _call_head(dist)[0] == "CALCULATE":
            return None
        w = walk(dist)
        return None if w is None else [("lparen", "(")] + w + [("rparen", ")")]

    # A relationship modifier changes the rows read by the operand enclosing it.
    # Compare the same typed endpoint/direction specifications as the join planner.
    tmap = {k.lower(): v for k, v in table_of.items()}

    def relationships(f: str) -> frozenset:
        return _relationship_spec({"formula_language": "dax", "formula": f},
                                  measures, tmap, "", []) or frozenset()

    def own_statement(f: str) -> bool:
        if _statement_form(f, measures, table_of, graph, row_formulas, types):
            return True
        if home is None:
            return False
        # An aggregate (or a measure) of one other table's rows; a context test such as
        # HASONEVALUE reads no rows and stays in the statement.
        try:
            ft = _strip_parens(tokenize(f))
        except CompileError:
            return False
        fh = _call_head(ft)[0]
        agg = (fh in _FOREIGN_AGGREGATES or (len(ft) == 1 and ft[0][0] == "col")
               or (ft and ft[0] == ("func", "VAR")) or fh in _SCALAR_WRAPPERS)
        read = _tables_read(f, measures, table_of, rows_only=True)
        return agg and len(read) == 1 and _bare(home) not in read

    def walk(t: list) -> list | None:
        out, i = [], 0
        while i < len(t):
            k, v = t[i]
            if k == "func" and i + 1 < len(t) and t[i + 1][0] == "lparen":
                end, args = _call_args(t, i + 1)
                if end is None:
                    return None
                up = v.upper()
                scalar_minmax = up in ("MIN", "MAX") and len(args) == 2
                if up in _SCALAR_WRAPPERS or scalar_minmax:
                    out += [t[i], t[i + 1]]
                    for j, a in enumerate(args):
                        w = walk(a)
                        if w is None:
                            return None
                        if j:
                            out.append(("comma", ","))
                        out += w
                    out.append(("rparen", ")"))
                else:
                    ex = expanded(t[i:end + 1])
                    if ex is not None:
                        out += ex
                    else:
                        parts.append(_text_of(t[i:end + 1]))
                        out.append(("col", f"[__part{len(parts) - 1}]"))
                i = end + 1
                continue
            if k == "lparen" and t[i + 1:i + 2] == [("func", "VAR")]:
                # A CALCULATE with the variables of its filters (`_without_bound_variables`).
                end, _args = _call_args(t, i)
                if end is None:
                    return None
                parts.append(_text_of(t[i + 1:end]))
                out.append(("col", f"[__part{len(parts) - 1}]"))
                i = end + 1
                continue
            if k == "func" and v.upper() in ("VAR", "RETURN"):
                return None
            if k in ("qualified", "quoted_qualified"):
                return None
            if k == "col":
                key = _column_ref(v).lower()
                if key not in measures or key in row_formulas:
                    return None
                ex = expanded([t[i]])
                if (ex is None and key not in expanding and len(expanding) < 9
                        and graph and relationships(measures[key])):
                    # A referenced scalar can itself contain operands with different
                    # relationships. Walk its expression, keeping aggregates and CALCULATE
                    # calls intact so their contexts stay local.
                    try:
                        inner = _strip_parens(tokenize(measures[key]))
                    except CompileError:
                        return None
                    start = len(parts)
                    expanding.append(key)
                    try:
                        nested = walk(inner)
                    finally:
                        expanding.pop()
                    if nested is None:
                        del parts[start:]
                    else:
                        ex = [("lparen", "(")] + nested + [("rparen", ")")]
                if ex is not None:
                    out += ex
                    i += 1
                    continue
                parts.append(measures[key])
                out.append(("col", f"[__part{len(parts) - 1}]"))
                i += 1
                continue
            out.append(t[i])
            i += 1
        return out
    outer = walk(toks)
    if outer is None:
        return None
    if any(own_statement(f) for f in parts) or also is not None and parts and also(outer, parts):
        return outer, parts
    if graph and len(parts) > 1 and len({relationships(f) for f in parts}) > 1:
        return outer, parts
    return None


def _kind_of_value(formula: str, measures: dict[str, str], types: dict, depth: int = 0) -> str | None:
    """The type of a DAX aggregate's value (`num`, `date`, `str`), or None where the formula
    does not show it: what a BLANK it gives is compared as."""
    try:
        toks = _strip_parens(tokenize(formula or ""))
    except CompileError:
        return None
    head, inner = _call_head(toks)
    if len(toks) == 1 and toks[0][0] == "col" and depth < 8:
        return _kind_of_value(measures.get(_column_ref(toks[0][1]).lower(), ""), measures, types, depth + 1)
    args = _split_top(inner) if inner else []
    if head in ("CALCULATE", "COALESCE") and args:
        return _kind_of_value(_text_of(args[0]), measures, types, depth + 1)
    if head in ("COUNTROWS", "COUNT", "COUNTA", "COUNTX", "DISTINCTCOUNT", "DISTINCTCOUNTNOBLANK", "SUM",
                "DIVIDE", "DATEDIFF", "AVERAGE", "AVERAGEX", "SUMX", "MEDIAN", "MEDIANX", "RANKX") \
            or not head and any(k == "op" and v in "*/" for k, v in toks):
        return "num"
    if head in ("MAXX", "MINX") and len(args) == 2:
        return _kind_of_value(_text_of(args[1]), measures, types, depth + 1)
    if head in ("MIN", "MAX", "FIRSTDATE", "LASTDATE") and len(args) == 1 and len(args[0]) == 1 \
            and args[0][0][0] in ("qualified", "quoted_qualified"):
        ref = args[0][0][1]
        kind = str(types.get((str(_table_ref(ref) or "").lower(), _column_ref(ref).lower())) or "")
        return next((k for k, pat in (("num", r"int|double|decimal|number|float|currency"), ("date", r"date|time"),
                                      ("str", r"string|text|varchar|char")) if re.match(f"(?i){pat}", kind)), None)
    return None


def _reads_other_dates(formula: str, measures: dict[str, str]) -> bool:
    """Whether a part is computed over other dates than the row's: its statement has a row only
    where those dates have one."""
    words = {v.upper() for k, v in _expanded_tokens(formula, measures) if k == "func"}
    return bool(words & {*_DATE_SETS, "TOTALYTD", "TOTALQTD", "TOTALMTD"}) or {"CALCULATE", "MAX"} <= words


def _has_value_on_blanks(outer: list, rules, dialect: str) -> bool:
    """Whether a composite measure's expression is anything but BLANK where each of its parts is."""
    text = _text_of([t for k, v in outer for t in (
        [("func", "BLANK"), ("lparen", "("), ("rparen", ")")] if k == "col" and v.startswith("[__part") else [(k, v)])])
    try:
        import sqlglot  # noqa: PLC0415
        return _const(sqlglot.parse_one(compile_expression(text, "dax", rules, "j", dialect)[0], read=dialect)) is not None
    except (CompileError, _NotConstant, ValueError):
        return False


def _division_of(formula: str, measures: dict[str, str]) -> str:
    """`division_in` for a formula: DIVIDE and an average are finite, and `/` may not be."""
    tokens = _expanded_tokens(formula, measures)
    divides = ("op", "/") in tokens
    return " / " * (divides or any(k == "func" and v.upper().startswith(("DIVIDE", "AVERAGE")) for k, v in tokens)) + "'Infinity'" * divides


def _composite_statement(unit: dict, measures: dict[str, str], table_of: dict[str, str],
                         graph: list[dict], row_formulas: set[str], again, rules,
                         dialect: str, *, windows_only: bool = False, types=None) -> Result | None:
    """The unit with each composite measure (`_composite_form`) split into its parts: the
    parts compiled as measures of their own (joined on the visual's rows), then each
    composite's expression over its parts' values, row by row with DAX's blank rules. A row
    where every measure the visual shows is blank is left out, as the visual leaves it out."""
    comps: dict[str, tuple[list, list[str]]] = {}
    lists_members = (unit.get("blank_rows") == "hidden" and bool(unit.get("group_by"))
                     and not unit.get("member_iterator"))
    for m in unit.get("measures") or []:
        if m.get("formula_language") == "dax" and m.get("formula"):
            c = _composite_form(m["formula"], measures, table_of, graph, row_formulas,
                                home=(unit.get("warehouse_tables") or [None])[0], types=types,
                                also=(lambda outer, parts: any(_reads_other_dates(f, measures) for f in parts)
                                      and _has_value_on_blanks(outer, rules, dialect)) if lists_members else None)
            if c is not None and (not windows_only or any(
                    _window_form(part, measures, table_of, row_formulas) for part in c[1])):
                comps[m["name"]] = c
    if not comps:
        return None
    inner: list[dict] = [m for m in unit.get("measures") or [] if m["name"] not in comps]
    names: dict[str, list[str]] = {}
    for n, (_outer, parts) in comps.items():
        names[n] = []
        for k, f in enumerate(parts):
            pname = f"__{_measure_alias(n)}_part{k}"
            names[n].append(pname)
            inner.append({"name": pname, "formula": f, "formula_language": "dax",
                          "aggregation": None})
    sub = dict(unit, measures=inner)
    r = again(sub)
    if r.coverage == REFUSED or not r.sql:
        return r
    if lists_members and any(_has_value_on_blanks(outer, rules, dialect) for outer, _parts in comps.values()):
        # COALESCE(..., 0), or an IF with an else: the visual then lists every member, those with
        # nothing in any part too. A measure that is blank everywhere lists them.
        blank = {"name": "every member", "formula": "BLANK ( )", "formula_language": "dax", "aggregation": None}
        every = dict(unit, measures=[blank], blank_rows="shown")
        sub = dict(sub, measures=[*inner, blank])
        r = _joined_statements(sub, [(dict(unit, measures=inner), r), (every, again(every))], rules, dialect)
        if r.coverage == REFUSED or not r.sql:
            return r
    groups, vals = _leaf_names(r, sub)
    cols = [f"j.{g} AS {g}" if g != _out_name(g) else f"j.{g}" for g in groups]
    shown = []
    # ONLY WHAT THE INNER STATEMENT PRODUCES IS READ. A measure (or a composite's part) the
    # inner statement left out, with its gap named there, has no column in it: selecting
    # `j.<it>` anyway made the warehouse refuse the WHOLE statement (an invalid identifier),
    # every compiled measure with it. The measure, and a composite reading such a part, are
    # left out here too, each with its reason.
    have = set(vals)
    left: list[str] = []
    for m in unit.get("measures") or []:
        alias = _measure_alias(m["name"])
        if m["name"] in comps:
            missing = [k for k, pname in enumerate(names[m["name"]])
                       if _measure_alias(pname) not in have]
            if missing:
                why = (f"it reads {comps[m['name']][1][missing[0]]!r}, which the statement "
                       f"does not compile")
                r.untranslatable.append({"construct": "measure reading a part left out",
                                         "in_measure": m["name"], "why": why})
                left.append(f"measure {m['name']!r}: {why}")
                continue
        elif alias not in have:
            continue
        if m["name"] in comps:
            outer, _parts = comps[m["name"]]
            text = _text_of(outer)
            for k, pname in enumerate(names[m["name"]]):
                text = text.replace(f"[__part{k}]", f"[{_measure_alias(pname)}]")
            kinds = {f"j.{_measure_alias(pname)}": _kind_of_value(part, measures, types or {})
                     for pname, part in zip(names[m["name"]], _parts)}
            try:
                expr, p = compile_expression(text, "dax", rules, "j", dialect,
                                             {k: v for k, v in kinds.items() if v},
                                             {f"j.{_measure_alias(pname)}": _division_of(part, measures) for pname, part in zip(names[m["name"]], _parts)})
            except CompileError as exc:
                res = Result()
                res.reason = f"measure {m['name']!r}: {exc}"
                return res
            r.rules_used += list(p.used)
            cols.append(f"{expr} AS {alias}")
        else:
            cols.append(f"j.{alias}")
        shown.append(cols[-1].rsplit(" AS ", 1)[0])
    if left:
        r.reason = "; ".join([x for x in [r.reason] if x] + left)
        r.coverage = PARTIAL
    if not shown:
        res = Result()
        res.reason = r.reason or "no measure of the unit compiled"
        res.untranslatable = list(r.untranslatable)
        res.unknown = list(r.unknown)
        return res
    body = "\n".join("    " + ln if ln.strip() else ln for ln in r.sql.splitlines())
    r.sql = ("SELECT " + ",\n       ".join(cols) + f"\nFROM   (\n{body}\n) j"
             + ("\nWHERE  " + "\n    OR ".join(f"({e}) IS NOT NULL" for e in shown)
                if shown else ""))
    r.rules_used.append("engine.dax_composite_measure")
    r.totals = []
    return r


# The name of the mark on a row that the statement read from the fact's own rows.
_ROW_MARK = "row_of_its_own"


def _constant_item(item: str, alias: str, lookup_scalars=()) -> bool:
    """Whether one select item reads no row of the statement: no column of any alias, no
    aggregate, or subquery correlated to that row. A literal lookup reads its own table."""
    expr = item.rsplit(" AS ", 1)[0] if " AS " in item else item
    for lookup in lookup_scalars:
        expr = expr.replace(lookup, "0")
    if re.search(r"\b[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_\"]", expr) or "SELECT" in expr.upper() \
            or "__" in expr:
        # A column, a subquery, or a placeholder another statement fills (`__LODAGG1__`).
        return False
    return not re.search(r"\b(SUM|COUNT|AVG|MIN|MAX|MEDIAN|STDDEV\w*|VAR\w*|LISTAGG|"
                         r"ARRAY_AGG|ANY_VALUE|BOOL_\w+)\s*\(", expr, re.I)


def _crossfilter_count(measure: dict, table_of: dict, types: dict, renames: dict,
                       columns: dict) -> tuple[dict, dict] | None:
    """Plan the literal filter of a scalar CALCULATE(COUNTROWS(T), CROSSFILTER(...), T2[c] = "v")
    as a statement filter. The join planner applies it at the related table without multiplying
    T's rows, or leaves T unfiltered when the modified relationship cannot carry it."""
    if measure.get("formula_language") != "dax":
        return None
    head, inner = _call_head(_expanded_tokens(measure.get("formula") or "", None))
    args = _split_top(inner)
    if head != "CALCULATE" or len(args) != 3:
        return None
    count, table = _call_head(args[0])
    if count != "COUNTROWS" or len(table) != 1 or table[0][0] not in ("func", "str"):
        return None
    cross, predicate = args[1:]
    if _call_head(predicate)[0] == "CROSSFILTER":
        cross, predicate = predicate, cross
    if _call_head(cross)[0] != "CROSSFILTER" or len(predicate) != 3:
        return None
    (kind, ref), op, (lit, val) = predicate
    if kind not in ("qualified", "quoted_qualified") or op != ("op", "=") or (
            lit != "str" or not val.startswith('"')):
        return None
    model = str(_table_ref(ref)).lower()
    col = _column_ref(ref).lower()
    if not (physical := table_of.get(model)) or not re.match(
            r"(?i)^(string|text|varchar|char|nvarchar|nchar)\b", types.get((model, col), "")):
        return None
    literal = val[1:-1].replace('""', '"')
    # Empty text in DAX matches BLANK.
    if not literal or literal != literal.rstrip():
        return None
    column = renames.get((_bare(physical), col), _column_ref(ref))
    if column.lower() not in columns.get(physical, set()):
        return None
    return ({**measure, "formula": f"CALCULATE({_text_of(args[0])}, {_text_of(cross)})"},
            {"column": column, "table": physical, "op": "eq", "value": Text(literal)})


def _counts_source_values(measure: dict, source: str, measures, table_of) -> bool:
    """A direct COUNTROWS(VALUES(column)) of the statement's own table."""
    if measure.get("formula_language") != "dax":
        return False
    toks = _strip_parens(_expanded_tokens(measure.get("formula") or "", measures))
    outer, arg = _call_head(toks)
    inner, col = _call_head(_strip_parens(arg))
    if outer != "COUNTROWS" or inner != "VALUES" or len(col) != 1 or col[0][0] not in (
            "qualified", "quoted_qualified"):
        return False
    name = str(_table_ref(col[0][1]) or "").lower()
    return _bare((table_of or {}).get(name, name)) == _bare(source)


def _has_its_row(r: Result, dialect: str) -> bool:
    """Whether a card's statement gives its row in any case. One that leaves a blank out gives none, and a CROSS JOIN with
    none loses the other numbers of the card."""
    if r.sql.startswith("WITH ") and "engine.dax_filter_context" in r.rules_used:
        return True                 # context.py starts a card from its one row
    import sqlglot  # noqa: PLC0415 - loaded by A3 already
    import sqlglot.expressions as E  # noqa: PLC0415
    def sure(query):
        if not isinstance(query, E.Select) or query.args.get("group") or query.args.get("having"):
            return False
        source = query.find(E.From)
        if not source or any(a.find_ancestor(E.Select, E.Window) is query for p in query.expressions for a in p.find_all(E.AggFunc)):
            return True
        return not query.args.get("where") and sure(source.this.unnest()) and all(
            join.side == "LEFT" or join.kind == "CROSS" and sure(join.this.unnest()) for join in query.args.get("joins") or [])
    try:
        return sure(sqlglot.parse_one(r.sql, read=dialect).unnest())
    except sqlglot.errors.SqlglotError:
        return False


def _joined_statements(unit: dict, parts: list[tuple[dict, Result]], rules,
                       dialect: str) -> Result:
    """Measures that join the tables differently (USERELATIONSHIP, CROSSFILTER) are one
    statement each, over the same grouping and filters; their rows are joined on the grouping
    columns, NULL matching NULL, keeping a row any of them has (a visual lists a row where any
    value is not blank)."""
    if len(parts) == 1:
        return parts[0][1]
    res = Result()
    op = rules.operator("null_safe_eq", dialect)
    if op is None or dialect == "sqlite" and unit.get("group_by"):      # a FULL JOIN, which SQLite has since version 3.39 only
        res.coverage = REFUSED
        res.reason = (f"measures joining the tables along different relationships are joined "
                      f"on their rows, NULL matching NULL, which has no form for {dialect}")
        return res
    emit = op.get("emit") or {}
    tmpl = (emit.get("dialect_templates") or {}).get(str(dialect).lower()) or emit["template"]
    gb = list(unit.get("group_by") or [])
    names_of: dict[str, str] = {}
    key_names: list[str] = []
    froms, keyexprs = [], [[] for _ in gb]
    loose = not gb and not all(_has_its_row(r, dialect) for _, r in parts if r.sql)
    for k, (sub, r) in enumerate(parts):
        if not r.sql:
            res.coverage = REFUSED
            res.reason = r.reason
            res.untranslatable = list(r.untranslatable)
            return res
        groups, vals = _leaf_names(r, sub)
        for v in vals:
            names_of[v] = f"s{k}.{v}"
        if k == 0:
            key_names = groups
            froms.append(f"(SELECT 1 AS one) o\nLEFT JOIN (\n{r.sql}\n) s{k} ON 1 = 1" if loose else f"(\n{r.sql}\n) s{k}")
        else:
            on = " AND ".join(tmpl.format(f"s{k}.{groups[i]}",
                                          "COALESCE(" + ", ".join(keyexprs[i]) + ")"
                                          if len(keyexprs[i]) > 1 else keyexprs[i][0])
                              for i in range(len(gb)))
            froms.append(f"FULL OUTER JOIN (\n{r.sql}\n) s{k} ON {on}" if gb else
                         f"LEFT JOIN (\n{r.sql}\n) s{k} ON 1 = 1" if loose else
                         f"CROSS JOIN (\n{r.sql}\n) s{k}")
        for i in range(len(gb)):
            keyexprs[i].append(f"s{k}.{groups[i]}")
        res.rules_used += r.rules_used
        res.provisional_rules += r.provisional_rules
        res.unknown += r.unknown
        res.untranslatable += r.untranslatable
    keys = [(f"COALESCE({', '.join(x)})" if len(x) > 1 else x[0])
            + f" AS {name}" for x, name in zip(keyexprs, key_names)]
    vals = [names_of[_measure_alias(m["name"])] + f" AS {_measure_alias(m['name'])}"
            for m in unit.get("measures") or [] if _measure_alias(m["name"]) in names_of]
    res.sql = "SELECT " + ",\n       ".join(keys + vals) + "\nFROM   " + "\n".join(froms)
    res.rules_used.append("engine.statements_per_relationship")
    failed = [r.reason for _s, r in parts if r.reason]
    res.coverage = PARTIAL if (res.untranslatable or failed) else TRANSLATED
    res.reason = "; ".join(failed) if failed else ""
    return res


_ITERATORS = ("SUMX", "AVERAGEX", "MINX", "MAXX", "COUNTX")


def _text_of(toks: list) -> str:
    return " ".join(v for _k, v in toks)


def _strip_parens(toks: list) -> list:
    while len(toks) >= 2 and toks[0][0] == "lparen" and toks[-1][0] == "rparen" \
            and _call_args([("func", "X")] + toks, 1)[0] == len(toks):
        toks = toks[1:-1]
    return toks


# Functions whose value does not depend on the filter context (no table, no column).
_CONTEXT_FREE_FUNCS = {"BLANK", "TRUE", "FALSE", "IF", "DIVIDE", "COALESCE", "ABS", "ROUND",
                       "ROUNDUP", "ROUNDDOWN", "TRUNC", "INT", "POWER", "SQRT", "VAR", "RETURN", "NOT",
                       "AND", "OR", "SWITCH", "DATE", "MOD", "SIGN", "EXP", "LN", "LOG"}


def _context_free(key: str, measures: dict[str, str], language: str,
                  seen: tuple = ()) -> bool:
    """Whether measure `key` is the same in every filter context: no column, table or
    aggregate in it or in a measure it names (a constant, such as a parameter written in as
    its value). Inside a row iterator such a measure needs no context transition."""
    formula = measures.get(key)
    if formula is None or key in seen:
        return False
    try:
        toks = _tokens(formula, language)
    except CompileError:
        return False
    for i, (k, v) in enumerate(toks):
        if k in ("qualified", "quoted_qualified"):
            return False
        if k == "col":
            if not _context_free(_column_ref(v).lower(), measures, language, seen + (key,)):
                return False
        elif k == "func":
            nxt = toks[i + 1][0] if i + 1 < len(toks) else None
            if v.upper() not in _CONTEXT_FREE_FUNCS and nxt == "lparen":
                return False
        elif k == "str" and v.startswith("'"):
            return False
    return True


def _not_row_level(toks: list, measures: dict[str, str], row_formulas: set[str]) -> bool:
    """Whether an iterator's expression computes over other rows than the iterated one: a
    measure (a context transition), an aggregate, a CALCULATE or RELATEDTABLE."""
    for k, v in toks:
        if k == "col" and _column_ref(v).lower() in measures \
                and _column_ref(v).lower() not in row_formulas \
                and not _context_free(_column_ref(v).lower(), measures, "dax"):
            return True
        if k == "func" and v.upper() in ("RELATEDTABLE", "CALCULATE", "COUNTROWS", "SUM",
                                         "AVERAGE", "MIN", "MAX", "COUNT", "DISTINCTCOUNT",
                                         "SUMX", "AVERAGEX", "MINX", "MAXX", "COUNTX"):
            return True
    return False


class _NoTransition(CompileError):
    """A member iterator whose expression aggregates with no context transition: refused by
    name for the measure it is in, never compiled as if CALCULATE were there."""


class _RowValueUnplaced(_NoTransition):
    """A member iterator's test or value reads a column of the iterated row whose one value
    per member is not certain: refused by name for the measure it is in."""


# Functions that only compute over the values given them, so a column read inside them is
# still the iterated row's own value.
_ROW_SCALAR_FUNCS = (_CONTEXT_FREE_FUNCS - {"VAR", "RETURN"}) | {"ISBLANK", "YEAR", "MONTH",
                                                                 "DAY", "QUARTER"}


def _member_row_values(toks: list, phys: str, tmap: dict[str, str], own: set[str],
                       whole: bool, head: str) -> list:
    """An iterator's per-member test or value with each bare column of the iterated table
    (`'Date'[Year] = 2024` in `FILTER('Date', ...)`) read as the member's one value, MIN of it.

    The per-member statement groups the rows by the members' keys, where a bare column is
    not grouped and SQL rejects it. Each member has one value of such a column when the
    column is the key itself (`own`: VALUES' column, a text one grouped by its folded key),
    or when the key is unique (`whole`: the one end of every relationship ending on it), so
    MIN of it is that value. A column read inside an aggregate, an iterator or a
    CALCULATE is over other rows and left as it is."""
    out, stack = [], []
    for i, (k, v) in enumerate(toks):
        if k == "lparen":
            prev = toks[i - 1] if i else None
            stack.append(prev[1].upper() if prev and prev[0] == "func" else "(")
        elif k == "rparen" and stack:
            stack.pop()
        if k in ("qualified", "quoted_qualified") \
                and _bare(tmap.get(str(_table_ref(v) or "").lower()) or "") == _bare(phys) \
                and all(f == "(" or f in _ROW_SCALAR_FUNCS for f in stack):
            if not (whole or _column_ref(v).lower() in own):
                raise _RowValueUnplaced(
                    f"{head} over {_bare(phys)} reads {v.strip()} of each member, and the "
                    f"members' key is not known to be unique (the one end of a relationship), "
                    f"so the member's one value of it is not certain")
            out += [("func", "MIN"), ("lparen", "("), (k, v), ("rparen", ")")]
            continue
        out.append((k, v))
    return out


# What reads a row iterator's row as a filter (a context transition): a CALCULATE, and
# RELATEDTABLE (a CALCULATETABLE). A measure reference is a `col` token, not a call.
_TRANSITIONS = {"CALCULATE", "CALCULATETABLE", "RELATEDTABLE"}
_PLAIN_AGGREGATES = {"SUM", "AVERAGE", "COUNT", "COUNTA", "COUNTBLANK", "COUNTROWS",
                     "DISTINCTCOUNT", "DISTINCTCOUNTNOBLANK", "MIN", "MAX"}


def _untransitioned_aggregate(toks: list, unfiltered=lambda args: False) -> str | None:
    """The first aggregate in an iterator's expression that no context transition wraps
    (`SUMX(Customer, SUM(Sales[Quantity]))`), or None. Such an aggregate is evaluated in the
    filter context the iterator runs in, not the row's: every row adds the same whole total
    (Power BI's own answer). Compiling it per member would read it as if CALCULATE were
    there. An iterator nested in it counts too, unless it iterates a RELATEDTABLE.

    `unfiltered(args)` says that no member filters the rows an aggregate reads
    (`MIN('Date'[Date])` while the customers of the sales are iterated): its value is then the
    same per member as in the iterator's own context, so it is compiled per member as well."""
    i = 0
    while i < len(toks):
        k, v = toks[i]
        call = k == "func" and i + 1 < len(toks) and toks[i + 1][0] == "lparen"
        if not call:
            i += 1
            continue
        up = v.upper()
        end, args = _call_args(toks, i + 1)
        if end is None:
            return None
        if up in _TRANSITIONS:
            i = end + 1
            continue
        if up in ("MIN", "MAX") and len(args) != 1:
            i += 2                                    # MIN(a, b): a scalar, not an aggregate
            continue
        related = bool(args) and _call_head(args[0])[0] in _TRANSITIONS
        if (up in _PLAIN_AGGREGATES or up in _ITERATORS and args) and not related:
            if not unfiltered(args):
                return up
            i = end + 1
            continue
        i += 2
    return None


def _with_the_row_s_aggregates(toks: list, column: list, unfiltered) -> tuple[list, bool]:
    """A test with each MIN or MAX in it that no context transition wraps written as
    `CALCULATE(MIN(...), ALL(column))`, where `column` holds the members iterated, and whether
    there was one. The same value where the visual neither shows nor filters that column."""
    out, i, found = [], 0, False
    while i < len(toks):
        call = toks[i][0] == "func" and toks[i + 1:i + 2] and toks[i + 1][0] == "lparen"
        end, args = _call_args(toks, i + 1) if call else (None, [])
        word = toks[i][1].upper() if call else ""
        if end is not None and (word in _TRANSITIONS or word in ("MIN", "MAX") and len(args) == 1):
            whole = toks[i:end + 1]
            if word not in _TRANSITIONS and not unfiltered(args) and args[0][0][0] in ("qualified", "quoted_qualified"):
                whole = [("func", "CALCULATE"), ("lparen", "("), *whole, ("comma", ","), ("func", "ALL"), ("lparen", "("),
                         *column, ("rparen", ")"), ("rparen", ")")]
                found = True
            out += whole
            i = end + 1
            continue
        out.append(toks[i])
        i += 1
    return out, found


def _plain_iteration(table: list, expr: list | None) -> tuple[list, list | None]:
    """`MAXX(ADDCOLUMNS(VALUES(T[c]), "r", [Sales]), [r])` as MAXX(VALUES(T[c]), [Sales]): a
    column added to the rows is its expression on each row. SUMMARIZE evaluates one in the filter
    context of its group, as CALCULATE does."""
    head, inner = _call_head(table)
    parts = _split_top(inner) if head in ("ADDCOLUMNS", "SUMMARIZE") else []
    first = next((i for i, p in enumerate(parts) if len(p) == 1 and p[0][0] == "str" and p[0][1].startswith('"')), None)
    if not first or expr is None or (len(parts) - first) % 2:
        return table, expr
    added = {}
    for name, value in zip(parts[first::2], parts[first + 1::2]):
        if len(name) != 1 or name[0][0] != "str" or not name[0][1].startswith('"'):
            return table, expr
        value = value if head == "ADDCOLUMNS" else [("func", "CALCULATE"), ("lparen", "("), *value, ("rparen", ")")]
        added[name[0][1][1:-1].lower()] = [("lparen", "("), *value, ("rparen", ")")]
    if head == "ADDCOLUMNS" and first != 1:
        return table, expr
    out = [t for k, v in expr for t in (added.get(_column_ref(v).lower(), [(k, v)]) if k == "col" else [(k, v)])]
    rest = parts[0] if head == "ADDCOLUMNS" else (
        [("func", head), ("lparen", "(")] + [t for i, p in enumerate(parts[:first]) for t in ([("comma", ",")] if i else []) + p]
        + [("rparen", ")")])
    return _plain_iteration(rest, _strip_parens(out))


def _own_vars(toks: list, table_of: dict[str, str]) -> list | None:
    """`VAR first = MIN('Date'[Date]) RETURN COUNTROWS(FILTER(..., ... >= first))` with each
    variable that is one aggregate of one column written where it is read. Read in a row of an
    iterator the aggregate has the value it has outside, for no row filters it without a CALCULATE;
    one read inside a CALCULATE's expression has not, and the block is left as it is."""
    if not toks or toks[0] != ("func", "VAR"):
        return toks
    found: dict[str, list] = {}
    i = 0
    while toks[i:i + 1] == [("func", "VAR")]:
        body = toks[i + 3:i + 7]
        if (len(body) != 4 or toks[i + 1][0] != "func" or toks[i + 2] != ("op", "=")
                or body[0][0] != "func" or body[0][1].upper() not in ("MIN", "MAX") or body[1][0] != "lparen"
                or body[2][0] not in ("qualified", "quoted_qualified") or body[3][0] != "rparen"
                or toks[i + 7:i + 8] not in ([("func", "VAR")], [("func", "RETURN")])):
            return toks
        found[toks[i + 1][1].upper()] = body
        i += 7
    rest = toks[i + 1:]
    out, stack = [], []
    for j, (k, v) in enumerate(rest):
        if k == "lparen":
            stack.append([rest[j - 1][1].upper() if j and rest[j - 1][0] == "func" else "", 0])
        elif k == "rparen" and stack:
            stack.pop()
        elif k == "comma" and stack:
            stack[-1][1] += 1
        if k == "func" and v.upper() in found and rest[j + 1:j + 2] != [("lparen", "(")]:
            if any(f in ("CALCULATE", "CALCULATETABLE") and n == 0 for f, n in stack):
                return toks
            out += found[v.upper()]
            continue
        out.append((k, v))
    return out


def _member_grain(formula: str, measures: dict[str, str], table_of: dict[str, str],
                  graph: list[dict], row_formulas: set[str], depth: int = 0,
                  columns: dict[str, set[str]] | None = None,
                  renames: dict[tuple[str, str], str] | None = None) -> dict | None:
    """A DAX measure that iterates the MEMBERS of a table or a column and evaluates, per
    member, an expression over other rows (`AVERAGEX(Customer, COUNTROWS(RELATEDTABLE(
    Sales)))`, `SUMX(VALUES(Date[Month]), [Sales])`, `COUNTROWS(FILTER(VALUES(Customer[Key]),
    [Sales] > 1000))`): {iterator, table, keys, expr, pred, blank_member}, or None for any
    other formula.

    Each member is a row of the visual's rows at a finer grain (the visual's grouping plus
    the members' keys), so the measure is the statement at that grain, aggregated again
    (`_member_grain_statement`). Iterating a TABLE skips its blank row (seen live: 200
    customers, not 201); VALUES / DISTINCT of a column include its blank member."""
    try:
        toks = _strip_parens(tokenize(formula or ""))
    except CompileError:
        return None
    if len(toks) == 1 and toks[0][0] == "col" and depth < 8:
        key = _column_ref(toks[0][1]).lower()
        if key in measures and key not in row_formulas:
            return _member_grain(measures[key], measures, table_of, graph, row_formulas,
                                 depth + 1, columns, renames)
        return None
    toks = _own_vars(toks, table_of)
    if toks is None:
        return None
    head, inner = _call_head(toks)
    # A form rewritten from CALCULATE: its expression is under that CALCULATE's transition.
    transitioned = head == "CALCULATE"
    if head == "CALCULATE":
        # CALCULATE(e, FILTER(VALUES(k) or a table, test of a measure)): e over the members
        # that pass, each read in its own context. For an e that sums its rows that is the
        # sum of e over those members, SUMX(FILTER(...), e) (seen live, the same number).
        cparts = _split_top(inner)
        if len(cparts) != 2 or _call_head(cparts[1])[0] not in ("FILTER", "TOPN"):
            return None
        if _additive(_text_of(cparts[0]), measures):
            head, inner = "SUMX", cparts[1] + [("comma", ",")] + cparts[0]
        else:
            # A non-additive expression over the members that pass, read per member and
            # combined as it combines: DISTINCTCOUNT of the iterated column counts the members
            # that pass (its blank one too, as DISTINCTCOUNT counts a blank); MIN / MAX are
            # the least / greatest of the members' own. Anything else is not such a form.
            eh, ein = _call_head(_strip_parens(cparts[0]))
            fh, fin = _call_head(cparts[1])
            if fh != "FILTER":
                return None
            ftab = _split_top(fin)[0] if fin else []
            vh, vin = _call_head(ftab)
            if eh == "DISTINCTCOUNT" and vh in ("VALUES", "DISTINCT") and len(ein) == 1 \
                    and len(vin) == 1 and ein[0][0] in ("qualified", "quoted_qualified") \
                    and vin[0][0] in ("qualified", "quoted_qualified") \
                    and _column_ref(ein[0][1]).lower() == _column_ref(vin[0][1]).lower() \
                    and str(_table_ref(ein[0][1]) or "").lower() == str(
                        _table_ref(vin[0][1]) or "").lower():
                head, inner = "COUNTROWS", cparts[1]
            elif eh in ("MIN", "MAX") and len(_split_top(ein)) == 1:
                head = eh + "X"
                inner = cparts[1] + [("comma", ","), ("func", "CALCULATE"),
                                     ("lparen", "(")] + cparts[0] + [("rparen", ")")]
            else:
                return None
    if head not in _ITERATORS + ("COUNTROWS",):
        return None
    parts = _split_top(inner)
    if head == "COUNTROWS":
        if len(parts) != 1:
            return None
        table_toks, expr = parts[0], None
    else:
        if len(parts) != 2:
            return None
        table_toks, expr = parts
    pred = None
    top = None
    table_toks, expr = _plain_iteration(table_toks, expr)
    th, tin = _call_head(table_toks)
    if th == "SUMMARIZE" and head == "COUNTROWS" and tin:
        # The combinations that the table's rows hold: each one that has a row.
        pred = [("func", "CALCULATE"), ("lparen", "("), ("func", "COUNTROWS"), ("lparen", "("), *_split_top(tin)[0],
                ("rparen", ")"), ("rparen", ")"), ("op", ">"), ("num", "0")]
    if th == "TOPN":
        # TOPN(n, members, order by[, ASC | DESC]): the n members first by the expression
        # (DESC when not said), every member tied with the n-th kept, in the row's context.
        tparts = _split_top(tin)
        if len(tparts) not in (3, 4) or bare_aggregate(tparts[2]):
            return None
        nt = _text_of(tparts[0]).replace(" ", "")
        if not nt.isdigit() or int(nt) < 1:
            return None
        order = "DESC"
        if len(tparts) == 4:
            ot = _text_of(tparts[3]).replace(" ", "").upper()
            if ot not in ("ASC", "DESC", "0", "1"):
                return None
            order = "ASC" if ot in ("ASC", "1") else "DESC"
        top = {"n": int(nt), "by": tparts[2], "order": order}
        table_toks = tparts[1]
        th, tin = _call_head(table_toks)
    if th == "FILTER":
        fparts = _split_top(tin)
        if len(fparts) != 2:
            return None
        table_toks, pred = fparts
        th, tin = _call_head(table_toks)
    tmap = {k.lower(): v for k, v in table_of.items()}
    keys: list[tuple[str, str]] = []           # (column, warehouse table)
    rows = False
    selected = th == "ALLSELECTED" and top is not None and pred is None and head == "SUMX"
    if th == "SUMMARIZE":
        # SUMMARIZE(T, T[a], T[b]): the combinations of a and b that T's rows hold.
        sparts = _split_top(tin)
        phys = (tmap.get(sparts[0][0][1].strip("'").replace("''", "'").lower())
                if sparts and len(sparts[0]) == 1 and sparts[0][0][0] in ("func", "str") else None)
        if not phys or len(sparts) < 2 or any(
                len(p) != 1 or p[0][0] not in ("qualified", "quoted_qualified")
                or tmap.get(str(_table_ref(p[0][1]) or "").lower()) != phys for p in sparts[1:]):
            return None
        names = [_column_ref(p[0][1]) for p in sparts[1:]]
        keys = [((renames or {}).get((_bare(phys), c.lower()), c), phys) for c in names]
        own, whole = {c.lower() for c in names}, False
        table, blank_member, held = phys, True, True
    elif th in ("VALUES", "DISTINCT") or selected:
        if len(tin) != 1 or tin[0][0] not in ("qualified", "quoted_qualified"):
            return None
        phys = tmap.get(str(_table_ref(tin[0][1]) or "").lower())
        if not phys:
            return None
        # DAX row references use the model name; the finer SQL grain uses its source column.
        model_col = _column_ref(tin[0][1])
        keys = [((renames or {}).get((_bare(phys), model_col.lower()), model_col), phys)]
        own, whole = {model_col.lower()}, False
        table, blank_member = phys, True
        if selected:
            # Every selected member has a positive score when ranked by its own row count.
            # No missing score or BLANK member needs filling before the cutoff is applied.
            # Both references transition each member into filter context. A bare COUNTROWS
            # inside TOPN would instead give every member the same score.
            for value in (top["by"], expr):
                if (len(value) != 1 or value[0][0] != "col"
                        or _column_ref(value[0][1]).lower() not in measures
                        or _column_ref(value[0][1]).lower() in row_formulas):
                    return None
            score, arg = _call_head(_expanded_tokens(_text_of(top["by"]), measures))
            if columns is not None and keys[0][0].lower() not in _columns_of(phys, columns):
                return None
            if (score != "COUNTROWS" or len(arg) != 1 or arg[0][0] not in ("func", "str")
                    or (arg[0][0] == "str" and not arg[0][1].startswith("'"))
                    or tmap.get(arg[0][1].strip("'").replace("''", "'").lower()) != phys
                    or any(_bare(e.get("to_table")) == _bare(phys) for e in graph)):
                return None
        # The values of a column of a table no relationship ends on (a fact's column): its
        # members are the ones its rows hold in the row's context.
        held = not any(_bare(e.get("to_table")) == _bare(phys) and e.get("is_active", True)
                       for e in graph)
    elif th is None and len(table_toks) == 1 and table_toks[0][0] in ("func", "str"):
        name = table_toks[0][1]
        if table_toks[0][0] == "str":
            if not name.startswith("'"):
                return None
            name = name[1:-1].replace("''", "'")
        phys = tmap.get(name.lower())
        if not phys:
            return None
        # The table's key: the column the relationships INTO it end on. A table no
        # relationship ends on (a fact) has no key here, and its rows are not members.
        ends = sorted({str(e.get("to_column")) for e in graph
                       if _bare(e.get("to_table")) == _bare(phys) and e.get("to_column")
                       and e.get("is_active", True)})
        if len(ends) == 1:
            keys = [(ends[0], phys)]
            # The key is unique when every relationship ending on it ends on its one side.
            own = {ends[0].lower()}
            whole = all(_card_ends(e.get("cardinality"))[1] == "one" for e in graph
                        if _bare(e.get("to_table")) == _bare(phys)
                        and str(e.get("to_column")) == ends[0] and e.get("is_active", True))
        elif not ends and columns:
            # A table no relationship ends on (a fact): each ROW is iterated, and a measure
            # in it is read in that row's context (a context transition), which filters every
            # column of the table to the row's values. Rows alike in every column are one
            # filter, so the members are the distinct rows, each weighed by how many rows it
            # stands for (`rows`).
            cols = next((sorted(c) for t, c in columns.items() if _bare(t) == _bare(phys)), [])
            if not cols:
                return None
            keys, rows = [(c, phys) for c in cols], True
            own, whole = None, True             # every column is a key the statement groups
        else:
            return None
        table, blank_member, held = phys, rows, False
    else:
        return None
    body = [t for t in (expr, pred, top["by"] if top else None) if t]
    if head == "COUNTROWS" and pred is None and top is None:
        return None
    if transitioned and rows and pred and not _not_row_level(pred, measures, row_formulas) \
            and _bare(_formula_home(_text_of(expr or []), measures, table_of, table)) == _bare(table):
        return None               # a test of the row alone: a condition on the rows it aggregates
    if not any(_not_row_level(t, measures, row_formulas) for t in body):
        return None
    def unfiltered(args: list) -> bool:
        if any(k == "col" for a in args for k, _v in a):
            return False                                # a measure in it filters by the member
        read = _tables_read(_text_of([("comma", ",")] + [t for a in args for t in a]), {}, table_of)
        return bool(read) and not any(_filter_reaches({_bare(table)}, t, graph) for t in read)
    outside = False
    if th in ("VALUES", "DISTINCT") and pred and len(keys) == 1:
        # The test compares each member with an aggregate of the visual's row, such as its first
        # date: the aggregate of the member's rows with the member's own filter taken off again.
        pred, outside = _with_the_row_s_aggregates(pred, tin, unfiltered)
    # A FILTER's test is read row by row with no transition in either form.
    for t in ([pred] if transitioned else [t for t in (expr, pred, top["by"] if top else None) if t]):
        agg = _untransitioned_aggregate(t, unfiltered) if t else None
        if agg:
            raise _NoTransition(
                f"{head} over {_bare(table)} evaluates {agg} with no context transition (no "
                f"CALCULATE or measure around it): each member adds the total of the visual's "
                f"whole context, which is not compiled")

    def per_member(t: list) -> str:
        # RELATEDTABLE(R) is R's rows of the member: at the member's grain, R itself.
        out, i = [], 0
        while i < len(t):
            k, v = t[i]
            if k == "func" and v.upper() == "RELATEDTABLE" and i + 1 < len(t) \
                    and t[i + 1][0] == "lparen":
                end, args = _call_args(t, i + 1)
                if end is None or len(args) != 1:
                    raise CompileError("RELATEDTABLE takes one table")
                out += args[0]
                i = end + 1
                continue
            out.append((k, v))
            i += 1
        return _text_of(out)
    # A bare column of the iterated row is the member's one value (raises by name when that
    # is not certain). A table iterated row by row groups every column, so it reads as it is.
    if own is not None:
        expr, pred = [None if t is None else _member_row_values(t, table, tmap, own, whole,
                                                                head) for t in (expr, pred)]
    if top and own is not None:
        top = {**top, "by": _member_row_values(top["by"], table, tmap, own, whole, head)}
    try:
        return {"iterator": head, "table": table, "keys": keys,
                "expr": per_member(expr) if expr else None,
                "pred": per_member(pred) if pred else None,
                "top": ({**top, "by": per_member(top["by"])} if top else None),
                "blank_member": blank_member, "held": held, "selected": selected, "outside": outside,
                "rows": bool(th is None and blank_member and len(keys) > 1)}
    except CompileError:
        return None


def _dax_table_name(grain: dict, table_of: dict[str, str]) -> str:
    """The model's name of the table a member iterator iterates, quoted for DAX."""
    name = next((k for k, v in table_of.items() if _bare(v) == _bare(grain["table"])),
                _bare(grain["table"]))
    return "'" + str(name).replace("'", "''") + "'"


def _formula_home(formula: str, measures: dict[str, str], table_of: dict[str, str],
                  default: str) -> str:
    """The one warehouse table a formula aggregates (the first one it names), else
    `default`."""
    tmap = {k.lower(): v for k, v in table_of.items()}
    for k, v in _expanded_tokens(formula, measures):
        t = _table_ref(v) if k in ("qualified", "quoted_qualified") else (
            v if k == "func" and v.lower() in tmap else None)
        phys = tmap.get(str(t or "").lower())
        if phys:
            return phys
    return default


def _member_grain_statement(unit: dict, m: dict, grain: dict, rules, dialect: str,
                            again, table_of: dict[str, str], measures: dict[str, str]
                            ) -> Result:
    """One member-iterating measure (`_member_grain`) as a statement: the unit at the grain
    of the visual's grouping plus the members' keys, with the expression (and the FILTER's
    predicate) evaluated per member, then aggregated to the visual's rows by the iterator's
    own aggregate (blanks skipped, as DAX skips them)."""
    res = Result()
    groups = list(unit.get("group_by") or [])
    gtabs = list(unit.get("group_by_tables") or [None] * len(groups))
    tables = list(unit.get("warehouse_tables") or [])
    sub_g, sub_t = list(groups), list(gtabs)
    key_names: list[str] = []
    for col, phys in grain["keys"]:
        hit = next((i for i, (g, t) in enumerate(zip(groups, gtabs))
                    if str(g).lower() == str(col).lower()
                    and _bare(t or tables[0]) == _bare(phys)), None)
        if grain.get("selected") and (hit is not None or unit.get("member_iterator") or any(
                str(f.get("stage") or "").lower() in ("measure", "table-calc")
                for f in unit.get("filters") or [])):
            res.coverage = REFUSED
            res.reason = (f"measure {m['name']!r}: TOPN over ALLSELECTED({col}) needs the "
                          "outer member set before the current grouping or iterator")
            return res
        if grain.get("outside") and (hit is not None or any(
                str(f.get("column") or "").lower() == str(col).lower() and _bare(f.get("table") or tables[0]) == _bare(phys)
                for f in unit.get("filters") or [])):
            res.coverage = REFUSED
            res.reason = (f"measure {m['name']!r} compares each {col} with an aggregate of the visual's row, and the visual "
                          f"shows or filters {col} itself: the member's filter cannot be told from the visual's")
            return res
        if hit is None:
            sub_g.append(col)
            sub_t.append(phys)
        key_names.append(col)
    hidden = []
    if grain["expr"]:
        hidden.append({"name": "member value", "formula": grain["expr"],
                       "formula_language": "dax"})
    if grain["pred"]:
        hidden.append({"name": "member test", "formula": f"IF ( {grain['pred']} , 1 )",
                       "formula_language": "dax"})
    if grain.get("top"):
        hidden.append({"name": "member rank by", "formula": grain["top"]["by"],
                       "formula_language": "dax"})
    if grain.get("rows"):
        # How many of the table's rows each distinct row stands for.
        hidden.append({"name": "member rows", "formula": f"COUNTROWS ( {_dax_table_name(grain, table_of)} )",
                       "formula_language": "dax"})
    exists = (grain.get("held") and not grain.get("rows") and len(_tables_read(
        " ".join(h["formula"] for h in hidden), measures, table_of)
        | {_bare(grain["table"])}) > 1)
    if exists:
        # A value or test reading another table (`MIN(Date[Date])` in the test) is joined on
        # the rows from a statement of its own, which lists rows of the members' grain that
        # the iterated table does not hold in that row's context. The members are only the
        # ones it holds (VALUES in the row's context): a row of the table there.
        hidden.append({"name": "member exists",
                       "formula": f"COUNTROWS ( {_dax_table_name(grain, table_of)} )",
                       "formula_language": "dax"})
    home = _formula_home(" ".join(h["formula"] for h in hidden), measures, table_of,
                         tables[0] if tables else grain["table"])
    sub = {k: v for k, v in unit.items() if k not in ("totals", "top_n", "sort")}
    sub.update(group_by=sub_g, group_by_tables=sub_t, measures=hidden, blank_rows="hidden",
               member_iterator=True,
               warehouse_tables=[home] + [t for t in dict.fromkeys(tables + [grain["table"]])
                                          if _bare(t) != _bare(home)])
    r = again(sub)
    if not r.sql or r.coverage == REFUSED:
        res.coverage = REFUSED
        res.reason = (f"measure {m['name']!r} iterates the members of {grain['table']}: "
                      f"{r.reason or 'the statement at their grain does not compile'}")
        res.untranslatable = list(r.untranslatable)
        return res
    names, vals = _leaf_names(r, sub)
    if len(vals) != len(hidden):
        res.coverage = REFUSED
        res.reason = f"measure {m['name']!r}: the per-member values did not compile"
        return res
    outer = names[:len(groups)]
    key_cols = [names[sub_g.index(k)] if k in sub_g else None for k in key_names]
    if exists:
        present, vals = f"g.{vals[-1]}", vals[:-1]
    if grain.get("rows"):
        vals_wo = vals[:-1]
    else:
        vals_wo = vals
    rank_by = None
    if grain.get("top"):
        # The rank-by value is the hidden measure after the value and the test.
        k = (1 if grain["expr"] else 0) + (1 if grain["pred"] else 0)
        rank_by = vals_wo[k]
        vals = [v for v in vals if v != rank_by]
    val = f"g.{vals[0]}" if grain["expr"] else None
    weight = f"g.{vals[-1]}" if grain.get("rows") else None
    test = (f"g.{vals[-2 if weight else -1]} = 1" if grain["pred"] else None)
    if weight:
        # Each distinct row counts as many times as rows it stands for.
        v = f"CASE WHEN {test} THEN {val} END" if test and val else val
        it = grain["iterator"]
        if it == "COUNTROWS":
            agg = f"NULLIF(SUM(CASE WHEN {test} THEN {weight} END), 0)"
        elif it == "SUMX":
            agg = f"SUM({weight} * {v})"
        elif it == "AVERAGEX":
            agg = quotient(f"SUM({weight} * {v})",
                           f"NULLIF(SUM(CASE WHEN {v} IS NOT NULL THEN {weight} END), 0)", dialect)
        elif it in ("MINX", "MAXX"):
            agg = f"{it[:3]}({v})"
        else:
            agg = f"NULLIF(SUM(CASE WHEN {v} IS NOT NULL THEN {weight} END), 0)"
    elif grain["iterator"] == "COUNTROWS":
        agg = f"NULLIF(COUNT(CASE WHEN {test} THEN 1 END), 0)"
    else:
        emit = _emit_for(rules.function("dax", grain["iterator"], dialect) or {}, dialect)
        tmpl = emit.get("row_template") or emit.get("template")
        if not tmpl:
            res.coverage = REFUSED
            res.reason = f"no rule row for {grain['iterator']}"
            return res
        arg = f"CASE WHEN {test} THEN {val} END" if test else val
        agg = _apply({"template": tmpl}, [arg], grain["iterator"])
    where = ([f"g.{k} IS NOT NULL" for k in key_cols if k] if not grain["blank_member"]
             else [])
    if exists:
        where.append(f"{present} IS NOT NULL")
    # A text column grouped by its folded key (`engine.text_key_group`) shows one spelling
    # per member at the finer grain; at the visual's grain the spellings are one value again.
    folded = {n for n in outer if re.search(rf"(?m)^(?:SELECT|\s+)\s*MIN\(.*\) AS {re.escape(n)},?$",
                                            r.sql.split("\nFROM", 1)[0])
              and "OVER (" not in r.sql.split("\nFROM", 1)[0].split(f" AS {n}")[0][-200:]}
    sel = [(f"MIN(g.{n}) AS {n}" if n in folded else f"g.{n} AS {n}") for n in outer]
    sel.append(f"{agg} AS {_measure_alias(m['name'])}")
    inner_sql = r.sql
    if rank_by:
        # TOPN's members: ranked within the visual's row (RANK: every member tied with the
        # n-th is kept), a BLANK ordered as zero.
        t = grain["top"]
        part = f"PARTITION BY {', '.join('g0.' + n for n in outer)} " if outer else ""
        base = r.sql
        if (t["order"] == "ASC" or grain["iterator"] == "COUNTROWS") and not grain["held"] \
                and not grain.get("rows") and len(grain["keys"]) == 1:
            # The members TOPN ranks are every member of the column (its table's own filters
            # only), a member with no rows in the row's context ranking as a BLANK: first when
            # ascending (seen live: the bottom two products of a year are a never-sold one
            # and the least sold), counted by COUNTROWS.
            base = _every_member_rows(unit, grain, r, sub, names, again, rules, dialect)
            if base is None:
                res.coverage = REFUSED
                res.reason = (f"measure {m['name']!r}: TOPN ranks every member of "
                              f"{grain['table']}, whose members do not compile")
                return res
        if exists:
            # Only the members the iterated table holds in the row's context are ranked.
            base = (f"SELECT x.*\nFROM   (\n{_indent(r.sql)}\n) x\n"
                    f"WHERE  x.{present[2:]} IS NOT NULL")
        inner_sql = (f"SELECT g0.*,\n       RANK() OVER ({part}ORDER BY COALESCE(g0.{rank_by}, 0) "
                     f"{t['order']}) AS member_rank\nFROM   (\n" + _indent(base) + "\n) g0")
        where.append(f"g.member_rank <= {int(t['n'])}")
    sql = ("SELECT " + ",\n       ".join(sel) + "\nFROM   (\n"
           + "\n".join("    " + ln for ln in inner_sql.splitlines()) + "\n) g")
    if where:
        sql += "\nWHERE  " + "\n  AND  ".join(where)
    if outer:
        sql += "\nGROUP BY " + ", ".join(_Parser._text_key(f"g.{n}") if n in folded
                                          else f"g.{n}" for n in outer)
        if unit.get("blank_rows") == "hidden":
            sql += f"\nHAVING {agg} IS NOT NULL"
    res.sql = sql
    res.rules_used = list(r.rules_used) + ["engine.dax_member_iterator"]
    res.provisional_rules, res.unknown = list(r.provisional_rules), list(r.unknown)
    res.untranslatable = list(r.untranslatable)
    res.coverage = PARTIAL if r.coverage == PARTIAL else TRANSLATED
    res.reason = r.reason if r.coverage == PARTIAL else ""
    res.gotchas.append(
        f"{m['name']}: {grain['iterator']} over the members of {grain['table']} "
        f"({', '.join(k for k in key_names)}): the value per member, at the visual's grouping "
        f"and that key, then {'counted where the test holds' if grain['iterator'] == 'COUNTROWS' else 'aggregated'}"
        + ("; the table's blank row is not iterated" if not grain["blank_member"] else
           "; the blank member is a member"))
    return res


def _every_member_rows(unit: dict, grain: dict, r: Result, sub: dict, names: list[str],
                       again, rules, dialect: str) -> str | None:
    """The member grain's rows with every member of the iterated column beside each of the
    visual's rows: the statement's own rows, and a row of NULL values for each member it does
    not hold there (members of the column's table under that table's own filters)."""
    col, phys = grain["keys"][0]
    mu = {"unit_id": f"{unit.get('unit_id')}::members", "title": unit.get("title"),
          "measures": [], "group_by": [col], "group_by_tables": [phys],
          "filters": [f for f in unit.get("filters") or []
                      if f.get("table") and _bare(f["table"]) == _bare(phys)],
          "warehouse_tables": [phys], "join_graph": []}
    mem = again(mu)
    op = rules.operator("null_safe_eq", dialect)
    if not mem.sql or op is None:
        return None
    emit = op.get("emit") or {}
    nse = (emit.get("dialect_templates") or {}).get(str(dialect).lower()) or emit["template"]
    groups = names[:len(sub["group_by"])]
    vals = [n for n in names[len(sub["group_by"]):]] if len(names) > len(sub["group_by"]) \
        else []
    gb = [str(g).lower() for g in sub["group_by"]]
    k = gb.index(str(col).lower())
    outer = [g for i, g in enumerate(groups) if i != k]
    mname = _leaf_names(mem, mu)[0][0]
    leaf_names, leaf_vals = _leaf_names(r, sub)
    sel = [(f"mm.{mname}" if i == k else f"o.{g}") + f" AS {g}" for i, g in enumerate(groups)]
    sel += [f"NULL AS {v}" for v in leaf_vals]
    on = " AND ".join([nse.format(f"v.{g}", f"o.{g}") for g in outer]
                      + [nse.format(f"v.{groups[k]}", f"mm.{mname}")])
    o = (f"(\n    SELECT DISTINCT {', '.join('x.' + g for g in outer)}\n    FROM   (\n"
         + _indent(_indent(r.sql)) + "\n    ) x\n) o\nCROSS JOIN " if outer else "")
    return (f"SELECT {', '.join(groups + leaf_vals)}\nFROM   (\n{_indent(r.sql)}\n) v0\n"
            f"UNION ALL\nSELECT " + ",\n       ".join(sel) + "\nFROM   " + o
            + f"(\n{_indent(mem.sql)}\n) mm\nWHERE  NOT EXISTS (\n    SELECT 1\n    FROM   (\n"
            + _indent(_indent(r.sql)) + f"\n    ) v\n    WHERE  {on}\n)")


_ADDITIVE = {"SUM", "SUMX", "COUNT", "COUNTA", "COUNTROWS", "CALCULATE", "RELATED",
             "KEEPFILTERS", "FILTER"}


def _additive(formula: str, measures: dict[str, str]) -> bool:
    """Whether a formula is a sum of its rows' values (a SUM, a COUNT, a SUMX, their sums and
    differences): what the members of a window add up to."""
    toks = _expanded_tokens(formula, measures)
    depth_x = 0
    stack: list[bool] = []
    for i, (k, v) in enumerate(toks):
        if k == "func" and i + 1 < len(toks) and toks[i + 1][0] == "lparen":
            if v.upper() not in _ADDITIVE:
                return False
        if k == "lparen":
            prev = toks[i - 1] if i else ("", "")
            inside = prev[0] == "func" and prev[1].upper() in ("SUMX", "FILTER")
            stack.append(inside)
            depth_x += inside
        elif k == "rparen" and stack:
            depth_x -= stack.pop()
        elif k == "op" and v == "/":
            return False
        elif k == "op" and v == "*" and depth_x == 0:
            return False
    return True


# The sibling modules' names, imported after this module's own definitions: the modules
# call each other, and a name is looked up only when a function runs.
from .parser import (  # noqa: E402
    _Parser,
    _column_ref,
    _quote,
    _table_ref,
    tokenize,
)
from .expressions import (  # noqa: E402
    _emit_for,
    _DATE_SETS,
    _TimeIntelligence,
    _UnitContext,
    _apply,
    _call_args,
    _call_head,
    _semi_join,
    _split_top,
    _tokens,
    compile_expression,
)
from .units import (  # noqa: E402
    _agg_call,
    _blank_on_empty,
    _compile_measure,
    _compile_time_unit,
    _NotConstant,
    _const,
    _context_statements,
    _empty_context_value,
    _empty_value,
    _grain_statement,
    _indent,
    _lod_parts,
    _lod_related_columns,
    _padded_crosstab,
    _rows_not_on_source,
    _top_n_order,
)
from .joins import (  # noqa: E402
    _NO_BOOLEAN,
    _join_day,
    _JoinPlan,
    _NOT_WALKED,
    _number_like,
    column_type,
    _bare,
    _blank_in,
    _blank_member_test,
    _blank_rows_having,
    _branch_split,
    _card_ends,
    _columns_of,
    _date_keys,
    _expand_branches,
    _expanded_tokens,
    _filter_reads_column,
    _hide_blank_rows_after,
    _limit,
    _measure_elsewhere,
    _measure_graph,
    _measure_homes,
    _member_filters,
    _physical_edges,
    _plan_filters,
    _plan_joins,
    _relationship_spec,
    _renamed_edges,
    _sort_term,
    _strip_alias,
    _test_pred,
    _with_every_member,
)
from .bounds import (  # noqa: E402
    _own_bound_form,
    _own_bound_statement,
    _without_bound_variables,
)
from .windows import (  # noqa: E402
    _rank_form,
    _rank_statement,
    bare_aggregate,
    exact_numbers,
    _window_form,
    _window_statement,
)
