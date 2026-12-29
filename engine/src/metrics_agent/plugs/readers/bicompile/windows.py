# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Atlan Pte. Ltd.
"""RANKX, TOPN as a filter, and OFFSET, INDEX and WINDOW: the members of a column ranked or moved along. Part of bicompile; see
__init__.py."""
from __future__ import annotations

import re

from metrics_agent.plugs.readers.numeric_sql import comes_before
from metrics_agent.sockets import PARTIAL, REFUSED, TRANSLATED
from .common import CompileError, Result


# What evaluates its own rows, so that a row around it filters nothing unless a CALCULATE makes a filter of it.
_AGGREGATES = {"SUM", "AVERAGE", "MIN", "MAX", "COUNT", "COUNTA", "COUNTROWS", "COUNTBLANK", "DISTINCTCOUNT", "DISTINCTCOUNTNOBLANK", "MEDIAN",
               "PRODUCT", "GEOMEAN", "AVERAGEA", "MINA", "MAXA", "STDEV.P", "STDEV.S", "VAR.P", "VAR.S", "PERCENTILE.INC", "PERCENTILE.EXC",
               "SUMX", "AVERAGEX", "MINX", "MAXX", "COUNTX", "COUNTAX", "MEDIANX", "PRODUCTX", "GEOMEANX", "STDEVX.P", "STDEVX.S", "VARX.P", "VARX.S",
               "PERCENTILEX.INC", "PERCENTILEX.EXC", "RANKX", "CONCATENATEX", "SELECTEDVALUE", "HASONEVALUE"}
_CALCULATES = {"CALCULATE", "CALCULATETABLE", "TOTALMTD", "TOTALQTD", "TOTALYTD"}
# The functions that keep whole numbers and decimals exact.
_EXACT = {"SUM", "MIN", "MAX", "COUNT", "COUNTA", "COUNTROWS", "COUNTBLANK", "DISTINCTCOUNT", "DISTINCTCOUNTNOBLANK", "SUMX", "MINX", "MAXX", "COUNTX", "COUNTAX",
          "CALCULATE", "CALCULATETABLE", "FILTER", "ALL", "ALLSELECTED", "ALLEXCEPT", "ALLNOBLANKROW", "REMOVEFILTERS", "KEEPFILTERS", "USERELATIONSHIP",
          "CROSSFILTER", "VALUES", "DISTINCT", "RELATED", "RELATEDTABLE", "IF", "SWITCH", "COALESCE", "ISBLANK", "BLANK", "ABS", "INT", "NOT", "AND", "OR",
          "TRUE", "FALSE", "IN", "SELECTEDVALUE", "HASONEVALUE"}


def bare_aggregate(tokens: list) -> bool:
    """Whether a formula adds up rows by itself, with no measure and no CALCULATE around it. For each row of an iterator that is the
    same number, the one of the current filters."""
    i = 0
    while i + 1 < len(tokens):
        kind, value = tokens[i]
        call = value.upper() if kind == "func" and tokens[i + 1][0] == "lparen" else ""
        if call in _CALCULATES:
            i = (_call_args(tokens, i + 1)[0] or i) + 1
            continue
        if call in _AGGREGATES and not (call in ("MIN", "MAX") and len(_call_args(tokens, i + 1)[1]) > 1):
            return True
        i += 1
    return False


def exact_numbers(tokens: list, type_of) -> bool:
    """Whether a formula, with its measures written out, gives a whole number or a decimal that a database adds up exactly. A column without
    a known type counts as floating point: its sum may differ in the last digit, and a rank that ignores that digit is right for any whole
    number below a million million."""
    for i, (kind, value) in enumerate(tokens):
        if kind == "func" and tokens[i + 1:i + 2] == [("lparen", "(")] and value.upper() not in _EXACT or (kind, value) == ("op", "/") \
                or kind == "num" and not value.isdigit():
            return False
        if kind in ("qualified", "quoted_qualified"):
            declared = str(type_of(_table_ref(value), _column_ref(value)) or "").lower()
            if not declared.startswith(("int", "decimal", "string", "text", "date", "bool")):
                return False
    return True


