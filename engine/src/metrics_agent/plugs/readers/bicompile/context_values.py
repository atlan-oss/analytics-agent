# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Atlan Pte. Ltd.
"""Scalar lookups and ordered aggregates over a DAX filter context."""

import re

from metrics_agent.plugs.readers.numeric_sql import quotient

from .common import CompileError
from .expressions import _call_head, _split_top
from .windows import bare_aggregate


def require(condition, why):
    if not condition:
        raise CompileError(why)


def blank_as_lowest(direction, dialect):
    """The order in which a blank comes below every value, as SQL Server sorts it by itself."""
    return direction if dialect == "tsql" else direction + (" NULLS FIRST" if direction == "ASC" else " NULLS LAST")


def direction(args, at, default):
    """ASC or DESC, as the argument at this place says it. One that nothing here can read is refused, never taken for one left out."""
    if at >= len(args) or not args[at]:
        return default
    said = "".join(v for _, v in args[at]).upper().removesuffix("()")
    require(said in ("0", "FALSE", "DESC", "1", "TRUE", "ASC"), "The formula works out by itself whether it sorts up or down.")
    return "ASC" if said in ("1", "TRUE", "ASC") else "DESC"


def percentile(parser, name, args):
    if name == "MEDIANX":
        require(len(args) == 2, name)
        fraction = "0.5"
    else:
        require(len(args) == 3 and len(args[2]) == 1 and args[2][0][0] == "num", name)
        fraction = args[2][0][1]
        require(re.fullmatch(r"(?:0|1)(?:\.\d{1,15})?", fraction) and float(fraction) <= 1,
                f"{name} requires a constant percentile between zero and one")
    exclusive = name.endswith(".EXC")
    require(not exclusive or 0 < float(fraction) < 1 and parser.dialect == "duckdb",
            "Exclusive percentile requires an in-range rank")
    rows = parser.table_rows(args[0])
    value, kind = parser.row_scalar(rows, args[1])
    require(kind == "num", f"{name} requires a numeric expression")
    keys = ", ".join(parser.frame.keys)
    members = parser.plan.relation(f"SELECT {keys}, {value} AS x, {rows.weight or '1'} AS weight FROM {rows.frame.relation}")
    buckets = parser.plan.relation(f"SELECT {keys}, x, SUM(weight) AS w FROM {members} GROUP BY {keys}, x")
    over = f"PARTITION BY {keys}"
    rank = f"{fraction} * (n + 1)" if exclusive else f"1 + {fraction} * (n - 1)"
    ordered = parser.plan.relation(f"SELECT b.*, SUM(w) OVER ({over}) AS n, SUM(w) OVER ({over} "
                                 f"ORDER BY COALESCE(x, 0), CASE WHEN x IS NULL THEN 0 ELSE 1 END ROWS UNBOUNDED PRECEDING) AS last_pos FROM {buckets} b")
    ranked = parser.plan.relation(f"SELECT b.*, {rank} AS pos FROM {ordered} b")
    binds = [(k, k) for k in parser.frame.keys]
    def bound(fn):
        at = f"{fn}(pos)"
        return parser.plan.collect(parser.frame, ranked, binds,
                                 f"MAX(CASE WHEN {at} > last_pos - w AND {at} <= last_pos THEN x END)")
    lo, hi = bound("FLOOR"), bound("CEILING" if parser.dialect == "tsql" else "CEIL")
    pos = parser.plan.collect(parser.frame, ranked, binds, "MIN(pos)")
    outside = ""
    if exclusive:
        n = parser.plan.collect(parser.frame, ranked, binds, "MAX(n)")
        outside = f"WHEN {pos} < 1 OR {pos} > {n} THEN ERROR('percentile rank outside population') "
    return parser.typed(f"CASE {outside}WHEN {pos} = FLOOR({pos}) THEN {lo} WHEN {lo} IS NULL AND {hi} IS NULL THEN NULL ELSE COALESCE({lo}, 0) + "
                      f"({pos} - FLOOR({pos})) * (COALESCE({hi}, 0) - COALESCE({lo}, 0)) END", "num")


