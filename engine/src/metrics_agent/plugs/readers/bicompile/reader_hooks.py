# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Atlan Pte. Ltd.
"""What the tableau and powerbi readers call: FormulaCompiler, calculation items and formats. Part of bicompile; see __init__.py."""
from __future__ import annotations

import re

from functools import lru_cache
from typing import Any
from metrics_agent.lib import bi_models as _bi_models
from metrics_agent.lib import declared as _declared
from metrics_agent.lib import slugs
from metrics_agent.plugs.readers.numeric_sql import aggregate, quotient
from metrics_agent.plugs.readers import tableau_params as _tparams
from metrics_agent.sockets import PARTIAL, REFUSED, TRANSLATED, Compiled

from .expressions import _QUALIFIED_MEASURES

from .common import (  # noqa: F401
    CORPUS,
    CompileError,
    RULES,
    Result,
    Text,
    TOO_DEEP,
    TOO_LONG,
    capitals,
)

# --------------------------------------------------------------------------- the reader hooks
# Constructs with no SQL counterpart, by language. A unit needing one is `partial` with the
# construct NAMED — never quietly rewritten into something that merely runs.
UNTRANSLATABLE = {
    "dax": ["CALCULATE", "SAMEPERIODLASTYEAR", "DATESYTD", "DATESQTD", "DATESMTD",
            "TOTALYTD", "PARALLELPERIOD", "DATEADD", "USERELATIONSHIP", "ALLEXCEPT"],
    "tableau-calc": ["PREVIOUS_VALUE", "SCRIPT_", "RAWSQL"],
}


def _untranslatable(unit: dict) -> list[dict]:
    found = []
    for m in unit["measures"]:
        f = (m.get("formula") or "").upper()
        lang = m.get("formula_language") or ""
        for tok in UNTRANSLATABLE.get(lang, []):
            if tok.upper() in f:
                found.append({"construct": tok.strip("("), "in_measure": m["name"]})
    return found


def _apply_item(formula: str, item: str, measure: str) -> str:
    """A calculation item's DAX applied to one measure: SELECTEDMEASURE() is the measure's own
    formula, SELECTEDMEASURENAME() its name, ISSELECTEDMEASURE([m], ...) whether it is one of
    them."""
    toks = tokenize(item)
    out, i = [], 0
    while i < len(toks):
        k, v = toks[i]
        up = v.upper() if k == "func" else ""
        if up in ("SELECTEDMEASURE", "SELECTEDMEASURENAME", "ISSELECTEDMEASURE") and \
                i + 1 < len(toks) and toks[i + 1][0] == "lparen":
            end, args = _call_args(toks, i + 1)
            if end is None:
                raise CompileError(f"{v} is not closed")
            if up == "SELECTEDMEASURE":
                out += [("lparen", "(")] + tokenize(formula) + [("rparen", ")")]
            elif up == "SELECTEDMEASURENAME":
                out.append(("str", '"' + measure.replace('"', '""') + '"'))
            else:
                names = {_column_ref(a[0][1]).lower() for a in args if len(a) == 1}
                out.append(("func", "TRUE" if measure.lower() in names else "FALSE"))
            i = end + 1
            continue
        if k == "col" and _column_ref(v).casefold() == measure.casefold():
            # Once this item's formula replaces the measure, its original definition
            # is still the value of an explicit reference to that same measure.
            out += [("lparen", "(")] + tokenize(formula) + [("rparen", ")")]
            i += 1
            continue
        out.append((k, v))
        i += 1
    return _text_of(out)


def _inline_calculation_item(formula: str, groups: dict, measures: dict, names: dict) -> str | None:
    """CALCULATE([measure], Group[column] = "item") applies that item to the named measure."""
    try:
        head, inside = _call_head(tokenize(formula))
        if head != "CALCULATE":
            return None
        args = _split_top(inside)
        if len(args) != 2 or len(args[0]) != 1 or args[0][0][0] != "col" or len(args[1]) != 3:
            return None
        selected = args[0][0][1]
        ref, op, item = args[1]
        if ref[0] not in ("qualified", "quoted_qualified") or op != ("op", "=") or (
                item[0] != "str" or not item[1].startswith('"')):
            return None
        group = groups.get(str(_table_ref(ref[1]) or "").lower())
        name = names.get(_column_ref(selected).lower())
        if not name or not group or _column_ref(ref[1]).lower() != group["column"]:
            return None
        value = item[1][1:-1].replace('""', '"').lower()
        hits = [it for it in group["items"] if it["name"].lower() == value]
        if len(hits) != 1:
            return None
        expanded = _apply_item(selected, hits[0]["expression"], name)
        # A calculation item can inspect the selected group row or select another item.
        # Removing its filter is exact only when the resulting expression does neither.
        if _tables_read(expanded, measures, {key: key for key in groups}):
            return None
        return expanded
    except CompileError:
        return None


def _calculation_items(unit: dict, groups: dict[str, dict], again, rules, dialect: str
                       ) -> Result | None:
    """A unit that groups or filters by a CALCULATION GROUP's column: each item kept is the
    unit with every DAX measure replaced by the item's DAX over it, and the statements are
    stacked, the item's name in the column's place (a matrix of Current / YTD / PY columns).
    None when the unit names no calculation group."""
    gb = list(unit.get("group_by") or [])
    gbt = list(unit.get("group_by_tables") or [None] * len(gb))

    by_column: dict[str, list[dict]] = {}
    for cg0 in groups.values():
        if all(cg0 is not x for x in by_column.get(cg0["column"], [])):
            by_column.setdefault(cg0["column"], []).append(cg0)

    def group_of(col: Any, table: Any) -> dict | None:
        cg = groups.get(str(table or "").lower()) or groups.get(_bare(table or "").lower())
        if cg is None and not table and len(by_column.get(str(col).lower(), [])) == 1:
            # The unit does not name the column's table (a calculation group reads no
            # warehouse table): its column, when one calculation group holds it.
            cg = by_column[str(col).lower()][0]
        return cg if cg and str(col).lower() == cg["column"] else None
    at = [i for i, (g, t) in enumerate(zip(gb, gbt)) if group_of(g, t)]
    flt = [f for f in unit.get("filters") or [] if f.get("column")
           and group_of(f["column"], f.get("table"))]
    if not at and not flt:
        return None
    res = Result()
    # SEVERAL calculation groups: the one of lowest precedence is applied to the measure
    # first, and the others around its result (seen live: PY of Per Order is the prior year's
    # sales per prior-year order, Time Calc being of higher precedence). This expands the
    # lowest; each of its statements expands the next (`again`).
    present: list[dict] = []
    for cg_ in [group_of(gb[i], gbt[i]) for i in at] + [group_of(f["column"], f.get("table"))
                                                       for f in flt]:
        if all(cg_ is not x for x in present):
            present.append(cg_)
    if len([i for i in at if group_of(gb[i], gbt[i]) is present[0]]) > 1 \
            or any(len([i for i in at if group_of(gb[i], gbt[i]) is x]) > 1 for x in present):
        res.coverage = REFUSED
        res.reason = "one calculation group's column twice in one visual is not compiled"
        return res
    if len(present) > 1:
        precs = [x.get("precedence") if x.get("precedence") is not None else 0
                 for x in present]
        if len(set(precs)) < len(precs):
            res.coverage = REFUSED
            res.reason = ("two calculation groups of the same precedence in one visual: which "
                          "is applied around the other the model does not say")
            return res
        cg = present[precs.index(min(precs))]
        at = [i for i in at if group_of(gb[i], gbt[i]) is cg]
        flt = [f for f in flt if group_of(f["column"], f.get("table")) is cg]
    else:
        cg = present[0]
    items = list(cg["items"])
    for f in flt:
        vals = f.get("value") if isinstance(f.get("value"), list) else [f.get("value")]
        keep = {str(v).lower() for v in vals}
        op = str(f.get("op") or "in")
        if op not in ("in", "not_in", "eq", "="):
            res.coverage = REFUSED
            res.reason = f"a {op!r} filter on a calculation group's column is not compiled"
            return res
        items = [it for it in items if (it["name"].lower() in keep) == (op != "not_in")]
    if not items:
        res.coverage = REFUSED
        res.reason = "the visual's filters keep no calculation item"
        return res
    if not at and len(items) > 1:
        res.coverage = REFUSED
        res.reason = ("several calculation items in the filter of a visual that does not show "
                      "them: Power BI applies no one item there")
        return res
    base = {k: v for k, v in unit.items() if k != "totals"}
    base["filters"] = [f for f in unit.get("filters") or [] if f not in flt]
    if at:
        i0 = at[0]
        base["group_by"] = gb[:i0] + gb[i0 + 1:]
        base["group_by_tables"] = gbt[:i0] + gbt[i0 + 1:]
    parts = []
    for it in items:
        try:
            ms = [{**m, "formula": _apply_item(m["formula"], it["expression"], m["name"])}
                  if m.get("formula_language") == "dax" and m.get("formula") else m
                  for m in unit.get("measures") or []]
        except CompileError as exc:
            res.coverage = REFUSED
            res.reason = f"calculation item {it['name']!r}: {exc}"
            return res
        r = again(dict(base, measures=ms))
        if not r.sql or r.coverage == REFUSED:
            res.coverage = REFUSED
            res.reason = f"calculation item {it['name']!r}: {r.reason}"
            res.untranslatable = list(r.untranslatable)
            return res
        parts.append((it, r))
    if not at:
        r = parts[0][1]
        r.gotchas.append(f"calculation item {items[0]['name']!r} applied to every measure"
                         + _item_formats(items))
        r.rules_used.append("engine.dax_calculation_item")
        return r
    names, vals = _leaf_names(parts[0][1], dict(base, measures=unit.get("measures") or []))
    out_col = _measure_alias(gb[at[0]])
    blocks = []
    for it, r in parts:
        n_k, n_v = _leaf_names(r, dict(base, measures=unit.get("measures") or []))
        sel = [f"p.{n} AS {names[j]}" for j, n in enumerate(n_k)]
        sel.insert(at[0], f"{_sql_string(chr(39) + it['name'].replace(chr(39), chr(39) * 2) + chr(39), dialect)} AS {out_col}")
        sel += [f"p.{v} AS {v}" if v in n_v else f"NULL AS {v}" for v in vals]
        blocks.append("SELECT " + ", ".join(sel) + "\nFROM   (\n"
                      + "\n".join("    " + ln for ln in r.sql.splitlines()) + "\n) p")
        res.rules_used += [x for x in r.rules_used if x not in res.rules_used]
        res.untranslatable += r.untranslatable
    res.sql = "\nUNION ALL\n".join(blocks)
    res.rules_used.append("engine.dax_calculation_items")
    partial = any(r.coverage == PARTIAL for _it, r in parts)
    for t in unit.get("totals") or []:
        # A total keeping the items' column is the items again over fewer columns; one that
        # does not has no item in context, so each measure is itself (one kept by a filter
        # still applies).
        keep = [g for g in gb if g in set(t.get("group_by") or [])]
        ktabs = [gbt[gb.index(g)] for g in keep]
        entry = {"kind": t.get("kind") or ("subtotal" if keep else "grand_total"),
                 "group_by": keep, "sql": None, "reason": None}
        sub = dict(unit, group_by=keep, group_by_tables=ktabs, totals=None)
        if gb[at[0]] in keep:
            r = _calculation_items(sub, groups, again, rules, dialect)
        else:
            one = items if len(items) == 1 and flt else []
            r = again(dict(sub, filters=base["filters"], measures=[
                {**m, "formula": _apply_item(m["formula"], one[0]["expression"], m["name"])}
                if one and m.get("formula_language") == "dax" and m.get("formula") else m
                for m in unit.get("measures") or []]))
        if r is not None and r.sql and r.coverage != REFUSED:
            entry["sql"] = r.sql
        else:
            entry["reason"] = (r.reason if r is not None else "") or "the total does not compile"
            partial = True
            res.untranslatable.append({"construct": "total row",
                                       "why": f"{entry['kind']} over {keep}: {entry['reason']}"})
        res.totals.append(entry)
    res.coverage = PARTIAL if partial else TRANSLATED
    res.reason = "; ".join([r.reason for _it, r in parts if r.reason]
                           + [f"total {e['kind']} over {e['group_by']}: {e['reason']}"
                              for e in res.totals if e["sql"] is None])
    res.gotchas.append(f"{gb[at[0]]}: one statement per calculation item "
                       f"({', '.join(it['name'] for it, _r in parts)}), each measure with the "
                       f"item's DAX applied" + _item_formats(items))
    for _it, r in parts:
        res.gotchas += [g for g in r.gotchas if g not in res.gotchas]
    return res


def _item_formats(items: list[dict]) -> str:
    """The gotcha's words on the items' format strings: they change how a value is shown,
    never the value, so the statement leaves them out (they stay in bi_facts)."""
    fmt = [f"{it['name']} {it['format_string']}" for it in items if it.get("format_string")]
    return ("; format strings are not applied (they change how a value is shown, not the "
            "value" + (f": {', '.join(fmt)}" if fmt else "") + ")")


def _disconnected_calendars(facts):
    if facts.get("vendor") != "powerbi":
        return None
    linked = {str(edge.get(k, "")).casefold() for edge in facts.get("relationships", [])
              for k in ("from_table", "to_table")}
    roles = {t["logical_name"].casefold(): t for t in facts["tables"] if t.get("logical_name")
             and t["logical_name"].casefold() not in linked and t["name"].casefold() not in linked
             and t.get("storage_mode") == "import" and (t.get("source_lineage") or {}).get("native_sql")}
    if len(roles) < 2:
        return None
    return roles, {u["unit_id"]: u for u in facts.get("usage", []) if u.get("unit_id")}