def _rank_form(formula: str, measures: dict[str, str], table_of: dict[str, str],
               row_formulas: set[str], depth: int = 0,
               graph: list[dict] | None = None) -> dict | None:
    """`RANKX(ALL(T[c]) | ALLSELECTED(T[c]), expr[, value[, ASC | DESC[, SKIP | DENSE]]])`
    as {column, table, kind, expr, value, order, ties}, or None for any other formula.
    `ALL(T)` / `ALLSELECTED(T)` of a whole table ranks its rows, each by the column the
    relationships into it end on (`table_wide`: every filter and grouping on T is removed)."""
    try:
        toks = _strip_parens(tokenize(formula or ""))
    except CompileError:
        return None
    if len(toks) == 1 and toks[0][0] == "col" and depth < 8:
        key = _column_ref(toks[0][1]).lower()
        if key in measures and key not in row_formulas:
            return _rank_form(measures[key], measures, table_of, row_formulas, depth + 1,
                              graph)
        return None
    head, inner = _call_head(toks)
    if head != "RANKX":
        return None
    parts = _split_top(inner)
    if not 2 <= len(parts) <= 5:
        return None
    rh, rin = _call_head(parts[0])
    if rh not in ("ALL", "ALLSELECTED") or len(rin) != 1:
        return None
    tmap = {k.lower(): v for k, v in table_of.items()}
    table_wide = False
    if rin[0][0] in ("qualified", "quoted_qualified"):
        phys = tmap.get(str(_table_ref(rin[0][1]) or "").lower())
        column = _column_ref(rin[0][1])
    elif rin[0][0] in ("func", "str") and graph is not None:
        name = rin[0][1]
        if rin[0][0] == "str":
            if not name.startswith("'"):
                return None
            name = name[1:-1].replace("''", "'")
        phys = tmap.get(name.lower())
        ends = sorted({str(e.get("to_column")) for e in graph
                       if phys and _bare(e.get("to_table")) == _bare(phys)
                       and e.get("to_column") and e.get("is_active", True)})
        if len(ends) != 1:
            return None
        column, table_wide = ends[0], True
    else:
        return None
    if not phys:
        return None

    if bare_aggregate(parts[1]):
        return None

    def word(i: int, allowed: tuple[str, ...], default: str) -> str | None:
        if len(parts) <= i or not parts[i]:
            return default
        w = parts[i][0][1].upper().strip("'\"") if len(parts[i]) == 1 else ""
        if w in ("0", "FALSE"):
            w = allowed[0]
        elif w in ("1", "TRUE"):
            w = allowed[1]
        return w if w in allowed else None
    order = word(3, ("DESC", "ASC"), "DESC")
    ties = word(4, ("SKIP", "DENSE"), "SKIP")
    if order is None or ties is None:
        return None
    value = _text_of(parts[2]) if len(parts) > 2 and parts[2] else None
    return {"column": column, "table": phys, "kind": rh, "table_wide": table_wide,
            "expr": _text_of(parts[1]), "value": value, "order": order, "ties": ties}