def lookup_value(parser, args):
    require(len(args) >= 3, "LOOKUPVALUE")
    plan = parser.plan
    result = plan.key(args[0])
    kind = plan.kind(result)
    require(kind != "bool", "LOOKUPVALUE of a boolean")
    pairs = list(zip(args[1::2], args[2::2]))
    cols = [plan.key(col) for col, _ in pairs]
    unique = any({y for _, y in pairs} <= set(cols) for _, one, pairs, _ in plan.edges if one == result[0])
    require(unique or len(args) % 2 == 0, "LOOKUPVALUE needs a unique key or an alternate")
    require(all(c[0] == result[0] for c in cols), "LOOKUPVALUE search across tables")
    binds, fields = [], []
    for col, arg in zip(cols, args[2::2]):
        p = parser.sub()
        search = p.read(arg)
        require(search == "NULL" or p._blank_kind(search) == plan.kind(col), "LOOKUPVALUE search type")
        label = plan.name("search", plan.kind(col))
        fields.append(f"{plan.normalized(col, search)} AS {label}")
        binds.append((plan.normalized(col, plan.value(col, "t")), label))
    alt = "NULL"
    if len(args) % 2 == 0:
        p = parser.sub()
        alt = p.read(args[-1])
        require(alt == "NULL" or p._blank_kind(alt) == kind, "LOOKUPVALUE alternate type")
    plan.flush(parser.frame)
    parser.frame.relation = plan.relation(f"SELECT f.*, {', '.join(fields)} FROM {parser.frame.relation} f")
    source = f"{plan.source(result[0])} t"
    raw = plan.value(result, "t")
    value = plan.collect(parser.frame, source, binds, f"MIN({raw})")
    if unique and alt == "NULL":
        return parser.typed(value, kind)
    count = plan.collect(parser.frame, source, binds, f"COUNT(DISTINCT {plan.normalized(result, raw)})"
                         + f" + CASE WHEN COUNT(*) > COUNT({raw}) THEN 1 ELSE 0 END")
    return parser.typed(f"CASE WHEN {count} = 1 THEN {value} ELSE {alt} END", kind)


def rank_window(parser, args, order, ties):
    """RANKX for a row of the visual that is itself one of the members it is ranked among: one window over the members' values, so that
    none is worked out twice and compared with itself. None for any other rank."""
    plan, (head, inner) = parser.plan, _call_head(args[0])
    cols = _split_top(inner) if head in ("ALL", "ALLSELECTED") else []
    if (parser.rows or len(args) > 2 and args[2] or bare_aggregate(args[1]) or not cols or any(len(c) != 1 or "qualified" not in c[0][0] for c in cols)
            or any(k == "func" and v.lower() in parser.variables for k, v in args[1])):
        return None
    cols = [plan.key(c) for c in cols]
    shown = {f.column: f.sql for f in parser.filters if f.origin == "group"}
    if not set(cols) <= shown.keys() or any(f.origin == "rows" or f.column in cols and f.origin in ("row", "predicate") for f in parser.filters):
        return None
    gone = {plan.labels[c] for c in cols}
    keys = [k for k in parser.frame.keys if k not in gone]
    filters = [f for f in parser.filters if not (f.origin == "group" and f.column in cols)]
    plan.flush(parser.frame)
    around = dict.fromkeys([*keys, *(f.sql for f in filters if f.origin == "group")])
    rest = plan.relation(f"SELECT DISTINCT {', '.join(around)} FROM {parser.frame.relation}")
    inside = parser.sub(frame=type(parser.frame)(rest, tuple(keys)), filters=filters)
    rows = inside.table_rows(args[0])
    by_zero = []
    value, kind = inside.row_scalar(rows, args[1], by_zero)
    require(kind == "num" and not rows.weight, "RANKX needs a numeric expression")
    parser.rows_divide_by_zero(by_zero, rows.frame.relation, [(k, k) for k in keys])
    place = f"{'DENSE_RANK' if ties == 'DENSE' else 'RANK'}() OVER (PARTITION BY {', '.join(keys)} ORDER BY COALESCE({value}, 0) {order}) AS place"
    members = [f"{plan.normalized(c, rows.columns[c])} AS member{i}" for i, c in enumerate(cols)]
    ranked = plan.relation(f"SELECT {', '.join([*keys, *members, place])} FROM {rows.frame.relation}")
    return parser.typed(plan.collect(parser.frame, ranked, [*((k, k) for k in keys), *((f"member{i}", shown[c]) for i, c in enumerate(cols))], "MIN(place)"), "num")


