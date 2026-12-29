# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Atlan Pte. Ltd.
"""Identify visuals that need DAX filter and row context."""
from .common import CompileError
from .expressions import _call_args, _call_head, _split_top
from .joins import _bare, _card_ends, _expanded_tokens
from .parser import _column_ref, _table_ref, tokenize
from .statements import _tables_read


_DATE_TABLES = {"DATESBETWEEN", "DATESINPERIOD", "FIRSTDATE", "LASTDATE", "DATESMTD", "DATESQTD", "DATESYTD",
                "PREVIOUSMONTH", "PREVIOUSQUARTER", "PREVIOUSYEAR", "SAMEPERIODLASTYEAR", "DATEADD", "PARALLELPERIOD"}


def dax_unit(unit):
    measures = unit.get("measures") or []
    visual = ((unit.get("bi_context") or {}).get("widget") or {}).get("visual_type")
    return (not unit.get("max_values_grouped") and not unit.get("visual_matrix") and visual not in ("pivotTable", "matrix") and bool(measures)
            and all(m.get("formula_language") == "dax" and m.get("formula") for m in measures))


def disconnected_reads(unit, model):
    filters = unit.get("disconnected_filters") or []
    if not filters:
        return set()
    tables = model["table_of"]
    reads = set().union(*(_tables_read(m["formula"], model["measures"], tables) for m in unit["measures"]))
    return {f["table"] for f in filters if f.get("table") and
            _bare(tables.get(f["table"].lower(), f["table"])) in reads}


def needs_filter_context(unit, model):
    tables = model["table_of"]
    def physical(name):
        return tables.get(str(name).lower(), name)

    external = {(physical(f.get("table")), str(f.get("column")).lower())
                for f in unit.get("filters") or [] if f.get("stage") == "dimension"}
    groups = {(physical(t), c.lower()) for t, c in zip(unit.get("group_by_tables") or [], unit.get("group_by") or [])}
    one = {e[end] for e in model["graph"] for end, card in zip(("from_table", "to_table"), _card_ends(e.get("cardinality")))
           if card == "one"}

    def columns(tokens):
        for kind, value in tokens:
            if kind in ("qualified", "quoted_qualified"):
                table, name = physical(_table_ref(value)), _column_ref(value).lower()
                yield table, model["renames"].get((_bare(table), name), name).lower()

    def projects_selection(col):
        return col in external and any(t == col[0] and c != col[1] for t, c in external | groups)

    def inspect(tokens, parents=(), direct=False):
        i = 0
        while i + 1 < len(tokens):
            kind, name = tokens[i]
            if kind != "func" or tokens[i+1][0] != "lparen":
                i += 1
                continue
            end, args = _call_args(tokens, i+1)
            if end is None:
                return False
            call = name.upper()
            head = _call_head(args[0])[0] if args else None
            if call in ("RANKX", "SUMX", "AVERAGEX", "MINX", "MAXX", "COUNTX", "ADDCOLUMNS"):
                if head in ("ALL", "VALUES", "DISTINCT", "ALLSELECTED") and any(
                        projects_selection(c) for c in columns(args[0])):
                    return True
                if head == "DISTINCT" and any(t in one for t, _ in columns(args[0])):
                    return True
            if call == "COUNTROWS" and head == "FILTER":
                _, inner = _call_head(args[0])
                parts = _split_top(inner)
                if parts and _call_head(parts[0])[0] in ("VALUES", "DISTINCT"):
                    return True
            if call == "COUNTROWS" and head == "TOPN":
                return True
            if call == "COUNTROWS" and head == "VALUES":
                inner = _call_head(args[0])[1]
                if len(inner) == 1 and inner[0][0] in ("qualified", "quoted_qualified"):
                    if physical(_table_ref(inner[0][1])) in one:
                        return True
            if call == "IF" and args and any(k == "func" and v.upper() == "CALCULATE" for k, v in args[0]):
                if any(k == "op" and v in ("<", ">", "<=", ">=", "=", "<>") for k, v in args[0]):
                    return True
            if call == "CALCULATE" and args:
                changes = [_call_head(arg)[0] for arg in args[1:]]
                if (len(args[0]) == 1 and args[0][0][0] == "func"
                        and set(changes) & {"USERELATIONSHIP", "CROSSFILTER"}):
                    return True
                if direct and set(changes) - {"ALLSELECTED"} and any(p in ("SUMX", "MAXX", "MINX", "AVERAGEX") for p in parents):
                    return True
                if "FILTER" in changes and (len(changes) > 1 or any(p.endswith("X") for p in parents)):
                    return True
                if head == "CALCULATE" and set(changes) & _DATE_TABLES:
                    return True
                for arg in args[1:]:
                    for t, c in columns(arg):
                        if _call_head(arg)[0] == "ALLSELECTED" and (t, c) not in groups:
                            continue
                        if (t, c) in groups and any(u != t for u, _ in external) or projects_selection((t, c)):
                            return True
            if direct and call in ("COUNTROWS", "COUNT", "DISTINCTCOUNT", "SUM", "MIN", "MAX", "AVERAGE"):
                if parents and parents[-1] in ("SUMX", "MAXX", "MINX", "AVERAGEX") and (
                        call not in ("MIN", "MAX") or len(args) == 1):
                    return True
            if direct and call in ("SUMX", "MAXX", "MINX", "AVERAGEX") and any(p in ("MAXX", "MINX", "AVERAGEX", "SUMX") for p in parents):
                return True
            if any(inspect(arg, (*parents, call), direct) for arg in args):
                return True
            i = end + 1
        return False

    for m in unit["measures"]:
        tokens = _expanded_tokens(m["formula"], model["measures"])
        words = {v.upper() for k, v in tokens if k == "func"}
        if "VAR" in words and words.intersection(("USERELATIONSHIP", "CROSSFILTER")):
            return True
        try:
            original = tokenize(m["formula"])
        except CompileError:
            continue
        if inspect(tokens) or inspect(original, direct=True):
            return True
        reads = _tables_read(m["formula"], model["measures"], tables, rows_only=True)
        if len({t for t, _ in groups}) > 1 or any(
                _bare(t) in reads and any(u and u != t for u, _ in external) for t, _ in groups if t):
            for i, (kind, value) in enumerate(tokens[:-1]):
                if kind == "func" and value.upper() == "IF" and tokens[i+1][0] == "lparen":
                    _, args = _call_args(tokens, i+1)
                    if any(len(arg) == 1 and arg[0][0] in ("num", "str") for arg in args[1:]):
                        return True
            if any(k == "func" and v.upper() in ("RANKX", "COALESCE", "ALLSELECTED", "REMOVEFILTERS", "ALL") or
                   (k, v) == ("op", "+") and tokens[i+1:i+2] == [("num", "0")]
                   for i, (k, v) in enumerate(tokens)):
                return True
    return False