def _window_form(formula: str, measures: dict[str, str], table_of: dict[str, str],
                 row_formulas: set[str], depth: int = 0) -> dict | None:
    """`CALCULATE(expr, OFFSET(n, rel, ORDERBY(...)))`, `INDEX(n, rel, ORDERBY(...))` or
    `WINDOW(from, ABS|REL, to, ABS|REL, rel, ORDERBY(...))`, rel ALL / ALLSELECTED of columns
    of one table: {fn, n | bounds, columns [(col, table)], kind, order [(col, dir)], expr}, or
    None for any other formula."""
    try:
        toks = _strip_parens(tokenize(formula or ""))
    except CompileError:
        return None
    if len(toks) == 1 and toks[0][0] == "col" and depth < 8:
        key = _column_ref(toks[0][1]).lower()
        if key in measures and key not in row_formulas:
            return _window_form(measures[key], measures, table_of, row_formulas, depth + 1)
        return None
    head, inner = _call_head(toks)
    if head != "CALCULATE":
        return None
    parts = _split_top(inner)
    if len(parts) != 2:
        return None
    fn, fin = _call_head(parts[1])
    if fn not in ("OFFSET", "INDEX", "WINDOW", "TOPN"):
        return None
    args = _split_top(fin)
    tmap = {k.lower(): v for k, v in table_of.items()}

    def number(t: list) -> int | None:
        txt = _text_of(t).replace(" ", "")
        return int(txt) if re.fullmatch(r"-?\d+", txt) else None
    out: dict = {"fn": fn, "expr": _text_of(parts[0])}
    if fn == "TOPN":
        # TOPN(n, ALL | ALLSELECTED(columns), order expression[, ASC | DESC]): the members
        # ranked by the expression (a blank as 0, ties kept), the first n.
        if len(args) not in (3, 4):
            return None
        n = number(args[0])
        rh, rin = _call_head(args[1])
        d = _text_of(args[3]).upper() if len(args) == 4 else "DESC"
        d = {"0": "DESC", "FALSE": "DESC", "1": "ASC", "TRUE": "ASC"}.get(d, d)
        if n is None or n < 1 or rh not in ("ALL", "ALLSELECTED") or d not in ("ASC", "DESC"):
            return None
        cols = []
        for p in _split_top(rin):
            if len(p) != 1 or p[0][0] not in ("qualified", "quoted_qualified"):
                return None
            phys = tmap.get(str(_table_ref(p[0][1]) or "").lower())
            if not phys:
                return None
            cols.append((_column_ref(p[0][1]), phys))
        if not cols or bare_aggregate(args[2]) or len({_bare(t) for _c, t in cols}) != 1 or not _additive(
                out["expr"], measures):
            return None
        out.update(n=n, columns=cols, kind=rh, by=_text_of(args[2]), direction=d,
                   order=[(c, "ASC") for c, _t in cols])
        return out
    if fn == "WINDOW":
        if len(args) < 6:
            return None
        a, at, b, bt = number(args[0]), _text_of(args[1]).upper(), number(args[2]), \
            _text_of(args[3]).upper()
        if a is None or b is None or at not in ("ABS", "REL") or bt not in ("ABS", "REL"):
            return None
        out["bounds"] = ((a, at), (b, bt))
        rest = args[4:]
    else:
        if len(args) < 3:
            return None
        n = number(args[0])
        if n is None or (fn == "INDEX" and n == 0):
            return None
        out["n"] = n
        rest = args[1:]
    rh, rin = _call_head(rest[0])
    if rh not in ("ALL", "ALLSELECTED"):
        return None
    cols = []
    for p in _split_top(rin):
        if len(p) != 1 or p[0][0] not in ("qualified", "quoted_qualified"):
            return None
        phys = tmap.get(str(_table_ref(p[0][1]) or "").lower())
        if not phys:
            return None
        cols.append((_column_ref(p[0][1]), phys))
    if not cols or len({_bare(t) for _c, t in cols}) != 1:
        return None
    oh, oin = _call_head(rest[1]) if len(rest) > 1 else (None, [])
    if oh != "ORDERBY":
        return None
    # The optional arguments after ORDERBY: how blanks sort (DEFAULT / KEEP: a blank is the
    # lowest; FIRST; LAST) and PARTITIONBY (the window moves inside each combination of
    # those columns). MATCHBY is not read.
    blanks, partition = "DEFAULT", []
    for extra in rest[2:]:
        eh, ein = _call_head(extra)
        if eh == "PARTITIONBY":
            for p in _split_top(ein):
                if len(p) != 1 or p[0][0] not in ("qualified", "quoted_qualified"):
                    return None
                c = _column_ref(p[0][1])
                if c.lower() not in {x.lower() for x, _t in cols}:
                    return None
                partition.append(c)
        elif len(extra) == 1 and extra[0][1].upper() in ("DEFAULT", "KEEP", "FIRST", "LAST"):
            blanks = extra[0][1].upper()
        elif extra:
            return None
    order, ob = [], _split_top(oin)
    i = 0
    while i < len(ob):
        p = ob[i]
        if len(p) != 1 or p[0][0] not in ("qualified", "quoted_qualified"):
            return None
        d = "ASC"
        if i + 1 < len(ob) and len(ob[i + 1]) == 1 and ob[i + 1][0][1].upper() in (
                "ASC", "DESC", "0", "1", "TRUE", "FALSE"):
            w = ob[i + 1][0][1].upper()
            d = "DESC" if w in ("DESC", "0", "FALSE") else "ASC"
            i += 1
        c = _column_ref(p[0][1])
        if c.lower() not in {x.lower() for x, _t in cols}:
            return None
        order.append((c, d))
        i += 1
    if {c.lower() for c, _d in order} | {c.lower() for c in partition} != {
            c.lower() for c, _t in cols} or {c.lower() for c, _d in order} & {
            c.lower() for c in partition}:
        return None
    if fn == "WINDOW" and not _additive(out["expr"], measures):
        return None
    out.update(columns=cols, kind=rh, order=order, partition=partition, blanks=blanks)
    return out