def _snapshot_blank_filter(args, home, model):
    """Read a zero-filled snapshot with one intersecting filter on a stored fact date."""
    if len(args) != 2 or args[1] != [("num", "0")]:
        return None
    calc, inner = _call_head(args[0])
    parts = _split_top(inner)
    if calc != "CALCULATE" or len(parts) != 2 or len(parts[0]) != 1 or parts[0][0][0] != "col":
        return None
    keep, inner = _call_head(parts[1])
    blank, col = _call_head(inner)
    if keep != "KEEPFILTERS" or blank != "ISBLANK" or len(col) != 1 or col[0][0] not in (
            "qualified", "quoted_qualified"):
        return None
    column = col[0][1]
    role, name = _table_ref(column).casefold(), _column_ref(column).casefold()
    ref = _column_ref(parts[0][0][1]).casefold()
    if (role != home.casefold() or model["types"].get((role, name), "").casefold() not in ("date", "datetime")
            or f"{role}[{name}]" in model["row_formulas"] or ref in model["row_formulas"]):
        return None
    formula = model["measures"].get(ref)
    return (formula, column) if formula else None


def _captured(formula, home, bounds, types, row_markers, blank_column=None):
    """Only row predicates over the event table; another CALCULATE could recapture a variable."""
    toks = tokenize(formula)
    i = 0
    rewritten = []
    variables = set()
    while i + 7 < len(toks) and toks[i][1].upper() == "VAR":
        v, eq, agg, lp, col, rp = toks[i + 1:i + 7]
        if (v[0] != "func" or eq[1] != "=" or agg[1].upper() not in ("MIN", "MAX")
                or lp[1] != "(" or col[0] not in ("qualified", "quoted_qualified") or rp[1] != ")"):
            return None
        role = _table_ref(col[1]).casefold()
        if role == home.casefold():
            return None
        i += 7
        plus_day = toks[i:i + 2] == [("op", "+"), ("num", "1")]
        i += 2 if plus_day else 0
        key = (role, _column_ref(col[1]).casefold(), agg[1].upper(), plus_day)
        alias = bounds.setdefault(key, f"__period_bound_{len(bounds)}")
        rewritten.append(f"VAR {v[1]} = [{alias}]")
        variables.add(v[1].casefold())
    if not rewritten or not toks[i:] or toks[i][1].upper() != "RETURN":
        return None
    head, inner = _call_head(toks[i + 1:])
    args = _split_top(inner)
    zero = head == "COALESCE" and len(args) == 2 and args[1] == [("num", "0")]
    if zero:
        head, inner = _call_head(args[0])
        args = _split_top(inner)
    if head != "CALCULATE" or len(args) != 2:
        return None
    agg, agg_col = _call_head(args[0])
    filt, filtered = _call_head(args[1])
    parts = _split_top(filtered)
    if agg != "DISTINCTCOUNT" or len(agg_col) != 1 or filt != "FILTER" or len(parts) != 2:
        return None
    if len(parts[0]) != 1 or parts[0][0][1].strip("'").replace("''", "'").casefold() != home.casefold():
        return None
    for kind, val in agg_col + parts[1]:
        if kind in ("quoted_qualified", "qualified"):
            if _table_ref(val).casefold() != home.casefold():
                return None
        elif kind == "func":
            if val.casefold() not in variables | {"isblank"}:
                return None
        elif kind not in ("lparen", "rparen", "op", "num"):
            return None
    # Loose DAX date comparisons coerce a blank to day zero. Preserve the original
    # value for ISBLANK and DISTINCTCOUNT; only the two comparison operands are coerced.
    body = list(parts[1])
    seen = set()
    for n, (kind, op) in enumerate(body):
        if kind != "op" or op in ("&&", "||"):
            continue
        if op not in ("<", "<=", ">", ">=") or not 0 < n < len(body) - 1:
            return None
        left, right = body[n - 1], body[n + 1]
        col, var = (left, right) if left[0] in ("qualified", "quoted_qualified") else (right, left)
        if (col[0] not in ("qualified", "quoted_qualified") or var[0] != "func"
                or var[1].casefold() not in variables or str(types.get(
                    (home.casefold(), _column_ref(col[1]).casefold()), "")).casefold() not in ("date", "datetime")):
            return None
        seen.add(var[1].casefold())
        for pos in (n - 1, n + 1):
            body[pos] = ("bound_operand", f"COALESCE({body[pos][1]}, [__period_zero_date])")
    if seen != variables:
        return None
    predicate = _text_of(body)
    if blank_column:
        # The inner FILTER iterates the already restricted fact table. Intersect
        # per row so all-dated groups survive and the outer COALESCE returns zero.
        predicate = f"ISBLANK({blank_column}) && ({predicate})"
        zero = True
    if zero:
        # A left join can supply an empty fact population for a real calendar day.
        # Exclude its placeholder before DISTINCTCOUNT, which counts a real blank key.
        row_markers.add("__period_fact_row")
        predicate = f"[__period_fact_row] = 1 && ({predicate})"
    calc = (f"CALCULATE({_text_of(args[0])}, "
            f"FILTER({_text_of(parts[0])}, {predicate}))")
    return " ".join(rewritten + ["RETURN", f"COALESCE({calc}, 0)" if zero else calc])


def _calendar_selection(unit, usage, role, cols, types, dialect):
    predicates = []
    for f in usage.get("filters", []):
        col = str(f.get("column") or "").casefold()
        if (str(f.get("table") or "").casefold() != role or col not in cols
                or types.get(col) != "string" or f.get("op") != "in"
                or f.get("stage") != "dimension"):
            return None
        values = f["value"] if isinstance(f.get("value"), list) else [f.get("value")]
        if not values or not all(isinstance(v, str) and v.rstrip() for v in values):
            return None
        choices = ", ".join(f"LOWER(RTRIM({_quote(v, dialect)}))" for v in values)
        predicates.append(f"LOWER(RTRIM(d.{_ident(cols[col])})) IN ({choices})")
    # The compiler can be called again for variants. Do not drop a new filter carried
    # by the unit unless it is one of the exact selections already read off the calendar.
    selections = {(str(f["column"]).casefold(), f["op"], repr(f["value"]))
                  for f in usage.get("filters", [])}
    if any((str(f.get("column")).casefold(), f.get("op"), repr(f.get("value"))) not in selections
           for f in unit.get("filters", [])):
        return None
    return predicates


def _qualified_column(tokens):
    if len(tokens) == 1 and tokens[0][0] in ("qualified", "quoted_qualified"):
        return _table_ref(tokens[0][1]).casefold(), _column_ref(tokens[0][1]).casefold()
    return None


def _one_call(tokens, name):
    head, inner = _call_head(tokens)
    return inner if head == name else []


def _selected_date_measure(measure, model, home):
    """Recognize a zero-filled distinct count and its optional visible-date denominator."""
    if measure.get("formula_language") != "dax":
        return None
    tokens = tokenize(measure.get("formula") or "")
    denominator = None
    head, inner = _call_head(tokens)
    if head == "DIVIDE":
        args = _split_top(inner)
        if len(args) != 2 or len(args[0]) != 1 or args[0][0][0] != "col":
            return None
        denominator = _qualified_column(_one_call(_one_call(args[1], "COUNTROWS"), "VALUES"))
        if not denominator:
            return None
        ref = _column_ref(args[0][0][1]).casefold()
        tokens = tokenize(model["measures"].get(ref) or "")
    args = _split_top(_one_call(tokens, "COALESCE"))
    if len(args) != 2 or args[1] != [("num", "0")]:
        return None
    args = _split_top(_one_call(args[0], "CALCULATE"))
    if len(args) != 2:
        return None
    key = _qualified_column(_one_call(args[0], "DISTINCTCOUNT"))
    treat = _split_top(_one_call(_one_call(args[1], "KEEPFILTERS"), "TREATAS"))
    if len(treat) != 2:
        return None
    selected = _qualified_column(_one_call(treat[0], "VALUES"))
    target = _qualified_column(treat[1])
    if not key or not target or not selected or key[0] != home or target[0] != home:
        return None
    if selected[0] == home or (denominator and denominator != selected):
        return None
    return selected, target[1], key[1], bool(denominator)


def _with_selected_dates(unit, model, roles, usage, dialect, grand_total):
    """Attach date-set membership to every fact row, preserving nonmatching fact groups."""
    native = unit["native_source"]
    home = native["logical"].casefold()
    try:
        specs = [_selected_date_measure(m, model, home) for m in unit["measures"]]
    except CompileError:
        return None
    if not specs or any(s is None for s in specs) or len({s[:2] for s in specs}) != 1:
        return None
    (role, day), target = specs[0][:2]
    if role not in roles:
        return None
    dates = roles[role]
    lineage = dates["source_lineage"]
    cols = {c["name"].casefold(): c["column"] for c in lineage.get("native_columns") or []
            if c.get("name") and c.get("column")}
    types = {c["name"].casefold(): str(c["data_type"]).casefold() for c in dates["columns"]}
    fact_cols = {k.casefold(): v for k, v in native["columns"].items()}
    fact_types = {c["name"].casefold(): str(c["data_type"]).casefold() for c in roles[home]["columns"]}
    if (day not in cols or types.get(day) not in ("date", "datetime") or target not in fact_cols
            or fact_types.get(target) not in ("date", "datetime") or any(s[2] not in fact_cols for s in specs)):
        return None
    predicates = _calendar_selection(unit, usage, role, cols, types, dialect)
    if predicates is None:
        return None
    groups = unit.get("group_by") or []
    owners = [] if grand_total else usage.get("column_tables", [])
    names = [] if grand_total else usage.get("columns", [])
    if len(owners) != len(groups) or len(names) != len(groups):
        return None
    # A date's presence and its cardinality are independent. A real blank date is one
    # member, while an empty calendar has no members and a zero denominator.
    selected = [f"d.{_ident(cols[day])} AS member_day"]
    scope, projected, join_keys, calendar_cols = [], [], [], {}
    reserved = {"__member_fact", "__member_hit", "__member_size"}
    occupied = set(fact_cols) | {v.casefold() for v in fact_cols.values()}
    if reserved & (occupied | set(model["measures"]) | {g.casefold() for g in groups}):
        return None
    for i, (name, owner, g) in enumerate(zip(names, owners, groups)):
        if str(owner).casefold() == home:
            if name.casefold() not in fact_cols:
                return None
            continue
        col = name.casefold()
        if str(owner).casefold() != role or col not in cols or g.casefold() in occupied:
            return None
        expr = f"d.{_ident(cols[col])}"
        label = f"label_{i}"
        member = f"key_{i}"
        if types.get(col) == "string":
            norm = f"LOWER(RTRIM({expr}))"
        elif types.get(col) in ("date", "datetime"):
            cast = "TIMESTAMP_NTZ" if dialect == "snowflake" else "TIMESTAMP"
            norm = f"CAST({expr} AS {cast})" if types[col] == "datetime" else expr
        else:
            return None
        selected += [f"{norm} AS {member}", f"{expr} AS {label}"]
        scope.append(member)
        value = f"MIN({label})" if types[col] == "string" else member
        projected.append(f"{value} AS display_{i}")
        join_keys.append(f"s.{member} IS NOT DISTINCT FROM d.{member}")
        calendar_cols[g] = f"display_{i}"
    source = lineage["native_sql"].strip().rstrip(";")
    selected_sql = f"SELECT {', '.join(selected)} FROM (\n{source}\n) d"
    if predicates:
        selected_sql += " WHERE " + " AND ".join(predicates)
    keys = ", ".join([*scope, "member_day"])
    members = f"SELECT {keys}, 1 AS __member_hit FROM selected GROUP BY {keys}"
    scope_fields = [*scope, *projected, "COUNT(DISTINCT member_day) + "
                    "COALESCE(MAX(CASE WHEN member_day IS NULL THEN 1 ELSE 0 END), 0) AS __member_size"]
    scope_sql = "SELECT " + ", ".join(scope_fields) + " FROM selected"
    if scope:
        scope_sql += " GROUP BY " + ", ".join(scope)
    fact = native["sql"].strip().rstrip(";")
    has_fact_group = any(str(owner).casefold() == home for owner in owners)
    fact_join = "INNER JOIN" if has_fact_group else "LEFT JOIN"
    join_keys += ["f.__member_fact = 1",
                  f"f.{_ident(fact_cols[target])} IS NOT DISTINCT FROM d.member_day"]
    fields = ["f.*", *[f"s.{label} AS {_ident(g)}" for g, label in calendar_cols.items()], "s.__member_size", "d.__member_hit"]
    sql = (f"WITH selected AS (\n{selected_sql}\n), members AS ({members}), scopes AS ({scope_sql}) "
           f"SELECT {', '.join(fields)} FROM scopes s {fact_join} "
           f"(SELECT input_rows.*, 1 AS __member_fact FROM (\n{fact}\n) input_rows) f ON TRUE "
           f"LEFT JOIN members d ON " + " AND ".join(join_keys))
    measures = []
    for m, (_, _, key, rate) in zip(unit["measures"], specs):
        # Quote identifiers from the original DAX tokens via the native DAX escaping.
        key_name = next(k for k in native["columns"] if k.casefold() == key).replace("]", "]]")
        formula = (f"COALESCE(CALCULATE(DISTINCTCOUNT([{key_name}]), "
                   f"[__member_hit] = 1), 0)")
        if rate:
            formula = f"DIVIDE({formula}, MAX([__member_size]))"
        measures.append({**m, "formula": formula})
    extra = {c: c for c in [*calendar_cols, *reserved]}
    new_unit = {**unit, "native_source": {**native, "sql": sql, "columns": {**native["columns"], **extra}},
                "filters": [], "totals": [], "measures": measures}
    new_model = {**model, "disconnected_bounds": None, "measures": {**model["measures"],
                 **{m["name"].casefold(): m["formula"] for m in measures}}}
    return new_unit, new_model, None