def top_rows(parser, rows, args):
    require(len(args) >= 3 and len(args[0]) == 1 and args[0][0][0] == "num" and args[0][0][1].isdigit(),
            "TOPN needs a constant count")
    plan = parser.plan
    order, fields, scores = [], [], []
    for j in range(2, len(args), 2):
        value, kind = parser.row_scalar(rows, args[j])
        order_of = direction(args, j+1, "DESC")
        term = parser._text_key(value) if kind == "str" else value
        if rows.weight:
            label = plan.name("s", kind)
            scores.append(label)
            fields.append(f"{term} AS {label}")
            term = label
        order.append(term + " " + blank_as_lowest(order_of, plan.dialect))
    keys = ", ".join(parser.frame.keys)
    over = f"PARTITION BY {keys} ORDER BY {', '.join(order)}"
    limit = int(args[0][0][1])
    pos = plan.name("pos")
    if rows.weight:
        # Count every copy ahead of the tie, keeping the whole tie at the cutoff.
        scored = plan.relation(f"SELECT r.*, {', '.join(fields)} FROM {rows.frame.relation} r")
        group = ", ".join([*parser.frame.keys, *scores])
        buckets = plan.relation(f"SELECT {group}, SUM({rows.weight}) AS w FROM {scored} GROUP BY {group}")
        ranked = plan.relation(f"SELECT b.*, SUM(w) OVER ({over} ROWS UNBOUNDED PRECEDING) - w AS {pos} FROM {buckets} b")
        on = plan.frame_match("l", "r", (*parser.frame.keys, *scores))
        rel = plan.relation(f"SELECT l.* FROM {scored} l JOIN {ranked} r ON {on} WHERE r.{pos} < {limit}")
    else:
        ranked = plan.relation(f"SELECT r.*, RANK() OVER ({over}) AS {pos} FROM {rows.frame.relation} r")
        rel = plan.relation(f"SELECT * FROM {ranked} WHERE {pos} <= {limit}")
    rows.frame.relation = rel
    return rows


SCALAR_VALUES = {"TIME", "TRIM", "SUBSTITUTE", "FLOOR", "CEILING", "MOD", "INT", "HOUR", "MINUTE", "SECOND",
                 "LEN", "UPPER", "LOWER", "LEFT", "RIGHT", "MID"}