def _window_statement(unit: dict, m: dict, win: dict, rules, dialect: str, again,
                      measures: dict[str, str] | None = None, renames=None) -> Result:
    """OFFSET / INDEX / WINDOW over the members of the relation's columns (`_window_form`),
    the visual's other grouping columns kept: the expression for every member (a member with
    no rows is BLANK and keeps its place), ordered by ORDERBY, and the row's value read at the
    member OFFSET moves to, the INDEX-th member, or the sum over the WINDOW's members. The
    visual lists every member of its grouping columns whose value is not blank (the previous
    year's sales show on a year with none of its own)."""
    res = Result()
    op = rules.operator("null_safe_eq", dialect)
    row = rules.function("dax", win["fn"], dialect) or {}
    tmpl = (row.get("emit") or {}).get("window_template")
    if op is None or not tmpl:
        res.coverage = REFUSED
        res.reason = (f"{win['fn']} has no form for the {dialect} dialect (null-safe equality "
                      f"and the dax.{win['fn'].lower()} row's window)")
        return res
    emit = op.get("emit") or {}
    nse = (emit.get("dialect_templates") or {}).get(str(dialect).lower()) or emit["template"]
    groups = list(unit.get("group_by") or [])
    tables = list(unit.get("warehouse_tables") or [])
    gtabs = list(unit.get("group_by_tables") or [None] * len(groups))
    # The formula names the model's columns, the statement the warehouse's.
    source = {c.lower(): (renames or {}).get((_bare(t), c.lower()), c) for c, t in win["columns"]}
    win = {**win, "columns": [(source[c.lower()], t) for c, t in win["columns"]],
           "order": [(source.get(c.lower(), c), d) for c, d in win["order"]],
           "partition": [source.get(c.lower(), c) for c in win.get("partition") or []]}
    rel = {(c.lower(), _bare(t)) for c, t in win["columns"]}

    def in_rel(g: str, t: str | None) -> bool:
        return (str(g).lower(), _bare(t or tables[0])) in rel
    grouped_rel = {(str(g).lower(), _bare(t or tables[0])) for g, t in zip(groups, gtabs)
                   if in_rel(g, t)}
    # A row with no current member (a total, or a visual that does not group by the
    # relation): the union of the members each member's window reaches (seen live: the
    # previous year at the grand total is every year but the last).
    # The visual grouping by the PARTITIONBY columns only: each partition's row has no
    # current member either, the union is taken within the partition (seen live: a year's
    # row shows the months its months' previous months reach).
    part_set = {(c.lower(), _bare(t)) for c, t in win["columns"]
                if c.lower() in {p.lower() for p in win.get("partition") or []}}
    union = win["fn"] != "TOPN" and (not grouped_rel or (part_set and grouped_rel == part_set))
    if win["fn"] != "TOPN" and grouped_rel and grouped_rel != rel and not union:
        res.coverage = REFUSED
        res.reason = (f"measure {m['name']!r}: {win['fn']} moves along "
                      f"{[c for c, _t in win['columns']]}, of which the visual groups by only "
                      f"some")
        return res
    if union and win["fn"] == "OFFSET" and not _additive(win["expr"], measures or {}):
        res.coverage = REFUSED
        res.reason = (f"measure {m['name']!r}: OFFSET on a row with no current member is the "
                      f"union of the members it reaches, which a non-additive expression is "
                      f"not summed over")
        return res
    others = [(g, t) for g, t in zip(groups, gtabs) if not in_rel(g, t)]
    rel_cols = [c for c, _t in win["columns"]]
    rel_tab = win["columns"][0][1]

    def on_rel(f: dict) -> bool:
        return (str(f.get("column") or "").lower(), _bare(f.get("table") or tables[0])) in rel
    filters = list(unit.get("filters") or [])
    base_filters = [f for f in filters if not on_rel(f)] if win["kind"] == "ALL" else filters
    member_filters = [] if win["kind"] == "ALL" else filters
    plain = {k: v for k, v in unit.items() if k not in ("totals", "top_n", "sort")}
    if tables and _bare(rel_tab) not in {_bare(t) for t in tables}:
        plain["warehouse_tables"] = tables + [rel_tab]

    def stmt(gb, gt, formula, flt, shown, by: str | None = None) -> Result:
        ms = [{"name": "member value", "formula": formula, "formula_language": "dax"}]
        if by:
            ms.append({"name": "member order", "formula": by, "formula_language": "dax"})
        return again(dict(plain, group_by=gb, group_by_tables=gt, filters=flt, blank_rows=shown,
                          measures=ms))
    s_r = stmt(groups, gtabs, "BLANK ( )", filters, "shown")
    if not groups:
        # A card: one row, with no grouping column.
        s_r.sql = "SELECT 1 AS one"
    b_r = stmt([g for g, _t in others] + rel_cols, [t for _g, t in others] + [rel_tab] * len(
        rel_cols), win["expr"], base_filters, "hidden", win.get("by"))
    m_r = stmt(rel_cols, [rel_tab] * len(rel_cols), "BLANK ( )", member_filters, "shown")
    for what, r in (("the visual's rows", s_r), ("the members' values", b_r),
                    ("the members", m_r)):
        if not r.sql or r.coverage == REFUSED:
            res.coverage = REFUSED
            res.reason = (f"measure {m['name']!r}: {win['fn']} over {win['kind']}"
                          f"({', '.join(rel_cols)}): {what} do not compile ({r.reason})")
            return res
    s_names, _sv = _leaf_names(s_r, dict(plain, group_by=groups, measures=[]))
    b_names, b_vals = _leaf_names(b_r, dict(plain, group_by=[g for g, _t in others] + rel_cols,
                                            measures=[{"name": "member value"},
                                                      {"name": "member order"}]))
    m_names, _mv = _leaf_names(m_r, dict(plain, group_by=rel_cols, measures=[]))
    if not b_vals:
        res.coverage = REFUSED
        res.reason = f"measure {m['name']!r}: the members' values did not compile"
        return res
    n_o = len(others)
    o_names = [f"o{i}" for i in range(n_o)]
    # f: every (other grouping, member) pair, with the member's value.
    s_other = [s_names[i] for i, (g, t) in enumerate(zip(groups, gtabs)) if not in_rel(g, t)]
    frame_sel = [f"o.{s} AS {o}" for s, o in zip(s_other, o_names)]
    frame_sel += [f"mm.{n} AS r{i}" for i, n in enumerate(m_names)]
    frame_sel.append(f"b.{b_vals[0]} AS v")
    if win.get("by"):
        frame_sel.append(f"b.{b_vals[1]} AS ov" if len(b_vals) > 1 else "NULL AS ov")
    on_b = [nse.format(f"b.{b_names[i]}", f"o.{s_other[i]}") for i in range(n_o)]
    on_b += [nse.format(f"b.{b_names[n_o + i]}", f"mm.{n}") for i, n in enumerate(m_names)]
    o_part = (f"(\n    SELECT DISTINCT {', '.join('s0.' + x for x in s_other)}\n    FROM   (\n"
              + "\n".join("        " + ln for ln in s_r.sql.splitlines()) + "\n    ) s0\n  ) o"
              ) if n_o else "(SELECT 1 AS one) o"
    frame = ("SELECT " + ", ".join(frame_sel) + f"\n  FROM   {o_part}\n  CROSS JOIN (\n"
             + "\n".join("    " + ln for ln in m_r.sql.splitlines()) + "\n  ) mm"
             + "\n  LEFT JOIN (\n" + "\n".join("    " + ln for ln in b_r.sql.splitlines())
             + "\n  ) b\n    ON  " + "\n    AND ".join(on_b))
    pos = {c.lower(): i for i, c in enumerate(rel_cols)}
    blanks = win.get("blanks") or "DEFAULT"

    def nulls(d: str, reverse: bool = False) -> str:
        # DEFAULT: a blank sorts lowest; FIRST / LAST: at that end whatever the direction.
        if blanks == "FIRST":
            return "NULLS LAST" if reverse else "NULLS FIRST"
        if blanks == "LAST":
            return "NULLS FIRST" if reverse else "NULLS LAST"
        low_first = (d == "ASC") != reverse
        return "NULLS FIRST" if low_first else "NULLS LAST"
    order = ", ".join(_sort_term(f"f.r{pos[c.lower()]}", d, nulls(d).split()[1], dialect)
                      for c, d in win["order"])
    pcols = [f"f.o{i}" for i in range(n_o)] + [f"f.r{pos[c.lower()]}"
                                               for c in win.get("partition") or []]
    part = (f"PARTITION BY {', '.join(pcols)} " if pcols else "")
    if win["fn"] == "WINDOW":
        (a, at), (b, bt) = win["bounds"]

        def bound(k: int, kind: str, lo: bool) -> str:
            if kind == "REL":
                return ("CURRENT ROW" if k == 0 else f"{abs(k)} PRECEDING" if k < 0
                        else f"{k} FOLLOWING")
            if k == 1 and lo:
                return "UNBOUNDED PRECEDING"
            if k == -1 and not lo:
                return "UNBOUNDED FOLLOWING"
            raise CompileError(f"WINDOW from an absolute position {k} other than the first "
                               f"or the last")
        try:
            spec = (f"{part}ORDER BY {order} ROWS BETWEEN {bound(a, at, True)} AND "
                    f"{bound(b, bt, False)}")
        except CompileError as exc:
            res.coverage = REFUSED
            res.reason = f"measure {m['name']!r}: {exc}"
            return res
        n = ""
    else:
        n = str(abs(win["n"]))
        if win["fn"] == "INDEX" and win["n"] < 0:
            # The order reversed, a blank (the lowest) last where it was first.
            order = ", ".join(_sort_term(f"f.r{pos[c.lower()]}",
                                         "ASC" if d == "DESC" else "DESC",
                                         nulls(d, True).split()[1], dialect)
                              for c, d in win["order"])
        spec = (f"{part}ORDER BY {order}" + (" ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED "
                                            "FOLLOWING" if win["fn"] == "INDEX" else ""))
    if union:
        # Each member's position (`rn`) of `cnt`; the members some member's window reaches.
        if win["fn"] == "OFFSET":
            k = win["n"]
            cond = f"f.rn <= f.cnt - {-k}" if k < 0 else f"f.rn > {k}"
        elif win["fn"] == "INDEX":
            k = win["n"]
            cond = f"f.rn = {k}" if k > 0 else f"f.rn = f.cnt + 1 - {-k}"
        else:
            (a, at), (b, bt) = win["bounds"]
            lo = (f"{1 + a}" if at == "REL" else str(a) if a > 0 else f"f.cnt + 1 - {-a}")
            hi = (f"f.cnt + {b}" if bt == "REL" else str(b) if b > 0 else f"f.cnt + 1 - {-b}")
            cond = f"f.rn >= {lo} AND f.rn <= {hi}"
        agg = "MAX" if win["fn"] == "INDEX" else "SUM"
        ordered = order.replace("f.r", "f0.r")
        p0 = part.replace("f.o", "f0.o").replace("f.r", "f0.r")
        frame = (f"SELECT f0.*, ROW_NUMBER() OVER ({p0}ORDER BY "
                 f"{ordered}) AS rn,\n         COUNT(*) OVER ({p0.strip()}) AS cnt"
                 f"\n  FROM   (\n  {frame}\n  ) f0")
        w = f"{agg}(CASE WHEN {cond} THEN f.v END)"
        spec = n = ""
    if win["fn"] == "TOPN":
        n = str(win["n"])
        spec = part.strip()
        rank_over = f"{part}ORDER BY COALESCE(f0.ov, 0) {win['direction']}"
    key = ("lag" if win.get("n", 0) < 0 else "lead") if win["fn"] == "OFFSET" else "value"
    if not union:
        w = (tmpl.get(key) if isinstance(tmpl, dict) else tmpl).replace("{0}", "f.v").replace(
            "{n}", n).replace("{over}", spec).replace("{rank}", "f.rk")
    if win["fn"] == "TOPN":
        rk = (tmpl.get("rank") or "").replace("{over}", rank_over.replace("f.o", "f0.o"))
        frame = (f"SELECT f0.*, {rk} AS rk\n  FROM   (\n  {frame}\n  ) f0")
    sel = [f"s.{x} AS {x}" for x in s_names] + [f"x.w AS {_measure_alias(m['name'])}"]
    s_grouped = {str(g).lower() for g, t in zip(groups, gtabs) if in_rel(g, t)}
    rcols = ([f"f.r{i}" for i, c in enumerate(rel_cols) if c.lower() in s_grouped] if union
             else [f"f.r{i}" for i in range(len(rel_cols))]
             if win["fn"] != "TOPN" else
             [f"f.r{i}" for i, c in enumerate(rel_cols) if c.lower() in {
                 str(g).lower() for g, t in zip(groups, gtabs) if in_rel(g, t)}])
    s_rel_by_col = {str(g).lower(): s_names[i] for i, (g, t) in enumerate(zip(groups, gtabs))
                    if in_rel(g, t)}
    on_x = [nse.format(f"x.{o}", f"s.{s}") for o, s in zip(o_names, s_other)]
    on_x += [nse.format(f"x.r{i}", f"s.{s_rel_by_col[c.lower()]}") for i, c in
             enumerate(rel_cols) if c.lower() in s_rel_by_col]
    sql = ("SELECT " + ",\n       ".join(sel) + "\nFROM   (\n"
           + "\n".join("    " + ln for ln in s_r.sql.splitlines()) + "\n) s"
           + f"\nLEFT JOIN (\n  SELECT {'' if union else 'DISTINCT '}{', '.join(['f.' + o for o in o_names] + rcols + ['1 AS one'])},"
           + f"\n         {w} AS w\n  FROM   (\n  {frame}\n  ) f"
           + (f"\n  GROUP BY {', '.join(['f.' + o for o in o_names] + rcols)}"
              if union and (o_names or rcols) else "")
           + "\n) x\n  ON  " + ("\n  AND ".join(on_x) if on_x else "1 = 1"))
    if unit.get("blank_rows") != "shown":
        sql += "\nWHERE  x.w IS NOT NULL"
    res.sql = sql
    res.rules_used = list(dict.fromkeys(s_r.rules_used + b_r.rules_used + m_r.rules_used
                                        + [f"engine.dax_{win['fn'].lower()}"]))
    partial = any(r.coverage == PARTIAL for r in (s_r, b_r, m_r))
    res.coverage = PARTIAL if partial else TRANSLATED
    res.reason = b_r.reason if partial else ""
    res.gotchas.append(
        f"{m['name']}: {win['fn']} over {win['kind']}({', '.join(rel_cols)}) ordered by "
        f"{', '.join(c + ' ' + d for c, d in win['order'])}: every member keeps its place, a "
        f"member with no rows too")
    return res