def _with_calendar_bounds(unit, model, dialect, *, grand_total=False):
    idx = model.get("disconnected_bounds")
    native = unit.get("native_source")
    if not idx or not native or dialect not in ("duckdb", "snowflake"):
        return None
    roles, usages = idx
    usage = usages.get(unit.get("unit_id"))
    home = native["logical"]
    if not usage or home.casefold() not in roles or any(unit.get(k) for k in
            ("sort", "top_n", "visual_matrix", "variant_of", "parameters")):
        return None
    if any(t.get("group_by") or t.get("kind") != "grand_total" for t in unit.get("totals") or []):
        return None
    membership = _with_selected_dates(unit, model, roles, usage, dialect, grand_total)
    if membership:
        return membership
    bounds, formulas, row_markers = {}, {}, set()
    iterator = None
    day_grain = None
    measures = unit["measures"]
    if len(measures) == 1 and measures[0].get("formula_language") == "dax":
        try:
            kind, inner = _call_head(tokenize(measures[0].get("formula") or ""))
            if kind in ("AVERAGEX", "MAXX"):
                args = _split_top(inner)
                if len(args) != 2 or len(args[1]) != 1 or args[1][0][0] != "col":
                    return None
                values, key = _call_head(args[0])
                if values != "VALUES" or len(key) != 1 or key[0][0] not in ("qualified", "quoted_qualified"):
                    return None
                day_grain = (_table_ref(key[0][1]).casefold(), _column_ref(key[0][1]).casefold())
                ref = _column_ref(args[1][0][1]).casefold()
                measures = [{**measures[0], "formula": model["measures"].get(ref)}]
                iterator = {"AVERAGEX": "AVG", "MAXX": "MAX"}[kind]
        except CompileError:
            return None
    def expand(name, formula, trail):
        if name in formulas:
            return True
        if name in trail or not formula:
            return False
        parsed = tokenize(formula)
        kind, inner = _call_head(parsed)
        if kind == "DIVIDE":
            args = _split_top(inner)
            if len(args) != 2 or not all(len(a) == 1 and a[0][0] == "col" for a in args):
                return False
            for a in args:
                ref = _column_ref(a[0][1]).casefold()
                if not expand(ref, model["measures"].get(ref), trail | {name}):
                    return False
            formulas[name] = formula
        else:
            blank_column = None
            if kind == "COALESCE":
                filtered = _snapshot_blank_filter(_split_top(inner), home, model)
                if filtered is None:
                    return False
                formula, blank_column = filtered
            transformed = _captured(formula, home, bounds, model["types"], row_markers, blank_column)
            if not transformed:
                return False
            formulas[name] = transformed
        return True
    try:
        for m in measures:
            if m.get("formula_language") != "dax" or not expand(m["name"].casefold(), m.get("formula"), set()):
                return None
    except CompileError:
        return None
    date_roles = {role for role, _, _, _ in bounds}
    if len(date_roles) != 1 or not date_roles <= roles.keys():
        return None
    if row_markers and len(formulas) != 1:
        return None
    if iterator and (not row_markers or {key[:2] for key in bounds} != {day_grain}):
        return None
    role = date_roles.pop()
    dates = roles[role]
    ds = dates["source_lineage"]
    cols = {c["name"].casefold(): c["column"] for c in ds.get("native_columns") or [] if c.get("name") and c.get("column")}
    types = {c["name"].casefold(): str(c["data_type"]).casefold() for c in dates["columns"]}
    emitted = {k.casefold() for k in native["columns"]} | {v.casefold() for v in native["columns"].values()}
    reserved = set(bounds.values()) | {"__period_zero_date"} | row_markers
    if iterator:
        reserved.add("__period_day")
    if reserved.intersection(emitted | set(model["measures"]) | {g.casefold() for g in unit["group_by"]}):
        return None
    exprs, groups = ["DATE '1899-12-30' AS __period_zero_date"], []
    extra = {"__period_zero_date": "__period_zero_date"}
    for (_, col, agg, plus_day), alias in bounds.items():
        if col not in cols or types.get(col) not in ("datetime", "date"):
            return None
        sql = f"{agg}(d.{_ident(cols[col])})"
        if plus_day:
            sql = f"COALESCE({sql}, DATE '1899-12-30') + INTERVAL '1 day'"
        exprs.append(f"{sql} AS {alias}")
        extra[alias] = alias
    # Use the reader's logical role: A2 can give both native projections one physical name.
    raw_groups = [] if grand_total else usage.get("columns", [])
    group_roles = [] if grand_total else usage.get("column_tables", [])
    if len(raw_groups) != len(group_roles) or len(raw_groups) != len(unit.get("group_by", [])):
        return None
    if iterator:
        # A fact grouping has the same member labels on every day. Calendar grouping
        # labels may have different representatives at the denser grain.
        if any(str(owner).casefold() != home.casefold() for owner in group_roles):
            return None
        day = f"d.{_ident(cols[day_grain[1]])}"
        groups.append(day)
        exprs.append(f"{day} AS __period_day")
        extra["__period_day"] = "__period_day"
    for name, owner, source in zip(raw_groups, group_roles, unit["group_by"]):
        if str(owner).casefold() == home.casefold():
            continue
        col = name.casefold()
        if str(owner).casefold() != role or col not in cols or source.casefold() in emitted:
            return None
        expr = f"d.{_ident(cols[col])}"
        if types.get(col) == "string":
            groups.append(f"LOWER(RTRIM({expr}))")
            expr = f"MIN({expr})"
        else:
            groups.append(expr)
            if row_markers and types.get(col) == "datetime":
                # An imported DateTime field can project a warehouse DATE.
                stamp = "TIMESTAMP_NTZ" if dialect == "snowflake" else "TIMESTAMP"
                expr = f"CAST({expr} AS {stamp})"
        exprs.append(f"{expr} AS {_ident(source)}")
        extra[source] = source
    predicates = _calendar_selection(unit, usage, role, cols, types, dialect)
    if predicates is None:
        return None
    date_sql = ds["native_sql"].strip().rstrip(";")
    period = "SELECT " + ", ".join(exprs) + f" FROM (\n{date_sql}\n) d"
    if predicates:
        period += " WHERE " + " AND ".join(predicates)
    if groups:
        period += " GROUP BY " + ", ".join(groups)
    fact = native["sql"].strip().rstrip(";")
    if row_markers:
        extra["__period_fact_row"] = "__period_fact_row"
        fact = f"SELECT input_rows.*, 1 AS __period_fact_row FROM (\n{fact}\n) input_rows"
    has_fact_group = any(str(owner).casefold() == home.casefold() for owner in group_roles)
    if row_markers and not has_fact_group:
        joined = (f"SELECT f.*, reporting_bounds.* FROM (\n{period}\n) reporting_bounds "
                  f"LEFT JOIN (\n{fact}\n) f ON TRUE")
    else:
        joined = f"SELECT f.*, reporting_bounds.* FROM (\n{fact}\n) f CROSS JOIN (\n{period}\n) reporting_bounds"
    new_unit = {**unit, "native_source": {**native, "sql": joined, "columns": {**native["columns"], **extra}},
                "filters": [], "totals": [], "measures": [{**m, "formula": formulas[m["name"].casefold()]} for m in unit["measures"]]}
    if iterator:
        new_unit["group_by"] = [*unit["group_by"], "__period_day"]
        new_unit["group_by_tables"] = [*(unit.get("group_by_tables") or [None] * len(unit["group_by"])), None]
    return new_unit, {**model, "measures": {**model["measures"], **formulas}, "disconnected_bounds": None}, iterator


def _native_count_domains(facts):
    """The two imported native roles of an unambiguous many-to-one relationship."""
    if facts.get("vendor") != "powerbi" or len(facts["tables"]) != 2:
        return None
    edges = [e for e in facts.get("relationships") or [] if e.get("is_active") is not False]
    if len(edges) != 1 or edges[0].get("cardinality") != "M:1" or edges[0].get("date_part_only"):
        return None
    edge = edges[0]
    roles = {t.get("logical_name") or t["name"]: t for t in facts["tables"]}
    fact, lookup = roles.get(edge.get("from_table")), roles.get(edge.get("to_table"))
    if not fact or not lookup or fact["name"].casefold() == lookup["name"].casefold():
        return None
    for t in (fact, lookup):
        source = t.get("source_lineage") or {}
        if t.get("storage_mode") != "import" or not source.get("native_sql") or source.get("refusal"):
            return None
    return fact, lookup, edge.get("cross_filter")


def _native_column_names(table):
    """Imported model fields and their actual case-preserved native projection names."""
    plain = {c["name"].casefold() for c in table["columns"] if not c.get("is_calculated")}
    return {c["name"].casefold(): c["column"] for c in table["source_lineage"].get("native_columns") or []
            if c.get("column") and c["name"].casefold() in plain}


def _qualified_field(tokens, logical, columns):
    if len(tokens) == 1 and tokens[0][0] in ("qualified", "quoted_qualified"):
        ref = tokens[0][1]
        if _table_ref(ref).casefold() == logical.casefold():
            return columns.get(_column_ref(ref).casefold())
    return None


def _weekday_class(column, lookup, date_key, weekday, dialect):
    """The two literal branches of IF(WEEKDAY(lookup[key], 2) op integer, yes, no)."""
    if column.get("formula_language") != "dax":
        return None
    head, body = _call_head(_expanded_tokens(column.get("formula"), {}))
    args = _split_top(body)
    if head != "IF" or len(args) != 3:
        return None
    cond, *labels = args
    if not all(len(s) == 1 and s[0][0] == "str" and s[0][1].startswith('"') for s in labels):
        return None
    if (len(cond) < 3 or cond[-2][0] != "op" or cond[-2][1] not in {">=", ">", "<=", "<", "="}
            or cond[-1][0] != "num" or not cond[-1][1].isdigit()):
        return None
    head, body = _call_head(cond[:-2])
    parts = _split_top(body)
    if head != "WEEKDAY" or len(parts) != 2 or parts[1] != [("num", "2")]:
        return None
    field = _qualified_field(parts[0], lookup.get("logical_name") or lookup["name"],
                             _native_column_names(lookup))
    if field != date_key:
        return None
    yes, no = (_sql_string(s[0][1], dialect) for s in labels)
    return f"CASE WHEN {weekday.format('l.' + _ident(field))} {cond[-2][1]} {cond[-1][1]} THEN {yes} ELSE {no} END"


def _lookup_metric(tokens, lookup_name, fact_name, fact_columns):
    """Return (kind, source field) only for a complete, supported aggregate expression."""
    head, body = _call_head(_strip_parens(tokens))
    if head == "COUNTROWS" and len(body) == 1:
        kind, value = body[0]
        if kind == "str" and value.startswith("'"):
            value = value[1:-1].replace("''", "'")
        elif kind != "func":
            return None
        if value.casefold() == lookup_name.casefold():
            return "exposure", None
    parts = _split_top(body)
    if head == "DIVIDE" and len(parts) == 2:
        numerator, denominator = (_lookup_metric(p, lookup_name, fact_name, fact_columns) for p in parts)
        if numerator and numerator[0] == "events" and denominator == ("exposure", None):
            return "rate", numerator[1]
    if head == "COALESCE" and len(parts) == 2 and parts[1] == [("num", "0")]:
        name, inner = _call_head(_strip_parens(parts[0]))
        field = _qualified_field(inner, fact_name, fact_columns)
        if name == "DISTINCTCOUNT" and field:
            return "events", field
    return None


