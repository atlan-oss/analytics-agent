# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Atlan Pte. Ltd.
"""Identify visuals that need DAX filter and row context."""
import re

from .common import CompileError
from .expressions import _call_args, _call_head, _split_top
from .joins import _bare, _card_ends, _edge_pairs, _expanded_tokens
from .parser import _column_ref, _table_ref, tokenize
from .statements import _ROW_MARK, _measure_alias, _tables_read


_DATE_TABLES = {"DATESBETWEEN", "DATESINPERIOD", "FIRSTDATE", "LASTDATE", "DATESMTD", "DATESQTD", "DATESYTD",
                "PREVIOUSMONTH", "PREVIOUSQUARTER", "PREVIOUSYEAR", "SAMEPERIODLASTYEAR", "DATEADD", "PARALLELPERIOD"}


def dax_unit(unit):
    measures = unit.get("measures") or []
    return (not unit.get("max_values_grouped") and not unit.get("visual_matrix") and bool(measures)
            and all(m.get("formula_language") == "dax" and m.get("formula") for m in measures))


# The names that the known shapes give to columns and steps of their own.
_OWN_COLUMNS = {"member_value", "member_order", "member_rank", "member_rank_by", "member_test", "member_rows", "member_exists", "every_member",
                "rank_value", "value_up_to_the_row", _ROW_MARK}
_OWN_STEPS = {"selected", "members", "scopes", "fact_rows", "selection", "ranked", "winners", "attributes", "queue_selection", "queue_ranked"}


def source_words(model):
    """Every word that names something in the source: its tables, and whatever the queries behind them say."""
    if "source_words" not in model:
        texts = [str(t["name"]) for t in model.get("context_tables", [])]
        texts += [str((t.get("source_lineage") or {}).get(k) or "") for t in model.get("context_tables", []) for k in ("native_sql", "statement")]
        model["source_words"] = frozenset(re.findall(r"\w+", " ".join(texts).lower()))
    return model["source_words"]


def own_column(unit, model):
    """A column that the visual shows or a formula reads, or a measure, with a name that the known shapes use themselves."""
    if "own_columns" not in model:
        model["own_columns"] = {str(name).lower() for t in model.get("context_tables", []) for c in t["columns"]
                                if {_measure_alias(str(n)) for n in (c["name"], c.get("source_column") or c["name"])} & _OWN_COLUMNS
                                for name in (c["name"], c.get("source_column") or c["name"])}
    for m in unit.get("measures") or []:
        if _measure_alias(m["name"]) == _ROW_MARK:
            return m["name"]
        if model["own_columns"]:
            read = (_column_ref(v) for k, v in _expanded_tokens(m["formula"], model["measures"]) if k in ("qualified", "quoted_qualified"))
            named = next((name for name in read if name.lower() in model["own_columns"]), None)
            if named:
                return named
    return next((g for g in unit.get("group_by") or [] if str(g).lower() in model["own_columns"]), None)


def own_step(sql, model):
    """A table without a schema whose name a step of this statement takes for itself."""
    tables = {str(t["name"]).lower() for t in model.get("context_tables", []) if "." not in str(t["name"])}
    return next((n for n in sorted(tables & _OWN_STEPS) if re.search(rf"\b{n} AS \(", sql or "")), None)


def disconnected_reads(unit, model):
    filters = unit.get("disconnected_filters") or []
    if not filters:
        return set()
    tables = model["table_of"]
    reads = set().union(*(_tables_read(m["formula"], model["measures"], tables) for m in unit["measures"]))
    return {f["table"] for f in filters if f.get("table") and
            _bare(tables.get(f["table"].lower(), f["table"])) in reads}


def crosses_both(paths, origins, target):
    def reaches(node, seen, both):
        if node == target:
            return both
        return any(reaches(b, seen | {b}, both or (b, a) in paths)
                   for a, b in paths if a == node and b not in seen)
    return any(origin != target and reaches(origin, {origin}, False) for origin in origins)


def selection_needs_context(unit, model):
    picks = {}
    for f in unit.get("filters") or []:
        if f.get("stage") == "dimension":
            picks.setdefault(f.get("table"), set()).add(f.get("column"))
    if not picks:
        return False
    independent = model.get("value_filter_behavior") == "independent" and any(len(cs) > 1 for cs in picks.values())
    paths = set()
    for e in model["graph"]:
        if e.get("is_active") is False:
            continue
        many, one = e["from_table"], e["to_table"]
        if _card_ends(e.get("cardinality"))[0] == "one":
            many, one = one, many
        paths.add((one, many))
        if e.get("cross_filter") == "both":
            paths.add((many, one))
    origins = {model["table_of"].get(str(t).lower(), t) for t in picks}
    for m in unit["measures"]:
        tokens = _expanded_tokens(m["formula"], model["measures"])
        calls = {v.upper() for k, v in tokens if k == "func"}
        if independent and any(v.upper() in ("CALCULATE", "CALCULATETABLE") and tokens[i+1:i+2] == [("lparen", "(")]
                               and len(_call_args(tokens, i+1)[1]) > 1 for i, (k, v) in enumerate(tokens) if k == "func"):
            return True
        if "ALLSELECTED" not in calls:
            continue
        for i, tok in enumerate(tokens[:-2]):
            if tok[1].upper() != "ALLSELECTED" or tokens[i+1][0] != "lparen":
                continue
            kind, v = tokens[i+2]
            name = _table_ref(v) if kind in ("qualified", "quoted_qualified") else v.strip("'")
            target = model["table_of"].get(str(name).lower(), name)
            if origins - {target} and ("CROSSFILTER" in calls or crosses_both(paths, origins, target)):
                return True
    return False