def _rank_statement(unit: dict, m: dict, rank: dict, rules, dialect: str, again, renames, exact: bool = False) -> Result:
    """RANKX over the members of a column (`_rank_form`), seen live: the row's value is
    compared with the expression evaluated for every member of ALL(column) (ignoring the
    visual's filters on it) or ALLSELECTED(column) (under them), the visual's other grouping
    columns kept; a BLANK compares as 0; SKIP gives 1 + the members that beat it, DENSE 1 + the
    distinct values that do. RANKX is never blank, so the visual lists every member of its
    grouping columns (`blank_rows: shown`)."""
    res = Result()
    op = rules.operator("null_safe_eq", dialect)
    if op is None:
        res.coverage = REFUSED
        res.reason = (f"RANKX joins the members to their values, NULL matching NULL, which "
                      f"has no form for the {dialect} dialect")
        return res
    emit = op.get("emit") or {}
    nse = (emit.get("dialect_templates") or {}).get(str(dialect).lower()) or emit["template"]
    groups = list(unit.get("group_by") or [])
    tables = list(unit.get("warehouse_tables") or [])
    gtabs = list(unit.get("group_by_tables") or [None] * len(groups))
    col, phys = rank["column"], rank["table"]

    wide = bool(rank.get("table_wide"))
    if not wide:
        col = (renames or {}).get((_bare(phys), col.lower()), col)

    def is_c(g: str, t: str | None) -> bool:
        # ALL(T) of a whole table: every column of T is ranked over, none kept.
        return ((wide or str(g).lower() == str(col).lower())
                and _bare(t or tables[0]) == _bare(phys))

    def on_c(f: dict) -> bool:
        return ((wide or str(f.get("column") or "").lower() == str(col).lower())
                and _bare(f.get("table") or tables[0]) == _bare(phys))
    others = [(g, t) for g, t in zip(groups, gtabs) if not is_c(g, t)]
    filters = list(unit.get("filters") or [])
    base_filters = [f for f in filters if not on_c(f)] if rank["kind"] == "ALL" else filters
    member_filters = [] if rank["kind"] == "ALL" else filters
    plain = {k: v for k, v in unit.items() if k not in ("totals", "top_n", "sort")}
    if tables and _bare(phys) not in {_bare(t) for t in tables}:
        plain["warehouse_tables"] = tables + [phys]

    def stmt(gb: list, gt: list, formula: str, flt: list, shown: str) -> Result:
        return again(dict(plain, group_by=gb, group_by_tables=gt, filters=flt,
                          blank_rows=shown, measures=[{"name": "rank value", "formula": formula,
                                                       "formula_language": "dax"}]))
    s_r = stmt(groups, gtabs, rank["value"] or rank["expr"], filters, "shown" if groups
               else "hidden")
    b_r = stmt([g for g, _t in others] + [col], [t for _g, t in others] + [phys], rank["expr"],
               base_filters, "hidden")
    m_r = stmt([col], [phys], "BLANK ( )", member_filters, "shown")
    for what, r in (("the row's value", s_r), ("the members' values", b_r),
                    ("the members", m_r)):
        if not r.sql or r.coverage == REFUSED:
            res.coverage = REFUSED
            res.reason = (f"measure {m['name']!r} ranks over {rank['kind']}({col}): "
                          f"{what} do not compile ({r.reason})")
            res.untranslatable = list(r.untranslatable)
            return res
    s_names, s_vals = _leaf_names(s_r, dict(plain, group_by=groups,
                                            measures=[{"name": "rank value"}]))
    b_names, b_vals = _leaf_names(b_r, dict(plain, group_by=[g for g, _t in others] + [col],
                                            measures=[{"name": "rank value"}]))
    m_names, _m = _leaf_names(m_r, dict(plain, group_by=[col], measures=[]))
    if not s_vals or not b_vals:
        res.coverage = REFUSED
        res.reason = f"measure {m['name']!r}: the ranked values did not compile"
        return res
    sv, bv = f"COALESCE(s.{s_vals[0]}, 0)", f"COALESCE(b.{b_vals[0]}, 0)"
    shown = [i for i, (g, t) in enumerate(zip(groups, gtabs)) if is_c(g, t)]
    beats = comes_before(bv, sv, rank["order"], exact)
    if rank["ties"] == "DENSE":
        count = f"COUNT(DISTINCT CASE WHEN {beats} THEN {bv} END)"
    else:
        count = f"COUNT(CASE WHEN {beats} THEN 1 END)"
    # The row's other grouping columns, by name in each statement.
    s_other = [s_names[i] for i, (g, t) in enumerate(zip(groups, gtabs)) if not is_c(g, t)]
    on, on_window = ([*(nse.format(f"b.{b_names[i]}", f"{row}.{s_other[i]}") for i in range(len(others))), nse.format(f"b.{b_names[-1]}", f"mm.{m_names[0]}")] for row in "so")

    def block(sql: str) -> str:
        return "\n".join("    " + ln for ln in sql.splitlines())
    keys = [f"s.{n}" for n in s_names]
    sel = [f"{k} AS {n}" for k, n in zip(keys, s_names)]
    members = (f"(\n    SELECT DISTINCT mm0.{m_names[0]}\n    FROM   (\n" + "\n".join("    " + ln for ln in block(m_r.sql).splitlines())
               + "\n    ) mm0\n) mm")
    if len(shown) == 1 and not wide and not rank["value"]:
        # The row's member is one of those it is ranked among, so its value is already there: one window over them.
        over = f"ORDER BY {bv} {rank['order']}"
        if s_other:
            over = f"PARTITION BY {', '.join('o.' + n for n in s_other)} {over}"
        rows = ("SELECT " + ", ".join([*(f"o.{n}" for n in s_other), f"mm.{m_names[0]} AS ranked_member",
                                       f"{'DENSE_RANK' if rank['ties'] == 'DENSE' else 'RANK'}() OVER ({over}) AS place"])
                + "\nFROM   " + (f"(\n    SELECT DISTINCT {', '.join('s0.' + n for n in s_other)}\n    FROM   (\n{block(block(s_r.sql))}\n    ) s0\n) o\nCROSS JOIN "
                                if s_other else "") + members
                + f"\nLEFT JOIN (\n{block(b_r.sql)}\n) b\n  ON  " + "\n  AND ".join(on_window))
        sel.append(f"r.place AS {_measure_alias(m['name'])}")
        sql = ("SELECT " + ",\n       ".join(sel) + f"\nFROM   (\n{block(s_r.sql)}\n) s\nLEFT JOIN (\n{block(rows)}\n) r\n  ON  "
               + "\n  AND ".join([*(nse.format(f"r.{n}", f"s.{n}") for n in s_other), nse.format("r.ranked_member", f"s.{s_names[shown[0]]}")]))
    else:
        sel.append(f"1 + {count} AS {_measure_alias(m['name'])}")
        sql = ("SELECT " + ",\n       ".join(sel) + f"\nFROM   (\n{block(s_r.sql)}\n) s\nCROSS JOIN {members}"
               + f"\nLEFT JOIN (\n{block(b_r.sql)}\n) b\n  ON  " + "\n  AND ".join(on)
               + "\nGROUP BY " + ", ".join(keys + [f"s.{s_vals[0]}"]))
    res.sql = sql
    res.rules_used = list(dict.fromkeys(s_r.rules_used + b_r.rules_used + m_r.rules_used
                                        + ["engine.dax_rankx"]))
    res.untranslatable = s_r.untranslatable + b_r.untranslatable
    partial = any(r.coverage == PARTIAL for r in (s_r, b_r, m_r))
    res.coverage = PARTIAL if partial else TRANSLATED
    res.reason = "; ".join(r.reason for r in (s_r, b_r) if r.reason) if partial else ""
    res.gotchas.append(
        f"{m['name']}: RANKX over {rank['kind']}({col}) {rank['order']} {rank['ties']}: "
        f"1 + the members of {col} whose value beats the row's (a blank is 0); RANKX is never "
        f"blank, so every member of the visual's grouping columns is a row")
    return res


# At the end because these modules and this one call each other, and a name is looked up only when a function runs.
from .parser import (  # noqa: E402
    _column_ref,
    _table_ref,
    tokenize,
)
from .expressions import (  # noqa: E402
    _call_args,
    _call_head,
    _split_top,
)
from .statements import (  # noqa: E402
    _additive,
    _leaf_names,
    _measure_alias,
    _strip_parens,
    _text_of,
)
from .joins import (  # noqa: E402
    _bare,
    _sort_term,
)