def _grouped_lookup_exposure(unit, model, rules, dialect):
    groups = unit.get("group_by") or []
    pair = model.get("count_domains")
    if not groups or not pair or dialect not in {"snowflake", "duckdb"}:
        return None
    fact, lookup, direction = pair
    if unit.get("group_by_tables") != [lookup["name"]] * len(groups):
        return None
    edges = [e for e in model["graph"] if e.get("is_active") is not False]
    if len(edges) != 1:
        return None
    edge = edges[0]
    fact_columns, lookup_columns = map(_native_column_names, (fact, lookup))
    metrics = []
    for m in unit["measures"]:
        if m.get("formula_language") != "dax":
            return None
        tokens = _expanded_tokens(m.get("formula"), model["measures"])
        metric = _lookup_metric(tokens, lookup.get("logical_name") or lookup["name"],
                                fact.get("logical_name") or fact["name"], fact_columns)
        if not metric:
            return None
        metrics.append(metric)
    fields = {field for _, field in metrics if field}
    if len(fields) != 1 or not any(kind in {"exposure", "rate"} for kind, _ in metrics):
        return None
    if (direction != "single" or any(unit.get(k) for k in ("sort", "top_n", "visual_matrix"))
            or any(t.get("kind") != "grand_total" or t.get("group_by") for t in unit.get("totals") or [])
            or any(f.get("stage") != "dimension" or f.get("table") != fact["name"]
                   or f.get("op") not in {"in", "not_in", "eq"} for f in unit.get("filters") or [])):
        return Result(reason="grouped lookup exposure requires a one-way relationship and supported fact selections")
    # The source graph spells the keys as source columns, which may differ from model names.
    def join_key(table, columns, side):
        key = str(edge.get(side + "_column") or "").casefold()
        for c in table["columns"]:
            if ((c.get("source_column") or c["name"]).casefold() == key
                    and str(c.get("data_type") or "").lower() in {"date", "datetime"}):
                return columns.get(c["name"].casefold())
        return None
    fk, pk = join_key(fact, fact_columns, "from"), join_key(lookup, lookup_columns, "to")
    if not fk or not pk:
        return None
    columns = {c["name"].casefold(): c for c in lookup["columns"]}
    iso = ((rules.operator("relative_date", dialect) or {}).get("emit") or {}).get("weekday_iso", {}).get(dialect)
    if not iso:
        return None
    projections = []
    for group in groups:
        key = group.casefold()
        col = columns.get(key)
        if not col or col.get("value_labels"):
            return None
        if col.get("is_calculated"):
            expr = _weekday_class(col, lookup, pk, iso, dialect)
        else:
            expr = "l." + _ident(lookup_columns[key]) if key in lookup_columns else None
        if not expr:
            return Result(reason="a grouped lookup field needs a supported row expression")
        projections.append(expr)
    field, = fields
    aliases = [_measure_alias(m["name"]) for m in unit["measures"]]
    if len(set(aliases)) != len(aliases):
        return None
    res = Result(coverage=TRANSLATED)
    context, predicates, deferred = _plan_filters(unit, rules, "f", res, colmap=fact_columns,
                                                  dialect=dialect, text_key=model["text_key"])
    if deferred:
        return Result(reason="a grouped lookup needs a grounded predicate on the fact projection")
    selected = " AND ".join(context + predicates) or "TRUE"
    identity = "f." + _ident(field)
    if any(str(c.get("data_type") or "").lower() == "string" and fact_columns.get(c["name"].casefold()) == field
           for c in fact["columns"]):
        identity = f"UPPER(RTRIM({identity}))"
    group_cols = [f"g{i}" for i in range(len(groups))]
    projection = ", ".join(f"{expr} AS {g}" for expr, g in zip(projections, group_cols))
    # Keep the unfiltered fact keys so an orphan still supplies the model's virtual blank
    # lookup member. Only selected fact rows contribute identities. Mark actual rows on
    # both sides: SQL NULL from the outer join is not a DAX BLANK identity or a lookup row.
    source = (f"FROM (SELECT l.{_ident(pk)} AS k, 1 AS present, {projection}\n"
              f"      FROM (\n{lookup['source_lineage']['native_sql']}\n) l) d\n"
              f"FULL OUTER JOIN (SELECT f.{_ident(fk)} AS k, {identity} AS event_id, "
              f"CASE WHEN {selected} THEN 1 END AS selected\n"
              f"      FROM (\n{fact['source_lineage']['native_sql']}\n) f) s "
              "ON s.k IS NOT DISTINCT FROM d.k")
    counts = ("COUNT(DISTINCT CASE WHEN s.selected = 1 THEN s.event_id END) + "
              "COUNT(DISTINCT CASE WHEN s.selected = 1 AND s.event_id IS NULL THEN 1 END) AS events, "
              "NULLIF(COUNT(DISTINCT d.k) + COUNT(DISTINCT CASE WHEN d.present = 1 AND d.k IS NULL "
              "THEN 1 END), 0) AS exposure")
    divide = rules.function("dax", "DIVIDE", dialect)
    if not divide:
        return None
    expressions = {"exposure": "exposure", "events": "events",
                   "rate": _apply(_emit_for(divide, dialect), ["events", "exposure"], "DIVIDE")}
    # An imported DAX text dimension groups case-insensitively; keep its display label.
    text_groups = {g for g, name in zip(group_cols, groups)
                   if str(columns[name.casefold()].get("data_type") or "").casefold() == "string"}
    group_keys = [f"UPPER(RTRIM({g}))" if g in text_groups else g for g in group_cols]
    group_labels = [f"MIN({g}) AS {g}" if g in text_groups else g for g in group_cols]

    def statement(leaf):
        output = [f"{g} AS {_ident(name)}" for g, name in zip(group_cols, groups)] if leaf else []
        labels = ", ".join(group_labels) + ", " if leaf else ""
        output.extend(f"{expressions[kind]} AS {alias}" for (kind, _), alias in zip(metrics, aliases))
        sql = (f"SELECT {', '.join(output)} FROM (\nSELECT {labels}"
               f"{counts}\n{source}" + ("\nGROUP BY " + ", ".join(group_keys) if leaf else "") + "\n) counts")
        if leaf and unit.get("blank_rows") == "hidden" and all(k != "events" for k, _ in metrics):
            sql += "\nWHERE exposure IS NOT NULL"
        return sql
    res.sql = statement(True)
    res.rules_used.extend(["engine.grouped_native_lookup", divide["id"]])
    res.totals = [{"kind": "grand_total", "group_by": [], "sql": statement(False), "reason": None}
                  for _ in unit.get("totals") or []]
    return res


def _native_lookup_count(unit, model, rules, dialect, compile_unit):
    pair = model.get("count_domains")
    native = unit.get("native_source")
    if not pair or not native or any(unit.get(k) for k in
            ("group_by", "totals", "top_n", "visual_matrix", "sort")) or len(unit["measures"]) != 1:
        return None
    fact, lookup, direction = pair
    measure = unit["measures"][0]
    if measure.get("formula_language") != "dax":
        return None
    tokens = _strip_parens(_expanded_tokens(measure.get("formula"), model["measures"]))
    head, body = _call_head(tokens)
    ratio = head == "DIVIDE"
    if ratio:
        args = _split_top(body)
        if len(args) != 2:
            return None
        head, body = _call_head(_strip_parens(args[1]))
    if head != "COUNTROWS" or len(body) != 1:
        return None
    kind, name = body[0]
    if kind == "str" and name.startswith("'"):
        name = name[1:-1].replace("''", "'")
    elif kind != "func":
        return None
    lookup_name = lookup.get("logical_name") or lookup["name"]
    fact_name = fact.get("logical_name") or fact["name"]
    if name.casefold() != lookup_name.casefold():
        return None
    home = fact if ratio else lookup
    if (native["logical"].casefold() != (fact_name if ratio else lookup_name).casefold()
            or native["sql"].strip() != home["source_lineage"]["native_sql"].strip()):
        return None
    if ratio:
        # A single fact aggregate, optionally with a constant alternate for BLANK.
        # A context-changing expression needs its own plan.
        num, column = _call_head(_strip_parens(args[0]))
        if num == "COALESCE":
            parts = _split_top(column)
            if len(parts) != 2 or len(parts[1]) != 1 or parts[1][0][0] != "num":
                return None
            num, column = _call_head(_strip_parens(parts[0]))
        if (num not in {"DISTINCTCOUNT", "SUM", "AVERAGE", "COUNT", "MIN", "MAX"}
                or len(column) != 1 or column[0][0] not in ("qualified", "quoted_qualified")
                or _table_ref(column[0][1]).casefold() != fact_name.casefold()):
            return None
    filters = unit.get("filters") or []
    if not ratio and not filters:
        return None
    if direction != "single" or any(f.get("stage") != "dimension" or
            str(f.get("table") or "").casefold() != fact["name"].casefold() for f in filters):
        if ratio:
            return Result(reason="the scalar lookup count requires a separate filtered lookup domain")
        return None

    # A one-way relationship carries lookup selections to the fact. A filter on the
    # many side cannot remove lookup members, even when it leaves no fact rows.
    scoped = dict(model, count_domains=None)
    if not ratio:
        return compile_unit(dict(unit, filters=[]), rules, dialect, model=scoped)
    numerator = compile_unit(dict(unit, measures=[dict(measure, formula=_text_of(args[0]))]),
                             rules, dialect, model=scoped)
    if numerator.coverage != TRANSLATED:
        return numerator
    denominator_unit = dict(unit, warehouse_tables=[lookup["name"]], filters=[],
                            native_source={"logical": lookup_name, "sql": lookup["source_lineage"]["native_sql"],
                                           "columns": {}},
                            measures=[dict(measure, name="lookup_count", formula=_text_of(args[1]))])
    denominator = compile_unit(denominator_unit, rules, dialect, model=scoped)
    if denominator.coverage != TRANSLATED:
        return denominator
    alias = _measure_alias(measure["name"])
    rule = rules.function("dax", "DIVIDE", dialect)
    if not rule:
        return Result(reason="no DIVIDE rule for this dialect")
    expr = _apply(_emit_for(rule, dialect), [f"n.{alias}", "d.lookup_count"], "DIVIDE")
    numerator.sql = (f"SELECT {expr} AS {alias}\nFROM (\n{numerator.sql}\n) n\n"
                     f"CROSS JOIN (\n{denominator.sql}\n) d")
    numerator.rules_used.extend(r for r in [*denominator.rules_used, rule["id"]]
                                if r not in numerator.rules_used)
    return numerator


def _zero_filled(tokens):
    """Strip an optional COALESCE(expression, 0); preserve COUNTROWS' empty result otherwise."""
    from .expressions import _call_head, _split_top
    head, body = _call_head(tokens)
    parts = _split_top(body) if head == "COALESCE" else []
    if len(parts) == 2 and parts[1] == [("num", "0")]:
        return parts[0], True
    return tokens, False


def _empty_member_formula(measure, model):
    from .expressions import _call_head, _split_top, _tokens
    from .parser import _column_ref
    if measure.get("formula_language") != "dax":
        return None
    try:
        tokens, filled = _zero_filled(_tokens(measure.get("formula") or "", "dax"))
        head, body = _call_head(tokens)
        if head != "COUNTROWS":
            return None
        head, body = _call_head(body)
        args = _split_top(body)
        if head != "FILTER" or len(args) != 2:
            return None
        head, member = _call_head(args[0])
        test = args[1]
        if (head != "VALUES" or len(member) != 1 or member[0][0] not in ("qualified", "quoted_qualified")
                or len(test) != 3 or test[0][0] != "col" or test[1:] != [("op", "="), ("num", "0")]):
            return None
        # A measure reference performs context transition for each VALUES member.
        # Inlining a bare aggregation in its place would lose that distinction.
        name = _column_ref(test[0][1]).lower()
        if name in model["row_formulas"]:
            return None
        aggregate, _ = _zero_filled(_tokens(model["measures"].get(name, ""), "dax"))
        head, value = _call_head(aggregate)
        if head != "DISTINCTCOUNT" or len(value) != 1 or value[0][0] not in ("qualified", "quoted_qualified"):
            return None
        return member[0][1], value[0][1], filled
    except CompileError:
        return None


def _native_empty_member_count(unit, model, rules, dialect):
    """COUNTROWS(FILTER(VALUES(lookup key), [related distinct count] = 0))."""
    from .joins import _plan_filters
    from .parser import _column_ref, _table_ref
    from .statements import _ident, _measure_alias, _native_colmap

    pair = model.get("count_domains")
    native = unit.get("native_source") or {}
    if (not pair or pair[2] != "single" or dialect not in ("duckdb", "snowflake")
            or not native or len(unit["measures"]) != 1
            or any(unit.get(k) for k in ("group_by", "totals", "top_n", "visual_matrix", "sort"))):
        return None
    measure = unit["measures"][0]
    shape = _empty_member_formula(measure, model)
    if not shape:
        return None
    member, value, filled = shape
    fact, lookup, _ = pair
    fact_source, lookup_source = fact["source_lineage"], lookup["source_lineage"]
    fact_name = fact.get("logical_name") or fact["name"]
    lookup_name = lookup.get("logical_name") or lookup["name"]
    if (native["logical"].lower() != fact_name.lower() or native["sql"].strip() != fact_source["native_sql"].strip()
            or _table_ref(member).lower() != lookup_name.lower() or _table_ref(value).lower() != fact_name.lower()):
        return None
    edges = [e for e in model["graph"] if e.get("is_active") is not False]
    if len(edges) != 1:
        return None
    edge = edges[0]
    lookup_map = _native_colmap({c["name"]: c["column"] for c in lookup_source.get("native_columns") or []})
    fact_map = _native_colmap(native.get("columns") or {})
    member_column = _column_ref(member).lower()
    member_key = lookup_map.get(member_column)
    fact_key = fact_map.get(edge["from_column"].lower())
    if (not member_key or member_key != lookup_map.get(edge["to_column"].lower()) or not fact_key
            or _column_ref(value).lower() not in fact_map):
        return None
    key_type = model["types"].get((lookup_name.lower(), member_column), "").lower()
    fact_type = model["types"].get((fact_name.lower(), edge["from_column"].lower()), "").lower()
    if key_type != fact_type or key_type not in ("date", "datetime", "int64", "integer"):
        return None
    filters = unit.get("filters") or []
    if any(f.get("stage") != "dimension" or str(f.get("table") or "").lower() != fact["name"].lower()
           or f.get("op") not in ("eq", "in")
           or str(f.get("column") or "").lower() not in fact_map for f in filters):
        return None
    res = Result()
    # Membership in an explicitly empty list is false for every fact.
    # Keep the unfiltered facts in the join to retain the unknown lookup member.
    populated = [f for f in filters if f["op"] != "in" or f.get("value") != []]
    _, predicates, deferred = _plan_filters(dict(unit, filters=populated), rules, "src", res,
                                            fact_map, dialect=dialect, text_key=model["text_key"])
    if len(populated) != len(filters):
        predicates.append("1 = 0")
    if deferred:
        return None
    selected = " AND ".join(f"({p})" for p in predicates) or "1 = 1"
    # An unmatched fact key (even one outside the fact selection) introduces the
    # lookup's unknown BLANK member. Grouping by the lookup side of a full join
    # gathers every orphan under that one member. A selected BLANK id counts in
    # DISTINCTCOUNT, so occupation depends only on the presence of a fact row.
    count = "COUNT(*)" if filled else "NULLIF(COUNT(*), 0)"
    lookup_sql = lookup_source["native_sql"].strip().rstrip(";")
    fact_sql = fact_source["native_sql"].strip().rstrip(";")
    res.sql = (f"SELECT {count} AS {_measure_alias(measure['name'])}\nFROM (\n"
               f"  SELECT d.{_ident(member_key)}\n  FROM (\n{lookup_sql}\n  ) d\n"
               f"  FULL OUTER JOIN (\n    SELECT src.{_ident(fact_key)} AS fact_key,\n"
               f"           CASE WHEN {selected} THEN 1 ELSE 0 END AS selected_row\n"
               f"    FROM (\n{fact_sql}\n    ) src\n  ) f ON d.{_ident(member_key)} = f.fact_key\n"
               f"  GROUP BY d.{_ident(member_key)}\n  HAVING MAX(COALESCE(f.selected_row, 0)) = 0\n) empty_members")
    res.coverage = TRANSLATED
    res.rules_used.append("engine.dax_empty_lookup_members")
    return res


class _UnsupportedRange(Exception):
    pass