def scalar_value(parser, up, args, end):
    if up == "TIME":
        require(len(args) == 3 and all(len(a) == 1 and a[0][0] == "num" and a[0][1].isdigit()
                                        and int(a[0][1]) <= 32767 for a in args), "TIME requires integer constants")
        hour, minute, second = [int(a[0][1]) for a in args]
        minute, second = divmod(hour * 3600 + minute * 60 + second, 60)
        hour, minute = divmod(minute, 60)
        parser.i = end + 1
        at = f"'1899-12-30 {hour % 24:02}:{minute:02}:{second:02}'"
        if parser.dialect in ("tsql", "sqlite"):
            return parser.typed(f"CAST({at} AS DATETIME2)" if parser.dialect == "tsql" else f"DATETIME({at})", "date")
        dtype = "DATETIME" if parser.dialect == "bigquery" else "TIMESTAMP"
        return parser.typed(f"{dtype} {at}", "date")
    if up in ("TRIM", "SUBSTITUTE"):
        values, _ = parser._args()
        require(values and all(parser._blank_kind(v) == "str" for v in values), f"{up} requires text")
        if up == "SUBSTITUTE":
            require(len(values) == 3 and args[1][0][0] == "str" and values[1] != "''",
                    "SUBSTITUTE needs a nonempty search string and replaces every occurrence")
            require(parser.dialect != "tsql", "SUBSTITUTE minds capital letters, and SQL Server's REPLACE usually doesn't.")
            return parser.typed(f"REPLACE({', '.join(values)})", "str")
        require(len(values) == 1 and parser.dialect in ("duckdb","postgres","snowflake","bigquery","databricks"), up)
        flags = ", 'g'" if parser.dialect in ("duckdb", "postgres") else ""
        trim = f"TRIM(BOTH ' ' FROM {values[0]})" if parser.dialect == "databricks" else f"TRIM({values[0]}, ' ')"
        return parser.typed(f"REGEXP_REPLACE({trim}, ' +', ' '{flags})", "str")
    if up in ("FLOOR", "CEILING"):
        values, _ = parser._args()
        require(len(values) == 2 and re.fullmatch(r"\d+(?:\.\d+)?", values[0])
                and re.fullmatch(r"[1-9]\d*", values[1]), f"{up} requires a nonnegative number and positive whole significance")
        a, b = values
        return parser.typed(f"({up}({quotient(a, b, parser.dialect, scaled=True)}) * {b})", "num")
    if up in ("MOD", "INT", "HOUR", "MINUTE", "SECOND", "LEN", "UPPER", "LOWER", "LEFT", "RIGHT", "MID"):
        values, _ = parser._args()
        require(values, up)
        a = values[0]
        if up == "INT":
            require(len(values) == 1, up)
            val = f"CASE WHEN {a} THEN 1 WHEN NOT ({a}) THEN 0 END" if parser._blank_kind(a) == "bool" else f"FLOOR({a})"
            return parser.typed(val, "num")
        if up == "MOD":
            require(len(values) == 2 and re.fullmatch(r"[1-9]\d*(?:\.\d+)?", values[1]), "MOD needs a positive constant divisor")
            b = values[1]
            ratio = quotient(f"({a})", f"({b})", parser.dialect, scaled=True)
            return parser.typed(f"(({a}) - ({b}) * FLOOR({ratio}))", "num")
        if up in ("HOUR", "MINUTE", "SECOND"):
            require(len(values) == 1 and parser._blank_kind(a) == "date", up)
            part = (f"DATEPART({up}, {a})" if parser.dialect == "tsql" else
                    f"CAST(STRFTIME('%{up[0]}', {a}) AS INTEGER)" if parser.dialect == "sqlite" else f"FLOOR(EXTRACT({up} FROM {a}))")
            return parser.typed(part, "num")
        require(parser._blank_kind(a) == "str", f"{up} needs text")
        if up in ("LEN", "UPPER", "LOWER"):
            require(len(values) == 1, up)
            if up == "LEN" and parser.dialect == "tsql":
                return parser.typed(f"(LEN({a} + '.') - 1)", "num")      # LEN leaves out the spaces at the end
            return parser.typed(f"{'LENGTH' if up == 'LEN' else up}({a})", "num" if up == "LEN" else "str")
        if up != "MID" and len(values) == 1:
            values.append("1")
        require(len(values) == (3 if up == "MID" else 2) and all(v.isdigit() for v in values[1:]),
                f"{up} needs constant character positions")
        if parser.dialect == "sqlite" and up != "MID":
            values = [a, "1" if up == "LEFT" else f"-{values[1]}", values[1]]
            up = "MID"
        name = ("SUBSTRING" if parser.dialect in ("tsql", "redshift") else "SUBSTR") if up == "MID" else up
        return parser.typed(f"{name}({', '.join(values)})", "str")