def calendar_filter(unit, model):
    keys = {}
    for edge in model["graph"]:
        if edge.get("is_active") is False:
            continue
        for i, end in enumerate(("from_table", "to_table")):
            if _card_ends(edge.get("cardinality"))[i] == "one":
                keys.setdefault(edge[end], set()).update(p[i].lower() for p in _edge_pairs(edge))
    dates, linked = set(), {}
    shown = {model["table_of"].get(str(t).lower(), t) for t in [*(unit.get("group_by_tables") or []), *(f.get("table") for f in unit.get("filters") or [])] if t}
    for table in model.get("context_tables", []):
        name = table["name"]
        for col in table["columns"] if name in shown else []:
            if (col.get("data_type") or "").lower().startswith("date") and (col.get("source_column") or col["name"]).lower() in keys.get(name, ()):
                linked[(table.get("logical_name") or name).lower(), col["name"].lower()] = name
        if "date_table_column" not in table:
            continue
        for col in table["columns"]:
            if (col.get("data_type") or "").lower().startswith("date") and (
                    name in keys or col["name"] == table["date_table_column"]):
                physical = (col.get("source_column") or col["name"]).lower()
                if physical not in keys.get(name, set()):
                    dates.add(((table.get("logical_name") or name).lower(), col["name"].lower()))
    if not dates and not linked:
        return False
    for m in unit["measures"]:
        tokens = _expanded_tokens(m["formula"], model["measures"])
        for i, (kind, value) in enumerate(tokens[:-1]):
            if kind != "func" or tokens[i+1][0] != "lparen" or value.upper() not in (
                    "CALCULATE", "CALCULATETABLE", "TOTALMTD", "TOTALQTD", "TOTALYTD"):
                continue
            _, args = _call_args(tokens, i+1)
            for arg in args[1:]:
                head, inside = _call_head(arg)
                if head == "FILTER":
                    source, selected = _call_head(_split_top(inside)[0])
                    if source == "ALL" and len(selected) == 1 and selected[0][0] in ("func", "str"):
                        continue
                read = {(_table_ref(v).lower(), _column_ref(v).lower()) for k, v in arg if k in ("qualified", "quoted_qualified")}
                # A test for a blank day takes the other filters of the calendar off, as any filter on its day does.
                if read & dates or read & linked.keys() and any(k == "func" and v.upper() in ("BLANK", "ISBLANK") for k, v in arg):
                    return True
    return False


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

    picked = {(physical(f.get("table")), str(f.get("column")).lower()): {str(v).lower() for v in (f["value"] if isinstance(f.get("value"), list) else [f.get("value")])}
              for f in unit.get("filters") or [] if f.get("stage") == "dimension" and f.get("op") in ("in", "=", "eq")}

    def projects_selection(col):
        return col in external and any(t == col[0] and c != col[1] for t, c in external | groups)

    def combined(tokens):
        return any(k == "func" and v.upper() in ("IF", "SWITCH", "COALESCE")
                   or k == "op" and v in ("+", "=", "==", "<>", "<", ">", "<=", ">=") for k, v in tokens)

    def changes_members(arg):
        op, inner = _call_head(arg)
        selected = groups if op == "ALLSELECTED" else external | groups
        if op in ("ALL", "ALLSELECTED", "REMOVEFILTERS"):
            if not inner:
                return bool(selected)
            if len(inner) == 1 and inner[0][0] in ("func", "str"):
                return any(t == physical(inner[0][1].strip("'")) for t, _ in selected)
        elif op:
            return False
        return bool(set(columns(arg)) & selected)

    def replaces(tokens, rows):
        """Whether a CALCULATE in there takes a filter from outside away. For picked `rows` it doesn't matter where the page has picked
        the very value that is asked for: its rows are all there."""
        def lost(arg):
            if _call_head(arg)[0] == "KEEPFILTERS":
                return False
            col = next(columns(arg), None)
            return not (rows and len(arg) == 3 and arg[1] == ("op", "=") and col not in groups and arg[2][1].strip('"').lower() in picked.get(col, ()))
        return any(k == "func" and v.upper() == "CALCULATE" and tokens[i+1:i+2] == [("lparen", "(")]
                   and any(lost(arg) for arg in _call_args(tokens, i+1)[1][1:]) for i, (k, v) in enumerate(tokens))

    def picks_rows(arg, inner):
        """A FILTER over a table's rows, or over a column's values, as the filter of a CALCULATE. The known shapes read a filter that the
        measure replaces off the picked rows, add the measure up once for each value, and leave out the values that no table lists."""
        op, over = _call_head(arg)
        parts = _split_top(over) if op == "FILTER" and over else []
        if len(parts) != 2:
            return False
        head = _call_head(parts[0])[0]
        if head in ("VALUES", "DISTINCT"):
            return not any(k in ("func", "col") for k, _ in parts[1]) or replaces(inner, False)
        return not head and len(parts[0]) == 1 and replaces(inner, True)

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
                if (combined(args[0]) or combined(tokens[:i] + tokens[end+1:])
                        or set(parents) & {"IF", "SWITCH", "COALESCE"}) and any(
                            changes_members(arg) for arg in args[1:]):
                    return True
                changes = [_call_head(arg)[0] for arg in args[1:]]
                if (len(args[0]) == 1 and args[0][0][0] == "func"
                        and set(changes) & {"USERELATIONSHIP", "CROSSFILTER"}):
                    return True
                if direct and set(changes) - {"ALLSELECTED"} and any(p in ("SUMX", "MAXX", "MINX", "AVERAGEX") for p in parents):
                    return True
                if "FILTER" in changes and (len(changes) > 1 or any(p.endswith("X") for p in parents)):
                    return True
                if any(picks_rows(arg, args[0]) for arg in args[1:]):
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