def _range_require(condition):
    if not condition:
        raise _UnsupportedRange


def _range_call(tokens, name, arity):
    kind, inner = _call_head(tokens)
    args = _split_top(inner)
    _range_require(kind == name and len(args) == arity)
    return args


def _range_one(tokens, kinds):
    _range_require(len(tokens) == 1 and tokens[0][0] in kinds)
    return tokens[0][1]


def _range_role(tokens):
    value = _range_one(tokens, ('str', 'func'))
    _range_require(not value.startswith('"'))
    return value.strip("'").replace("''", "'").casefold()


def _range_field(tokens):
    t = _range_one(tokens, ('qualified', 'quoted_qualified'))
    return _table_ref(t).casefold(), _column_ref(t).casefold()


def _range_var_block(tokens):
    declarations = {}
    i = 0
    while i < len(tokens) and tokens[i][1].upper() == 'VAR':
        _range_require(i + 3 < len(tokens) and tokens[i + 1][0] == 'func' and tokens[i + 2][1] == '=')
        name = tokens[i + 1][1].casefold()
        depth = 0
        j = i + 3
        while j < len(tokens):
            k, v = tokens[j]
            if not depth and k == 'func' and v.upper() in ('VAR', 'RETURN'):
                break
            depth += (k == 'lparen') - (k == 'rparen')
            j += 1
        _range_require(name not in declarations and depth == 0 and j > i + 3)
        declarations[name] = tokens[i + 3:j]
        i = j
    if declarations:
        _range_require(i < len(tokens) and tokens[i][1].upper() == 'RETURN')
        i += 1
    return declarations, tokens[i:]


def _range_distinct(expr):
    # DISTINCTCOUNT includes a real blank member and returns BLANK on an empty set.
    return f'COUNT(DISTINCT {expr}) + MAX(CASE WHEN {expr} IS NULL THEN 1 ELSE 0 END)'


class _RangeBindings:
    def __init__(self, roles, model, dialect):
        self.roles, self.types, self.dialect = roles, model['types'], dialect

    def column(self, ref, alias, allowed):
        table, name = ref
        _range_require(table in self.roles and self.types.get(ref, '').casefold() in allowed)
        cols = self.roles[table]['source_lineage']['native_columns']
        physical = [c['column'] for c in cols if c['name'].casefold() == name]
        _range_require(len(physical) == 1)
        return alias + '.' + _ident(physical[0])

    def source(self, name):
        return self.roles[name]['source_lineage']['native_sql'].strip().rstrip(';')


_RANGE_DATE = ('datetime', 'date')
_RANGE_NUMBER = ('int64', 'integer', 'double', 'decimal')
_RANGE_TEXT = ('string', 'text')


def _range_scalar(tokens, names, rules, dialect):
    # Row-only Boolean condition; never admit an implicit aggregation/context transition.
    for kind, value in tokens:
        if kind == 'func':
            _range_require(value.casefold() in names or value.upper() in ('IF', 'ISBLANK', 'NOT'))
        else:
            _range_require(kind in ('op', 'lparen', 'rparen', 'comma', 'num', 'str'))
            if kind == 'op':
                _range_require(value in ('=', '==', '<>', '>=', '<=', '>', '<', '&&', '||'))
    p = _Parser(tokens, rules, 'dax', 'row_data', dialect)
    p.vars = [names]
    return p.parse()


def _range_age_sql(end, start):
    # INT rounds a negative fractional day down. Count midnight boundaries, then
    # discount a crossing when the ending time of day is earlier.
    origin = "CAST('1899-12-30' AS TIMESTAMP)"
    a = f'COALESCE({start}, {origin})'
    b = f'COALESCE({end}, {origin})'
    return (f"(DATEDIFF('day', {a}, {b}) - CASE WHEN CAST(CAST({b} AS TIMESTAMP) AS TIME) "
            f"< CAST(CAST({a} AS TIMESTAMP) AS TIME) THEN 1 ELSE 0 END)")


def _range_range_plan(tokens, bind, home, rules):
    captured, outer = _range_var_block(tokens)
    _range_require(len(captured) == 1)
    dayvar, capture = next(iter(captured.items()))
    day = _range_field(_range_call(capture, 'MAX', 1)[0])
    _range_require(day[0] != home)
    bind.column(day, 'd', _RANGE_DATE)
    member, iterator = _range_call(outer, 'SUMX', 2)
    band = _range_role(member)
    _range_require(band in bind.roles and band not in (home, day[0]))
    variables, body = _range_var_block(iterator)
    base, filterarg = _range_call(body, 'CALCULATE', 2)
    measure = _column_ref(_range_one(base, ('col',))).casefold()
    members, condition = _range_call(filterarg, 'FILTER', 2)
    due = _range_field(_range_call(members, 'VALUES', 1)[0])
    _range_require(due[0] == home)
    bindings = {dayvar: 'i.close_at'}
    for name, value in variables.items():
        _range_require(name not in bindings)
        if len(value) == 1:
            ref = _range_field(value)
            _range_require(ref[0] == band)
            bindings[name] = bind.column(ref, 'b', _RANGE_NUMBER)
        else:
            _range_require(len(value) == 3 and value[1] == ('op', '=') and value[2][0] == 'str'
                    and value[2][1].startswith('"'))
            ref = _range_field(value[:1])
            _range_require(ref[0] == band)
            label = bind.column(ref, 'b', _RANGE_TEXT)
            literal = _quote(value[2][1][1:-1].replace('""', '"'), bind.dialect)
            bindings[name] = f"(LOWER(RTRIM(COALESCE({label}, ''))) = LOWER(RTRIM({literal})))"
    detailvars, predicate = _range_var_block(condition)
    due_vars = set()
    for name, expr in detailvars.items():
        _range_require(name not in bindings)
        if len(expr) == 1:
            _range_require(_range_field(expr) == due)
            bindings[name] = 'i.due_at'
            due_vars.add(name)
        else:
            delta = _range_call(expr, 'INT', 1)[0]
            _range_require(len(delta) == 3 and delta[0][1].casefold() == dayvar
                    and delta[1] == ('op', '-') and delta[2][1].casefold() in due_vars)
            bindings[name] = _range_age_sql('i.close_at', 'i.due_at')
    return day, band, due, measure, _range_scalar(predicate, bindings, rules, bind.dialect)


def _range_stock_plan(formula, bind, home, day, capture_predicate):
    bounds = {}
    # Reuse the period compiler's grammar and date/blank checks. Its predicate
    # operates on a fact row plus an already captured calendar bound.
    transformed = capture_predicate(formula, home, bounds, bind.types, set())
    _range_require(transformed and len(bounds) == 1)
    (date_role, date_col, agg, nextday), alias = next(iter(bounds.items()))
    _range_require((date_role, date_col) == day and agg == 'MAX')
    bindings, expr = _range_var_block(tokenize(transformed))
    _range_require(len(bindings) == 1)
    variable, arg = next(iter(bindings.items()))
    _range_require(_column_ref(_range_one(arg, ('col',))).casefold() == alias.casefold())
    count, flt = _range_call(expr, 'CALCULATE', 2)
    key = _range_field(_range_call(count, 'DISTINCTCOUNT', 1)[0])
    _range_require(key[0] == home)
    rows, cond = _range_call(flt, 'FILTER', 2)
    _range_require(_range_role(rows) == home)
    # _captured emits only parenthesized comparisons, ISBLANK and two-argument
    # COALESCE with the model's day zero. Bind each leaf without interpolating DAX.
    values = []
    for k, v in cond:
        if k in ('quoted_qualified', 'qualified'):
            ref = _range_field([(k, v)])
            _range_require(ref[0] == home)
            values.append(bind.column(ref, 'f', _RANGE_DATE))
        elif k == 'func' and v.casefold() == variable:
            values.append("(COALESCE(c.close_at, DATE '1899-12-30') + INTERVAL '1 day')" if nextday else 'c.close_at')
        elif k == 'col' and _column_ref(v) == '__period_zero_date':
            values.append("DATE '1899-12-30'")
        elif k == 'func' and v.upper() in ('ISBLANK', 'COALESCE'):
            values.append('isblank' if v.upper() == 'ISBLANK' else 'COALESCE')
        else:
            _range_require(v in ('(', ')', ',', '&&', '||', '<', '<=', '>', '>='))
            values.append({'&&':'AND', '||':'OR'}.get(v, v))
    sql = re.sub(r'isblank \( (f\.(?:"(?:[^"]|"")*"|\w+)) \)', r'(\1 IS NULL)', ' '.join(values))
    _range_require('isblank' not in sql)
    return bind.column(key, 'f', _RANGE_NUMBER + _RANGE_DATE), sql


def _range_inventory(unit, model, rules, dialect, capture, *, total=False):
    """Plan a range iterator at one visual grain, or decline unsupported contexts."""
    idx = model.get('disconnected_bounds')
    native = unit.get('native_source')
    if not idx or not native or dialect not in ('snowflake', 'duckdb'):
        return None
    roles, usages = idx
    usage = usages.get(unit.get('unit_id'))
    if not usage or any(unit.get(k) for k in ('sort', 'top_n', 'visual_matrix', 'variant_of', 'parameters')):
        return None
    home = native['logical'].casefold()
    formulas = model['measures']
    if home not in roles or native.get('sql', '').strip() != roles[home]['source_lineage']['native_sql'].strip() or not any('sumx' in f.casefold() for f in formulas.values()):
        return None
    bind = _RangeBindings(roles, model, dialect)
    if any('__bi_rng_' in bind.source(name).casefold() for name in roles):
        return None
    try:
        repo = unit['measures']
        _range_require(all(m.get('formula_language') == 'dax' and m.get('formula') == formulas.get(m['name'].casefold()) for m in repo))
        # Discover the iterator first so all denominator references can be checked.
        involved = {}
        def collect(name, path):
            _range_require(name in formulas and name not in path)
            if name in involved:
                return
            toks = tokenize(formulas[name])
            kind, inner = _call_head(toks)
            involved[name] = toks
            if kind in ('COALESCE', 'DIVIDE'):
                for a in _split_top(inner):
                    if len(a) == 1 and a[0][0] == 'col':
                        collect(_column_ref(a[0][1]).casefold(), path | {name})
        for m in repo:
            collect(m['name'].casefold(), set())
        iterator_names = [n for n, t in involved.items() if any(v.upper() == 'SUMX' for _, v in t)]
        _range_require(len(iterator_names) == 1)
        day, band, due, base, predicate = _range_range_plan(involved[iterator_names[0]], bind, home, rules)
        _range_require(base in formulas)
        fact_id, eligible = _range_stock_plan(formulas[base], bind, home, day, capture)
        populations = {'population': _range_distinct('item_id')}

        def result_expr(name, trail=()):
            _range_require(name not in trail)
            if name == base:
                return 'den.population'
            if name == iterator_names[0]:
                return 'n.hits'
            t = involved[name]
            kind, body=_call_head(t)
            args = _split_top(body)
            _range_require(kind in ('COALESCE', 'DIVIDE') and len(args) == 2)
            if kind == 'COALESCE' and _call_head(args[0])[0] == 'CALCULATE':
                _range_require(args[1] == [('num', '0')])
                stock, flt = _range_call(args[0], 'CALCULATE', 2)
                _range_require(_column_ref(_range_one(stock, ('col',))).casefold() == base)
                keep = _range_call(flt, 'KEEPFILTERS', 1)[0]
                field = _range_field(_range_call(keep, 'ISBLANK', 1)[0])
                _range_require(field == due and f'{home}[{due[1]}]' not in model['row_formulas']
                               and base not in model['row_formulas'])
                # Count distinct keys in the eligible inventory before joining ranges.
                # A real blank key contributes once, including in a group with no band hits.
                populations['missing_date'] = (
                    'COUNT(DISTINCT CASE WHEN due_at IS NULL THEN item_id END) + '
                    'MAX(CASE WHEN due_at IS NULL AND item_id IS NULL THEN 1 ELSE 0 END)')
                return 'COALESCE(den.missing_date, 0)'
            left = result_expr(_column_ref(_range_one(args[0], ('col',))).casefold(), trail+(name,))
            if kind == 'COALESCE':
                _range_require(args[1] == [('num', '0')])
                return f'COALESCE({left}, 0)'
            right = result_expr(_column_ref(_range_one(args[1], ('col',))).casefold(), trail+(name,))
            return "(" + quotient(left, f"NULLIF({right}, 0)", dialect) + ")"
        measures = [result_expr(m['name'].casefold()) for m in repo]
        groups = [] if total else usage.get('columns', [])
        owners = [] if total else usage.get('column_tables', [])
        _range_require(len(groups) == len(owners) == len(unit.get('group_by') or []) <= 1)
        axis = str(owners[0]).casefold() if groups else None
        _range_require(not groups or axis in (band, day[0], home))
        # Only filters with known logical ownership may be pushed into each source.
        filters = {name:[] for name in (day[0], band, home)}
        allowed = set()
        for f in usage.get('filters', []):
            owner = str(f.get('table', '')).casefold()
            _range_require(owner in filters and f.get('stage') == 'dimension' and f.get('op') == 'in')
            name = f['column'].casefold()
            source = bind.column((owner, name), 's', _RANGE_TEXT)
            choices = f['value'] if isinstance(f['value'], list) else [f['value']]
            _range_require(choices and all(isinstance(v, str) and v.rstrip() for v in choices))
            values = ', '.join(f'LOWER(RTRIM({_quote(v, dialect)}))' for v in choices)
            filters[owner].append(f'LOWER(RTRIM({source})) IN ({values})')
            allowed.add((name, 'in', repr(f['value'])))
        _range_require(all((str(f.get('column')).casefold(), f.get('op'), repr(f.get('value'))) in allowed
                    for f in (unit.get('filters') or [])+(unit.get('disconnected_filters') or [])))
        _range_require(all(t.get('kind') == 'grand_total' and not t.get('group_by') for t in unit.get('totals') or []))
        def source(_range_role):
            sql = f'SELECT s.* FROM (\n{bind.source(_range_role)}\n) s'
            return sql+(' WHERE '+' AND '.join(filters[_range_role]) if filters[_range_role] else '')
        axis_ref = (axis, groups[0].casefold()) if groups else None
        def group(_range_role, alias):
            return 'LOWER(RTRIM('+bind.column(axis_ref, alias, _RANGE_TEXT)+'))' if _range_role == axis and groups else '0'
        date = bind.column(day, 'd', _RANGE_DATE)
        calendar = f'SELECT {group(day[0], "d")} AS cg, MAX({date}) AS close_at FROM ({source(day[0])}) d'
        if axis == day[0]:
            calendar+=' GROUP BY 1'
        bands = f'SELECT src.*, ROW_NUMBER() OVER (ORDER BY NULL) AS "_bi_band_row" FROM ({source(band)}) src'
        _range_require(all(c['column'].casefold() != '_bi_band_row' for c in roles[band]['source_lineage']['native_columns']))
        due_at = bind.column(due, 'f', _RANGE_DATE)
        inventory = (f'SELECT c.cg, c.close_at, {group(home, "f")} AS fg, {fact_id} AS item_id, {due_at} AS due_at '
                   f'FROM __bi_rng_calendar c CROSS JOIN __bi_rng_facts f WHERE {eligible}')
        bucket = group(band, 'b')
        counts = (f'SELECT i.cg, i.fg, {bucket} AS bg, b."_bi_band_row", {_range_distinct("i.item_id")} AS counted '
                f'FROM __bi_rng_inventory i JOIN __bi_rng_bands b ON {predicate} GROUP BY 1,2,3,4')
        if axis:
            label = bind.column(axis_ref, 's', _RANGE_TEXT)
            domain = f'SELECT LOWER(RTRIM({label})) AS grp, MIN({label}) AS label FROM ({source(axis)}) s GROUP BY 1'
        else:
            domain = 'SELECT 0 AS grp'
        key = {day[0]:'cg', home:'fg', band:'bg', None:'cg'}[axis]
        aliases = _unique_aliases(unit)
        cols = [f'g.label AS {_ident(unit["group_by"][0])}'] if axis else []
        cols.extend(f'{v} AS {aliases.get(m["name"], _measure_alias(m["name"]))}' for v, m in zip(measures, repo))
        denkey = key if axis != band else '0'
        population_columns = ', '.join(f'{value} AS {alias}' for alias, value in populations.items())
        sql = (f'WITH __bi_rng_calendar AS ({calendar}), __bi_rng_facts AS ({source(home)}), __bi_rng_bands AS ({bands}), '
             f'__bi_rng_inventory AS ({inventory}), __bi_rng_per_range AS ({counts}), __bi_rng_hits AS (SELECT {key} AS grp, SUM(counted) AS hits '
             f'FROM __bi_rng_per_range GROUP BY 1), __bi_rng_den AS (SELECT {denkey} AS grp, {population_columns} '
             f'FROM __bi_rng_inventory GROUP BY 1) SELECT {", ".join(cols)} FROM ({domain}) g '
             'LEFT JOIN __bi_rng_hits n ON g.grp IS NOT DISTINCT FROM n.grp '
             f'LEFT JOIN __bi_rng_den den ON {"TRUE" if axis == band else "g.grp IS NOT DISTINCT FROM den.grp"}')
        if axis and unit.get('blank_rows') == 'hidden':
            sql+=' WHERE '+' OR '.join(f'({v}) IS NOT NULL' for v in measures)
        return Result(sql=sql, coverage=TRANSLATED, rules_used=["engine.dax_range_inventory"])
    except (CompileError, _UnsupportedRange):
        return None


_DUE_CAPTURE = 'VAR cutoff = SELECTEDVALUE(Calendar[day]) '
_DUE_POOL = '''FILTER(Fact, NOT ISBLANK(Fact[start]) && Fact[start] <= cutoff &&
           Fact[due] > cutoff && (ISBLANK(Fact[stop]) || Fact[stop] > Fact[due]))'''
_DUE_FIRST = _DUE_CAPTURE + 'VAR winner = TOPN(1, ' + _DUE_POOL + ''', Fact[due], ASC, Fact[key], ASC)
          RETURN IF(NOT ISBLANK(cutoff), MAXX(winner, Fact[result]))'''
_DUE_COUNT = _DUE_CAPTURE + 'RETURN IF(NOT ISBLANK(cutoff), COALESCE(COUNTROWS(' + _DUE_POOL + '), 0))'
_DUE_DAYS = _DUE_CAPTURE + '''VAR deadline = [reference]
          RETURN IF(NOT ISBLANK(deadline), DATEDIFF(cutoff, deadline, DAY))'''


@lru_cache(maxsize=3)
def _due_template(pattern):
    return tokenize(pattern)


def _bind_due_shape(pattern, tokens):
    expected = _due_template(pattern)
    if len(expected) != len(tokens):
        return None
    slots = {}
    variables = {'cutoff', 'winner', 'deadline'}
    for (kind, word), (actual, value) in zip(expected, tokens):
        if kind == 'qualified' and actual in ('qualified', 'quoted_qualified'):
            pairs = [(_table_ref(word), _table_ref(value)), (_column_ref(word), _column_ref(value))]
        elif kind == actual == 'col':
            pairs = [(_column_ref(word), _column_ref(value))]
        elif word == 'Fact' and (actual == 'func' or actual == 'str' and value.startswith("'")):
            pairs = [(word, value.strip("'").replace("''", "'") if actual == 'str' else value)]
        elif word in variables and actual == 'func':
            pairs = [(word, value)]
        elif kind == actual and word.casefold() == value.casefold():
            continue
        else:
            return None
        for slot, name in pairs:
            if slots.setdefault(slot, name.casefold()) != name.casefold():
                return None
    names = [slots[v] for v in variables if v in slots]
    return slots if len(names) == len(set(names)) else None


def _due_measure_plan(formula, measures):
    tokens = tokenize(formula)
    days = _bind_due_shape(_DUE_DAYS, tokens)
    if days:
        tokens = tokenize(measures.get(days['reference'], ''))
    first = _bind_due_shape(_DUE_FIRST, tokens)
    if first:
        if first['result'] == first['due']:
            output = 'days' if days else 'due'
        elif first['result'] == first['key'] and not days:
            output = 'key'
        else:
            return None
        if days and any(days[k] != first[k] for k in ('Calendar', 'day')):
            return None
        return first, output
    count = _bind_due_shape(_DUE_COUNT, tokens)
    return (count, 'count') if count and not days else None


def _next_due_context(facts):
    """Only native import roles with no relationship can form an independent date selector."""
    if facts.get('vendor') != 'powerbi':
        return None
    linked = {str(edge.get(key) or '').casefold() for edge in facts.get('relationships') or []
              for key in ('from_table', 'to_table')}
    roles = {}
    for table in facts['tables']:
        name = str(table.get('logical_name') or '').casefold()
        lineage = table.get('source_lineage') or {}
        if (name and name not in linked and table['name'].casefold() not in linked
                and table.get('storage_mode') == 'import' and lineage.get('native_sql')
                and not lineage.get('refusal')):
            roles[name] = table
    if len(roles) >= 2:
        return roles, {u['unit_id']: u for u in facts.get('usage') or [] if u.get('unit_id')}
    return None


def _due_selection(table, day, filters, dialect):
    lineage = table['source_lineage']
    names = {v['name'].casefold(): v['column'] for v in lineage.get('native_columns') or []}
    types = {names[c['name'].casefold()].casefold(): c.get('data_type') for c in table['columns']
             if c['name'].casefold() in names and not c.get('is_calculated')}
    if day not in names or types.get(names[day].casefold()) not in ('date', 'dateTime'):
        return None
    day_sql = 'd.' + _ident(names[day])
    predicates = []
    for f in filters:
        col = str(f.get('column') or '').casefold()
        source_col = names.get(col, next((v for v in names.values() if v.casefold() == col), ''))
        if (str(f.get('table') or '').casefold() != table['logical_name'].casefold()
                or f.get('stage') != 'dimension' or f.get('op') not in ('eq', 'in')
                or f.get('negated') or f.get('value_kind') or types.get(source_col.casefold()) != 'string'):
            return None
        members = f['value'] if isinstance(f.get('value'), list) else [f.get('value')]
        if not members or not all(isinstance(v, str) and v.strip() for v in members):
            return None
        choices = ', '.join(_quote(capitals(v, dialect), dialect) for v in members)
        predicates.append(f"{_Parser._text_key('d.' + _ident(source_col))} IN ({choices})")
    where = ' WHERE ' + ' AND '.join(predicates) if predicates else ''
    source = lineage['native_sql'].strip().rstrip(';')
    return (f'SELECT CASE WHEN COUNT(DISTINCT {day_sql}) = 1 AND COUNT({day_sql}) = COUNT(*) '
            f'THEN MIN({day_sql}) END AS picked FROM (\n{source}\n) d{where}')


def _compile_next_due(unit, model, dialect):
    native = unit.get('native_source')
    idx = model.get('next_due_context')
    if (not idx or not native or dialect not in ('duckdb', 'snowflake') or not unit.get('measures')
            or any(unit.get(k) for k in ('filters', 'join_graph', 'sort', 'top_n', 'parameters',
                                         'visual_matrix', 'variant_of', 'member_labels'))
            or any(t.get('kind') != 'grand_total' or t.get('group_by') for t in unit.get('totals') or [])):
        return None
    roles, usages = idx
    home = native['logical'].casefold()
    usage = usages.get(unit.get('unit_id'))
    if home not in roles or not usage or any(m.get('formula_language') != 'dax' or m.get('hidden')
            or m.get('table_calc') for m in unit['measures']):
        return None
    groups = [g.casefold() for g in unit.get('group_by') or []]
    if (groups != [g.casefold() for g in usage.get('columns') or []]
            or [str(r).casefold() for r in usage.get('column_tables') or []] != [home] * len(groups)):
        return None
    bindings, outputs = {}, []
    for measure in unit['measures']:
        formula = measure.get('formula') or ''
        if 'SELECTEDVALUE' not in formula.upper():
            return None
        try:
            plan = _due_measure_plan(formula, model['measures'])
        except CompileError:
            return None
        if not plan:
            return None
        bound, output = plan
        for slot in ('Calendar', 'Fact', 'day', 'start', 'due', 'stop', 'key'):
            if slot in bound and bindings.setdefault(slot, bound[slot]) != bound[slot]:
                return None
        outputs.append(output)
    role = bindings['Calendar']
    if bindings['Fact'] != home or role == home or role not in roles:
        return None
    usage_filters = usage.get('filters') or []
    for filt in unit.get('disconnected_filters') or []:
        if not any(all(filt.get(k) == other.get(k) for k in
                       ('table', 'column', 'op', 'stage', 'value', 'negated', 'value_kind')) for other in usage_filters):
            return None
    selected = _due_selection(roles[role], bindings['day'], usage_filters, dialect)
    if selected is None:
        return None
    cols = {c.casefold(): v for c,v in native['columns'].items()}
    types = model['types']
    for slot in ('start', 'due', 'stop'):
        col = bindings[slot]
        if col not in cols or types.get((home, col)) not in ('dateTime', 'date'):
            return None
    if 'key' in bindings and (bindings['key'] not in cols or types.get((home, bindings['key'])) != 'string'):
        return None
    if any(g not in cols or (home, g) not in types or (home, g) in model.get('labels', {}) for g in groups):
        return None
    aliases = slugs.unique_column_aliases([m['name'] for m in unit['measures']])
    labels = [aliases.get(m['name'], slugs.column_alias(m['name'])) for m in unit['measures']]
    if len({n.casefold() for n in [*labels, *(cols[g] for g in groups)]}) != len(labels) + len(groups):
        return None
    source = native['sql'].strip().rstrip(';')
    # Never shadow an unqualified name read by either native query.
    if any(name in (source + selected).casefold() for name in ('queue_selection', 'queue_ranked')):
        return None

    def statement(grain):
        def fact(slot):
            return 't.' + _ident(cols[bindings[slot]])
        due, start, stop = (fact(k) for k in ('due', 'start', 'stop'))
        # DAX comparisons coerce a blank date to serial zero.
        due_value = f"COALESCE({due}, DATE '1899-12-30')"
        eligible = (f'p.picked IS NOT NULL AND {start} IS NOT NULL AND {start} <= p.picked '
                    f'AND {due_value} > p.picked AND ({stop} IS NULL OR {stop} > {due_value})')
        group_sql = ['t.' + _ident(cols[g]) for g in grain]
        group_keys = [_Parser._text_key(v) if types[(home,g)] == 'string' else v for g,v in zip(grain,group_sql)]
        fields = [f'{v} AS g{i}, {k} AS k{i}' for i,(v,k) in enumerate(zip(group_sql,group_keys))]
        fields += [eligible + ' AS eligible', due + ' AS due']
        if 'key' in bindings:
            key = fact('key')
            partition = 'PARTITION BY ' + ', '.join(group_keys) + ' ' if group_keys else ''
            order = (f'CASE WHEN {eligible} THEN 0 ELSE 1 END, {due} ASC NULLS FIRST, '
                     f'{_Parser._text_key(key)} ASC NULLS FIRST')
            fields += [key + ' AS ident', f'RANK() OVER ({partition}ORDER BY {order}) AS pos']
        ranked = f"SELECT {', '.join(fields)} FROM (\n{source}\n) t CROSS JOIN queue_selection p"
        select = [f'MIN(g{i}) AS {_ident(cols[g])}' for i,g in enumerate(grain)]
        chosen_day = 'MAX(CASE WHEN eligible AND pos = 1 THEN due END)'
        as_of = '(SELECT picked FROM queue_selection)'
        values = {'days': f"DATEDIFF('day', {as_of}, {chosen_day})", 'due': chosen_day,
                  'key': 'MAX(CASE WHEN eligible AND pos = 1 THEN ident END)',
                  'count': f'CASE WHEN {as_of} IS NOT NULL THEN COUNT(CASE WHEN eligible THEN 1 END) END'}
        selected_values = [values[output] for output in outputs]
        select.extend(f'{v} AS {label}' for v,label in zip(selected_values, labels))
        grouping = ' GROUP BY ' + ', '.join(f'k{i}' for i in range(len(grain))) if grain else ''
        if grain and unit.get('blank_rows') == 'hidden':
            grouping += ' HAVING ' + ' OR '.join(f'{v} IS NOT NULL' for v in selected_values)
        return (f'WITH queue_selection AS (\n{selected}\n), queue_ranked AS (\n{ranked}\n)\n'
                f"SELECT {', '.join(select)} FROM queue_ranked{grouping}")

    result = Compiled(sql=statement(groups), coverage=TRANSLATED, rules_used=['engine.dax_next_due_row'])
    if unit.get('totals'):
        result.totals = [{'kind': 'grand_total', 'group_by': [], 'sql': statement([]), 'reason': None}]
    return result


# Said where an accented letter is picked or named. That a table holds two such names can't be seen here (`_Parser._text_key`).
_ACCENTS = ("SQLite tells an accented small letter from its capital (é and É), and Power BI doesn't: two names that differ only in that "
            "stay two here.")


def _too_deep(sql: str, dialect: str) -> bool:
    """Whether a statement has more brackets and CASE expressions inside one another than the engine's own reader of SQL
    takes. It takes about forty, so a statement with up to 25 isn't tried."""
    depth = deepest = 0
    for mark in re.findall(r"'[^']*'|[()]|\bCASE\b|\bEND\b", sql):
        depth += {"(": 1, "CASE": 1, ")": -1, "END": -1}.get(mark, 0)
        deepest = max(deepest, depth)
    if deepest > 25:
        import sqlglot  # noqa: PLC0415
        try:
            sqlglot.parse_one(sql, read=dialect)
        except RecursionError:
            return True
        except sqlglot.errors.SqlglotError:
            return False
    return False


class FormulaCompiler:
    """The compile part of the reader socket (`sockets.BIReader`), shared by the built-in
    readers. A reader mixes it in and declares its `languages`; A3 calls `prepare` once per
    model and `compile_unit` once per unit, and the A3b gate calls `compile_unit` with no model
    on each regression case."""

    compiler_rules = RULES
    compiler_corpus = CORPUS

    def prepare(self, facts: dict) -> dict:
        """What compiling a unit of this ONE model needs: names are looked up only within the
        model that declares them."""
        cols_of = {t["name"]: {(c["source_column"] or c["name"]).lower() for c in t["columns"]}
                   for t in facts["tables"]}
        # Every DAX measure's formula, so a measure that references another is compiled from
        # it.
        measure_formulas = {m["name"].lower(): m["formula"] for m in facts["measures"]
                            if m.get("formula") and m.get("formula_language") == "dax"}
        qualified_measures = qualified_dax_measures(facts)
        # A measure named with a trailing or leading space (`[Margin (%) LFL ]`) is referenced
        # with it, but a reference is read without it (`_column_ref`): it is found under the
        # trimmed name too, where no other measure has that name.
        for k, f in list(measure_formulas.items()):
            measure_formulas.setdefault(k.strip(), f)
        # TABLEAU: a calc references other calcs (and dimension calcs) by name too, so they
        # are inlined the same way. And a TABLEAU PARAMETER (`[Parameters].[X]`) is fixed to
        # its DECLARED DEFAULT — trap 4: the branch the dashboard shows when nobody touches
        # the control — and every object compiled through one says so in a gotcha.
        tp = _tparams.Params(facts)
        interactions = list(facts.get("interactions") or [])
        for k, f in tp.inline_index().items():
            measure_formulas.setdefault(k, f)
        # A DAX CALCULATED COLUMN is an expression over its own row, not a warehouse column:
        # a unit grouping or filtering by it, and a measure aggregating it, compile its
        # formula. Keyed by `table[column]` (how DAX names it) and, where no plain column or
        # measure takes the bare name and no other table's calculated column shares it, by
        # the bare name too.
        plain = {(c.get("source_column") or c["name"]).lower() for t in facts["tables"]
                 for c in t["columns"] if not c.get("is_calculated")}
        bare: dict[str, set[str]] = {}
        row_formulas: set[str] = set()
        for t in facts["tables"]:
            for c in t["columns"]:
                if not (c.get("is_calculated") and c.get("formula")
                        and c.get("formula_language") == "dax"):
                    continue
                for tn in {str(t.get("logical_name") or ""), str(t["name"])} - {""}:
                    key = f"{tn.lower()}[{c['name'].lower()}]"
                    measure_formulas.setdefault(key, c["formula"])
                    row_formulas.add(key)
                bare.setdefault(c["name"].lower(), set()).add(c["formula"])
        for k, formulas in bare.items():
            if len(formulas) == 1 and k not in plain and k not in measure_formulas:
                measure_formulas[k] = next(iter(formulas))
                row_formulas.add(k)
        # Each column's data type, by every name its table goes by: text is compared as the
        # model holds it, and a date set is read only over a date column.
        types: dict[tuple[str, str], str] = {}
        for t in facts["tables"]:
            names = {str(t.get("logical_name") or ""), str(t["name"]), _bare(t["name"])} - {""}
            for c in t["columns"]:
                if not c.get("data_type"):
                    continue
                for tn in names:
                    for cn in {c["name"], c.get("source_column") or c["name"]}:
                        types.setdefault((tn.lower(), str(cn).lower()), str(c["data_type"]))
        # Model table (lower) -> the warehouse table it reads, so a measure naming a column of
        # another table is refused instead of being read off this statement's table.
        table_of = {str(t.get("logical_name") or t["name"]).lower(): t["name"]
                    for t in facts["tables"]}
        # A `formula_language: sql` measure (the core's own language) is PLACED in its model by
        # ROLE (lib/declared): two roles over one table are two joins, and a name the formula
        # uses is expanded to what it stands for. No other language reads it.
        declared = (_declared.Model.of(facts)
                    if any(m.get("formula_language") == "sql" for m in facts["measures"])
                    else None)
        # Every relationship of the model on warehouse tables: a measure may read a column of
        # a table its unit does not (a CALCULATE filter on a dimension's column).
        graph = [{**r, "from_table": table_of.get(str(r.get("from_table") or "").lower(),
                                                  r.get("from_table")),
                  "to_table": table_of.get(str(r.get("to_table") or "").lower(),
                                           r.get("to_table"))}
                 for r in _bi_models.edges_on_source_columns(facts.get("relationships") or [],
                                                             facts["tables"])
                 if r.get("from_table") and r.get("to_table")]
        # A model whose formulas are DAX compares text as DAX does: without case, and a
        # column's value without its trailing spaces (seen live). Decided from the model's
        # own language, never from which tool it came from.
        text_key = any(m.get("formula_language") == "dax" for m in facts["measures"]) or any(
            c.get("formula_language") == "dax" for t in facts["tables"] for c in t["columns"])
        # A table the reader gave a statement of its own (`source_lineage.statement`), by its
        # name; and each column a formula names otherwise than its table reads it.
        statements = {t["name"]: (t.get("source_lineage") or {})["statement"]
                      for t in facts["tables"]
                      if (t.get("source_lineage") or {}).get("statement")}
        renames: dict[tuple[str, str], str] = {}
        for t in facts["tables"]:
            for c in t["columns"]:
                src = c.get("source_column")
                if src and not c.get("is_calculated") and str(src).lower() != str(
                        c["name"]).lower():
                    renames[(_bare(t["name"]), str(c["name"]).lower())] = str(src)
        # The labels a view shows for a column's values (aliases), by (table, column) and by
        # the bare column where one table holds it.
        labels: dict[tuple[str, str], list[dict]] = {}
        for t in facts["tables"]:
            for c in t["columns"]:
                if c.get("value_labels"):
                    shown = [{**each, "value": Text(each["value"])} if is_text(c.get("data_type")) and isinstance(each.get("value"), str) else each
                             for each in c["value_labels"]]
                    for tn in {str(t.get("logical_name") or ""), str(t["name"]), ""} - {None}:
                        for cn in {c["name"], c.get("source_column") or c["name"]}:
                            labels.setdefault((tn.lower(), str(cn).lower()), shown)
        # Calculation groups by every name their table goes by: the column naming the items
        # and each item's DAX (`_calculation_items`).
        calc_groups: dict[str, dict] = {}
        for t in facts["tables"]:
            cg = t.get("calculation_group")
            if cg:
                for key in {str(t.get("logical_name") or ""), str(t["name"]),
                            _bare(t["name"])} - {""}:
                    calc_groups[key.lower()] = {"column": str(cg["column"]).lower(),
                                                "items": list(cg.get("items") or []),
                                                "precedence": cg.get("precedence")}
        inline_items = {}
        if calc_groups:
            names = {m["name"].lower(): m["name"] for m in facts["measures"]
                     if m.get("formula_language") == "dax" and m.get("formula")}
            for name in names:
                original = measure_formulas[name]
                expanded = _inline_calculation_item(original, calc_groups, measure_formulas, names)
                if expanded is not None:
                    inline_items[name, original] = expanded
        # A table whose rows the file fixes and no relationship reaches: a parameter, read
        # off its rows per unit (`fixedtables`).
        from metrics_agent.plugs.readers import fixedtables as _fixed  # noqa: PLC0415
        fixed = _fixed.index(facts, facts.get("relationships") or [])
        # A scalar may read a different model role even when both queries name one warehouse
        # object. Only fully isolated roles can be evaluated independently of every group.
        linked = {str(r.get(k) or "").lower() for r in facts.get("relationships") or []
                  for k in ("from_table", "to_table")}
        isolated = {}
        for table in facts["tables"]:
            name = str(table.get("logical_name") or "").lower()
            lin = table.get("source_lineage") or {}
            if name and name not in linked and lin.get("native_sql") and not lin.get("refusal"):
                isolated[name] = {"sql": lin["native_sql"], "columns": {
                    c["name"].lower(): c["column"] for c in lin.get("native_columns") or []},
                    "direct": table.get("storage_mode") == "directquery"}
        group_roles = {u["unit_id"]: {str(t or "").lower() for t in u.get("column_tables") or []}
                       for u in facts.get("usage") or []}
        return {"value_filter_behavior": facts.get("value_filter_behavior"), "lengths": {},
                "context_tables": facts["tables"], "isolated_native": isolated, "group_roles": group_roles,
                "next_due_context": _next_due_context(facts),
                "count_domains": _native_count_domains(facts),
                "disconnected_bounds": _disconnected_calendars(facts), "columns": cols_of,
                "measures": measure_formulas, "qualified_measures": qualified_measures,
                "params": tp, "inline_items": inline_items,
                "calc_groups": calc_groups, "fixed": fixed, "interactions": interactions,
                "labels": labels,
                "table_of": table_of, "declared": declared, "graph": graph,
                "types": types, "row_formulas": row_formulas, "text_key": text_key,
                "statements": statements, "renames": renames,
                # Tables read from the source on every query (DirectQuery): there the source
                # compares and groups text, with case and trailing spaces.
                "source_compared": {str(t["name"]).lower() for t in facts["tables"]
                                    if t.get("storage_mode") == "directquery"}}

    def compile_unit(self, unit: dict, rules, dialect: str, *, model: dict | None = None,
                     columns: dict[str, set[str]] | None = None,
                     logical: dict[str, str] | None = None,
                     table_of: dict[str, str] | None = None,
                     types: dict[tuple[str, str], str] | None = None) -> Compiled:
        qualified = model.get("qualified_measures", frozenset()) if model else frozenset()
        token = _QUALIFIED_MEASURES.set(qualified)
        try:
            made = self._compile_model_unit(unit, rules, dialect, model, columns, logical, table_of, types)
            too_deep = _too_deep(made.sql, dialect)
        except RecursionError:
            too_deep = True
        finally:
            _QUALIFIED_MEASURES.reset(token)
        if too_deep:
            return Compiled(reason=f"measure {', '.join(repr(m['name']) for m in unit.get('measures') or [])}: {TOO_DEEP}")
        if dialect == "sqlite" and "UPPER(RTRIM(" in made.sql and any(
                ord(letter) > 127 and letter.upper() != letter.lower() for text in re.findall(r"'[^']*'", made.sql) for letter in text):
            made.gotchas.append(_ACCENTS)
        return made

    def _compile_model_unit(self, unit, rules, dialect, model, columns, logical, table_of, types):
        """The shapes this package knows, then DAX's own rules (context.py) for what those refuse. The rules go first
        where the shapes would leave out a choice that a person made on the page."""
        from .context import compile_in_context
        from .context_routing import (calendar_filter, dax_unit, disconnected_reads, needs_filter_context, own_column, own_step,
                                      selection_needs_context)

        options = dict(model=model, columns=columns, logical=logical, table_of=table_of, types=types)
        for m in unit.get("measures") or [] if model else []:
            if m.get("formula") and too_long(m["formula"], m.get("formula_language"), model["measures"], model["lengths"]):
                return Compiled(reason=f"measure {m['name']!r}: the compiled expression is too large to run, {TOO_LONG}")
        unit = typed_unit(unit, types or model and model["types"])
        if not model or not dax_unit(unit):
            return self._pattern_unit(unit, rules, dialect, **options)
        if own_column(unit, model) or calendar_filter(unit, model) or selection_needs_context(unit, model):
            return compile_in_context(unit, model, rules, dialect)
        choices = disconnected_reads(unit, model)
        result = self._pattern_unit(unit, rules, dialect, **options)
        if own_step(result.sql, model):
            return compile_in_context(unit, model, rules, dialect)
        if "engine.dax_constant_share" in result.rules_used:
            return result
        proven = set(result.rules_used)
        if result.coverage == TRANSLATED and (proven & {"engine.dax_range_inventory", "engine.dax_calendar_selection"}
                or not choices and proven & {"engine.dax_calculation_items", "engine.dax_calculation_item",
                                             "engine.grouped_native_lookup"}):
            return result
        guarded = needs_filter_context(unit, model)
        if choices or guarded or result.coverage != TRANSLATED:
            refused_totals = {}
            for i, total in enumerate(result.totals):
                if total.get("reason"):
                    groups = total.get("group_by") or []
                    owners = dict(zip(unit.get("group_by") or [], unit.get("group_by_tables") or []))
                    grain = dict(unit, totals=[], group_by=groups, group_by_tables=[owners.get(g) for g in groups])
                    if "engine.dax_constant_share" in self._pattern_unit(grain, rules, dialect, **options).rules_used:
                        refused_totals[i] = dict(total, sql=None)
            requested = unit.get("totals") or []
            sub = dict(unit, totals=[t for i, t in enumerate(requested) if i not in refused_totals]) if refused_totals else unit
            exact = compile_in_context(sub, model, rules, dialect)
            if exact.coverage == TRANSLATED:
                if refused_totals:
                    totals = iter(exact.totals)
                    exact.totals = [refused_totals[i] if i in refused_totals else next(totals) for i in range(len(requested))]
                return exact
            picks = [f for f in unit.get("filters") or [] if f.get("stage") == "dimension"]
            bounded = proven & {"engine.dax_bound_of_the_row", "engine.dax_time_running_total"}
            single_rank = ("engine.dax_rankx" in proven and len(picks) == 1 and picks[0].get("op") == "in"
                           and (isinstance(picks[0].get("value"), (str, int, float))
                                or isinstance(picks[0].get("value"), list) and len(picks[0]["value"]) == 1))
            picked_tables = {f.get("table") for f in picks} | set(unit.get("group_by_tables") or [])
            if (not choices and result.coverage == TRANSLATED and len(picks) <= 1 and len(picked_tables) <= 1
                    and (bounded or single_rank)):
                return result
            if guarded and result.coverage != REFUSED:
                result = exact
            elif choices and not (result.coverage == TRANSLATED and set(result.rules_used) & {
                    "engine.dax_selected_or_leading", "engine.dax_next_due_row", "engine.dax_range_inventory",
                    "engine.dax_calendar_selection"}):
                result = Compiled(reason="The choice on " + ", ".join(sorted(choices)) + " cannot be applied.")
            if (result.coverage != TRANSLATED and len(unit["measures"]) > 1 and not _unique_aliases(unit)
                    and not unit.get("sort") and not unit.get("top_n")
                    and all(f.get("stage") == "dimension" for f in unit.get("filters") or [])):
                parts = []
                for measure in unit["measures"]:
                    sub = dict(unit, measures=[measure])
                    part = self._compile_model_unit(sub, rules, dialect, model, columns, logical, table_of, types)
                    if part.coverage != TRANSLATED or not part.sql:
                        return result
                    parts.append((sub, part))
                joined = _joined_statements(unit, parts, rules, dialect)
                for i, total in enumerate(unit.get("totals") or []):
                    if any(i >= len(r.totals) or not r.totals[i].get("sql") for _, r in parts):
                        return result
                    groups = total.get("group_by") or []
                    leaves = [(dict(u, group_by=groups), Compiled(sql=r.totals[i]["sql"])) for u, r in parts]
                    subtotal = _joined_statements(dict(unit, group_by=groups), leaves, rules, dialect)
                    joined.totals.append(dict(total, sql=subtotal.sql, reason=subtotal.reason))
                joined.gotchas = list(dict.fromkeys(g for _, r in parts for g in r.gotchas))
                return joined
        return result

    def _pattern_unit(self, unit: dict, rules, dialect: str, *, model: dict | None = None,
                     columns: dict[str, set[str]] | None = None,
                     logical: dict[str, str] | None = None,
                     table_of: dict[str, str] | None = None,
                     types: dict[tuple[str, str], str] | None = None) -> Compiled:
        if model is None:
            return compile_unit(unit, rules, dialect, columns=columns, logical=logical,
                                table_of=table_of, types=types)
        ranged = _range_inventory(unit, model, rules, dialect, _captured)
        if ranged is not None:
            if unit.get("totals"):
                whole = dict(unit, group_by=[], group_by_tables=[], totals=[])
                total = _range_inventory(whole, model, rules, dialect, _captured, total=True)
                if total is None:
                    return compile_unit(unit, rules, dialect, columns=columns, logical=logical,
                                        table_of=table_of, types=types)
                ranged.totals = [{"kind":"grand_total", "group_by":[], "sql":total.sql, "reason":None}]
            return ranged
        captured = _with_calendar_bounds(unit, model, dialect)
        if captured is not None:
            def compile_bounds(pair):
                bound_unit, bound_model, iterator = pair
                result = self._pattern_unit(bound_unit, rules, dialect, model=bound_model, columns=columns,
                                           logical=logical, table_of=table_of, types=types)
                if iterator and result.sql:
                    groups = bound_unit["group_by"][:-1]
                    keys = [f"g{i}" for i in range(len(groups))]
                    select = [f"{key} AS {_ident(name)}" for key, name in zip(keys, groups)]
                    select.append(f"{aggregate(iterator, 'v', dialect)} AS {_measure_alias(bound_unit['measures'][0]['name'])}")
                    cols = ", ".join([*keys, "day_key", "v"])
                    result.sql = f"SELECT {', '.join(select)} FROM (\n{result.sql}\n) daily({cols})"
                    if keys:
                        result.sql += " GROUP BY " + ", ".join(keys)
                return result
            result = compile_bounds(captured)
            result.rules_used.append("engine.dax_calendar_selection")
            if result.sql and unit.get("totals"):
                # An interval across quarters must capture its boundaries at the total grain.
                whole = dict(unit, group_by=[], group_by_tables=[], totals=[])
                pair = _with_calendar_bounds(whole, model, dialect, grand_total=True)
                if pair is not None:
                    total = compile_bounds(pair)
                    result.totals = [{"kind": "grand_total", "group_by": [], "sql": total.sql or None,
                                      "reason": total.reason or None}]
                    if not total.sql:
                        result.coverage = PARTIAL
            return result
        grouped = _grouped_lookup_exposure(unit, model, rules, dialect)
        if grouped is not None:
            return grouped
        count = _native_lookup_count(unit, model, rules, dialect, self._pattern_unit)
        if count is not None:
            return count
        empty = _native_empty_member_count(unit, model, rules, dialect)
        if empty is not None:
            return empty
        tp = model["params"]
        model_measures = list(unit["measures"])
        if model.get("inline_items"):
            replacements = model["inline_items"]
            # Decide at the visual's original context, before a recursive compilation
            # removes a calculation group or its ordinal from the filters or axes.
            model = dict(model, inline_items={})
            if not unit.get("filters") and not unit.get("group_by"):
                formulas = {k: replacements.get((k, v), v) for k, v in model["measures"].items()}
                mapped = [{**m, "formula": replacements.get((m["name"].lower(), m["formula"]), m["formula"])}
                          if m.get("formula_language") == "dax" and m.get("formula") else m
                          for m in model_measures]
                groups = {key: key for key in model["calc_groups"]}
                if not any(_tables_read(m.get("formula") or "", formulas, groups) for m in mapped):
                    model = dict(model, measures=formulas)
                    unit = dict(unit, measures=mapped)
        # A filter's own expression (a condition, a Top N's ranking) names parameters too, and
        # a Top N's count may be one (`n_parameter`, already its current value).
        exprs = [str(v.get(k)) for f in unit.get("filters") or []
                 for v in [f.get("value")] if isinstance(v, dict)
                 for k in ("expression", "by") if v.get(k)]
        used = sorted(set(tp.used([m.get("formula") or "" for m in unit["measures"]] + exprs))
                      | {str(f["value"]["n_parameter"]) for f in unit.get("filters") or []
                         if isinstance(f.get("value"), dict)
                         and f["value"].get("n_parameter") in tp.default})

        def fixed(f: dict) -> dict:
            v = f.get("value")
            if not isinstance(v, dict) or not any(v.get(k) for k in ("expression", "by")):
                return f
            return {**f, "value": {**v, **{k: tp.fix(v[k]) for k in ("expression", "by")
                                           if v.get(k)}}}
        unit = {**unit, "measures": [{**m, "formula": tp.fix(m.get("formula"))}
                                     for m in unit["measures"]],
                "filters": [fixed(f) for f in unit.get("filters") or []]}
        if unit.get("native_source"):
            home = unit["native_source"]["logical"].lower()
            if not unit.get("group_by") or model.get("group_roles", {}).get(unit["unit_id"]) == {home}:
                unit["_isolated_native"] = model.get("isolated_native", {})
        labels = model.get("labels") or {}
        if labels:
            gbt = list(unit.get("group_by_tables") or [])
            shown = {}
            for i, g in enumerate(unit.get("group_by") or []):
                t = str(gbt[i] if i < len(gbt) and gbt[i] else "").lower()
                hit = labels.get((t, str(g).lower())) or labels.get(("", str(g).lower()))
                if hit:
                    shown[str(g).lower()] = hit
            if shown:
                unit["member_labels"] = shown
        if model.get("fixed"):
            from metrics_agent.plugs.readers import fixedtables as _fixed  # noqa: PLC0415
            done = _fixed.compile_with_fixed(
                unit, model, lambda u, m: self._pattern_unit(
                    u, rules, dialect, model=m, columns=columns, logical=logical,
                    table_of=table_of, types=types), dialect)
            if done is not None:
                return done
        if model.get("calc_groups"):
            expanded = _calculation_items(unit, model["calc_groups"], lambda u: self._pattern_unit(
                u, rules, dialect, model=model, columns=columns, logical=logical,
                table_of=table_of, types=types), rules, dialect)
            if expanded is not None:
                return expanded
        renewal = _compile_next_due(unit, model, dialect)
        if renewal is not None:
            return renewal
        native = unit.get("native_source")
        if native and native["sql"] in (model.get("statements") or {}).values() and _compile_leading_rows(
                unit, rules, dialect, model["measures"], model.get("types"), bool(model.get("text_key"))) is None:
            # The query as it was typed is a table of the model like any other.
            unit = dict(unit, native_source=None)
        res = compile_unit(unit, rules, dialect, columns=model["columns"],
                           measures=model["measures"], table_of=model["table_of"],
                           model=model.get("declared"), model_graph=model.get("graph"),
                           types=model.get("types"), row_formulas=model.get("row_formulas"),
                           text_key=("source" if any(
                               str(t).lower() in (model.get("source_compared") or set())
                               for t in unit.get("warehouse_tables") or [])
                               else bool(model.get("text_key"))),
                           renames=model.get("renames"), table_sql=model.get("statements"),
                           tableau=model.get("tableau"))
        if res.coverage == REFUSED or not res.sql:
            return res
        # A partial result names its own gaps (`compile_unit`); they are kept as they are. The
        # old rescan of the formulas for a fixed token list replaced nothing it could name with
        # an EMPTY list, which is how a partial unit reached its candidate saying nothing.
        if tp.viewer and tp.viewer_used(
                [m.get("formula") or "" for m in model_measures] + exprs
                + [f"[{g}]" for g in unit.get("group_by") or []]
                + [f"[{f.get('column')}]" for f in unit.get("filters") or []
                   if f.get("column")]):
            res.gotchas.append(
                f"Compiled for the run's viewer ({tp.viewer.get('source') or 'viewer.json'}): "
                f"its domain and group tests return what this identity sees; another viewer "
                f"sees other rows.")
        if used:
            res.gotchas.append(
                "Tableau parameter(s) fixed at their DECLARED DEFAULT: "
                + ", ".join(f"[{p}] = {tp.value.get(p, tp.default.get(p))}" for p in used)
                + ". On the dashboard a user can change them; this statement is the default "
                  "view only.")
        # A SET OR PARAMETER AN ACTION CHANGES (`bi_facts.interactions`): the statement is
        # for the state the file saved; the dashboard's follows the viewer's selection.
        text = " ".join([m.get("formula") or "" for m in model_measures] + exprs
                        + [f"[{g}]" for g in unit.get("group_by") or []]
                        + [f"[{f.get('column')}]" for f in unit.get("filters") or []
                           if f.get("column")]).lower()
        for act in model.get("interactions") or []:
            hit = (act["target"] in used if act["kind"] == "parameter_action"
                   else f"[{str(act['target']).lower()}]" in text)
            if hit:
                what = ("set" if act["kind"] == "set_action" else "parameter")
                src = (f" from {', '.join(act['sources'])}" if act.get("sources") else "")
                res.gotchas.append(
                    f"The {what} [{act['target']}] is changed by an action"
                    f"{(' (' + act['activation'] + src + ')') if act.get('activation') else src}"
                    f": compiled for the {'members' if what == 'set' else 'value'} the "
                    f"workbook saved; on the dashboard it follows the viewer's selection.")
        return res


# The sibling modules' names, imported after this module's own definitions: the modules
# call each other, and a name is looked up only when a function runs.
from .parser import (  # noqa: E402
    _Parser,
    qualified_dax_measures,
    _column_ref,
    _table_ref,
    _sql_string,
    _quote,
    tokenize,
)
from .expressions import (  # noqa: E402
    _apply,
    _emit_for,
    _call_args,
    _call_head,
    _split_top,
)
from .statements import (  # noqa: E402
    _compile_leading_rows,
    _strip_parens,
    _unique_aliases,
    _ident,
    _leaf_names,
    _joined_statements,
    _measure_alias,
    _text_of,
    _tables_read,
)
from .units import (  # noqa: E402
    compile_unit,
)
from .joins import (  # noqa: E402
    _expanded_tokens,
    is_text,
    too_long,
    typed_unit,
    _plan_filters,
    _bare,
)
