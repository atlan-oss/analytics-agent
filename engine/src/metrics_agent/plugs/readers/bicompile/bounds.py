# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Atlan Pte. Ltd.
"""A CALCULATE whose filter compares a column of the measure's own table with a value of the visual's row, such as a running total
over the fact's own date in a model without a calendar. Part of bicompile; see __init__.py.

    CALCULATE([Revenue], FILTER(ALLSELECTED(Orders[Date]), Orders[Date] <= MAX(Orders[Date])))

The value is read once for each row of the visual. The table's rows are then taken again for each of those rows, the ones that
pass, and the expression is computed over them by the same rules as any other."""
from __future__ import annotations

import re

from metrics_agent.sockets import REFUSED, TRANSLATED
from .common import CompileError, Result

# What an expression over the rows taken may call: nothing that looks at, or changes, more than its rows and its own filters.
_OVER_ROWS = frozenset("""ABS AND AVERAGE AVERAGEX BLANK CALCULATE COALESCE COUNT COUNTA COUNTROWS COUNTX CURRENCY DATE DATEDIFF DAY
DISTINCT DISTINCTCOUNT DISTINCTCOUNTNOBLANK DIVIDE FILTER IF IFERROR INT ISBLANK KEEPFILTERS MAX MAXX MEDIAN MIN MINX MONTH NOT OR
PERCENTILE.EXC PERCENTILE.INC RELATED ROUND SQRT STDEV.P STDEV.S SUM SUMX SWITCH VALUES VAR.P VAR.S YEAR""".split())
_BLANK_WHERE_NO_ROWS = frozenset("""AVERAGE AVERAGEX CALCULATE COUNT COUNTA COUNTROWS COUNTX DISTINCTCOUNT DISTINCTCOUNTNOBLANK DIVIDE
FILTER KEEPFILTERS MAX MAXX MEDIAN MIN MINX RELATED SUM SUMX VALUES""".split())
_IN_A_TEST = frozenset("AND BLANK DATE DAY EDATE EOMONTH INT ISBLANK MONTH NOT OR TODAY YEAR".split())
_IN_A_FILTER = frozenset("AND BLANK DATE ISBLANK KEEPFILTERS NOT OR".split())
_OF_THE_ROW = ("MIN", "MAX", "SELECTEDVALUE", "FIRSTDATE", "LASTDATE", "AVERAGE", "SUM", "COUNT", "DISTINCTCOUNT")
_HOLDS_ONE = ("CALCULATE", "SUMX", "AVERAGEX", "MINX", "MAXX", "COUNTX", "COUNTROWS")
_TYPES = {"date": "dateTime", "num": "double", "str": "string"}


def _calls(toks: list) -> set[str]:
    return {v.upper() for (k, v), (after, _v) in zip(toks, [*toks[1:], (None, None)]) if k == "func" and after == "lparen"}


def _what_is_aggregated(toks: list) -> list:
    """These tokens without the filters of a CALCULATE and without RELATED: neither says whose rows are added up."""
    out, i = [], 0
    while i < len(toks):
        word = toks[i][1].upper() if toks[i][0] == "func" and toks[i + 1:i + 2] and toks[i + 1][0] == "lparen" else ""
        end, args = _call_args(toks, i + 1) if word in ("CALCULATE", "RELATED") else (None, [])
        if end is None:
            out.append(toks[i])
            i += 1
            continue
        out += [("lparen", "("), *(_what_is_aggregated(args[0]) if word == "CALCULATE" else []), ("rparen", ")")]
        i = end + 1
    return out


def _columns_filtered(toks: list) -> set[str]:
    """The columns, lower, that the CALCULATEs of these tokens filter by: each replaces what the rows were taken with."""
    found, i = set(), 0
    while i < len(toks):
        if toks[i][0] == "func" and toks[i][1].upper() == "CALCULATE" and toks[i + 1:i + 2] and toks[i + 1][0] == "lparen":
            _end, args = _call_args(toks, i + 1)
            found |= {_column_ref(v).lower() for arg in args[1:] for k, v in arg if k in ("qualified", "quoted_qualified")}
        i += 1
    return found


def _definitions(toks: list) -> tuple[dict[str, list], list] | None:
    """`VAR a = e1 VAR b = e2 RETURN body` as ({name: its tokens}, body). None where it is not that."""
    found: dict[str, list] = {}
    while toks and toks[0] == ("func", "VAR"):
        if len(toks) < 5 or toks[1][0] != "func" or toks[2] != ("op", "="):
            return None
        depth, end = 0, None
        for i, (kind, value) in enumerate(toks[3:], 3):
            depth += (kind == "lparen") - (kind == "rparen")
            if not depth and kind == "func" and value.upper() in ("VAR", "RETURN"):
                end = i
                break
        if end is None:
            return None
        found[toks[1][1].upper()], toks = toks[3:end], toks[end:]
    if found:
        if not toks or toks[0] != ("func", "RETURN"):
            return None
        toks = toks[1:]
    return found, toks


class _Reader:
    """Reads the filters of one CALCULATE: what each takes off the context, and what it tests."""

    def __init__(self, measures, table_of, row_formulas, variables, types):
        self.measures, self.types = measures, types
        self.table_of = {k.lower(): v for k, v in table_of.items()}
        self.row_formulas, self.variables = row_formulas, variables
        self.table = self.name = None                       # the table tested, and what the formula calls it
        self.bounds: list[tuple[str, str, str]] = []         # (its name as a column, its formula, its type)
        self.tests: list[list] = []
        self.removed: list[tuple[str, set | None, set]] = []  # (ALL or ALLSELECTED, the columns or None for the table, but these)
        self.taken: list[tuple[str, set | None, set]] = []    # the ones that are the table of a FILTER, which holds their columns
        self.tested: set[str] = set()
        self.kept: set[str] = set()                         # VALUES(T[c]): the row's own value of c again
        self.beside: list[list] = []

    def table_named(self, toks) -> str | None:
        if len(toks) != 1 or toks[0][0] not in ("func", "str"):
            return None
        name = toks[0][1]
        return self.table_of.get((name[1:-1].replace("''", "'") if toks[0][0] == "str" else name).lower())

    def column(self, toks) -> tuple[str, str] | None:
        """(the column, lower; its table) of `T[c]`."""
        if len(toks) != 1 or toks[0][0] not in ("qualified", "quoted_qualified"):
            return None
        table, column = str(_table_ref(toks[0][1]) or ""), _column_ref(toks[0][1]).lower()
        if f"{table}[{column}]".lower() in self.row_formulas or table.lower() not in self.table_of:
            return None
        if self.table is None:
            self.table, self.name = self.table_of[table.lower()], table
        return column, self.table_of[table.lower()]

    def bound(self, toks) -> list | None:
        """The value of the row as a column of the rows taken."""
        text = _text_of(toks)
        if {v.upper() for k, v in toks if k == "func"} & set(self.variables):
            return None
        head = _call_head(toks)[0]
        kind = _kind_of_value(re.sub("^SELECTEDVALUE", "MAX", text, flags=re.I), self.measures, self.types) or (
            "num" if head in ("AVERAGE", "SUM", "COUNT", "DISTINCTCOUNT") else None)
        if kind is None:
            return None
        known = next((name for name, other, _k in self.bounds if other == text), None)
        if known is None:
            known = f"row_bound_{len(self.bounds) + 1}"
            self.bounds.append((known, text, kind))
        return [("quoted_qualified", f"'{self.name}'[{known}]")]

    def test(self, toks) -> list | None:
        """A predicate with every value of the row in it read as a column, or None where it reads anything else than this table's
        row. The first column names the table."""
        out, i = [], 0
        while i < len(toks):
            kind, value = toks[i]
            called = kind == "func" and i + 1 < len(toks) and toks[i + 1][0] == "lparen"
            if called:
                end, args = _call_args(toks, i + 1)
                if end is None:
                    return None
                word, call = value.upper(), toks[i:end + 1]
                if word == "ISONORAFTER":                    # what Power BI's own running total writes
                    if len(args) != 3 or args[2] != [("func", "DESC")] or self.column(args[0]) is None:
                        return None
                    inner = self.test([*args[0], ("op", "<="), *args[1]])
                elif word in _OF_THE_ROW:
                    word = {"FIRSTDATE": "MIN", "LASTDATE": "MAX"}.get(word, word)
                    inner = self.bound([("func", word), *call[1:]]) if (
                        len(args) == 1 and self.name and (self.column(args[0]) or (None, None))[1] == self.table) else None
                elif word in _IN_A_TEST:
                    parts = [self.test(arg) for arg in args if arg]
                    if None in parts:
                        return None
                    inner = [toks[i], toks[i + 1]]
                    for n, part in enumerate(parts):
                        inner += ([("comma", ",")] if n else []) + part
                    inner.append(("rparen", ")"))
                else:
                    return None
                if inner is None:
                    return None
                out += inner
                i = end + 1
                continue
            if kind == "func" and value.upper() in self.variables:
                inner = self.bound(self.variables[value.upper()]) if self.name else None
                if inner is None:
                    return None
                out += inner
            elif kind in ("qualified", "quoted_qualified"):
                column = self.column([toks[i]])
                if column is None or column[1] != self.table:
                    return None
                self.tested.add(column[0])
                out.append(toks[i])
            elif kind == "col" or kind == "func" and value.upper() not in ("TRUE", "FALSE", "IN"):
                return None
            else:
                out.append(toks[i])
            i += 1
        return out

    def removes(self, head: str, inner: list) -> bool:
        """What ALL, REMOVEFILTERS, ALLSELECTED or ALLEXCEPT takes off, of this table alone."""
        parts = _split_top(inner)
        how = "ALLSELECTED" if head == "ALLSELECTED" else "ALL"
        whole = self.table_named(parts[0]) if parts else None
        if whole:
            columns = [self.column(p) for p in parts[1:]]
            if None in columns or (head == "ALLEXCEPT") != bool(columns) or self.table not in (None, whole):
                return False
            self.table, self.name = whole, self.name or parts[0][0][1].strip("'").replace("''", "'")
            self.removed.append((how, None, {c for c, _t in columns}))
            return all(t == whole for _c, t in columns)
        columns = [self.column(p) for p in parts]
        if not columns or None in columns or head == "ALLEXCEPT" or any(t != self.table for _c, t in columns):
            return False
        self.removed.append((how, {c for c, _t in columns}, set()))
        return True

    @staticmethod
    def names_only(test: list, columns: set | None) -> bool:
        """Whether a test over ALL of these columns reads them alone, as it must."""
        return columns is None or {_column_ref(v).lower() for k, v in test if k in ("qualified", "quoted_qualified")
                                   and not _column_ref(v).startswith("row_bound_")} <= columns

    def filter(self, toks) -> bool:
        if len(toks) == 1 and toks[0][0] == "func" and _call_head(self.variables.get(toks[0][1].upper(), []))[0] == "FILTER":
            toks = self.variables[toks[0][1].upper()]        # a table that a variable holds, read in the same context
        head, inner = _call_head(toks)
        if head in ("ALL", "REMOVEFILTERS", "ALLSELECTED", "ALLEXCEPT"):
            return self.removes(head, inner)
        if head == "VALUES":
            column = self.column(inner)
            if column is None or column[1] != self.table:
                return False
            self.kept.add(column[0])
            return True
        found = len(self.bounds)
        if head == "FILTER":
            parts = _split_top(inner)
            over, columns = _call_head(parts[0]) if len(parts) == 2 else (None, [])
            if over not in ("ALL", "REMOVEFILTERS", "ALLSELECTED", "ALLEXCEPT") or not self.removes(over, columns):
                return False
            self.taken.append(self.removed[-1])
            test = self.test(parts[1])
            if test is None or not self.names_only(test, self.removed[-1][1]):
                return False
            self.tests.append(test)
            return True
        before = set(self.tested)
        self.tested = set()
        test = self.test(toks)
        mine, self.tested = self.tested, before | self.tested
        if test is None or len(self.bounds) == found:       # a filter with nothing of the row in it: the expression's own
            self.tested = before
            self.beside.append(toks)
            return _calls(toks) <= _IN_A_FILTER and not {v.upper() for k, v in toks if k == "func"} & set(self.variables)
        if len(mine) != 1:
            return False
        self.tests.append(test)
        self.removed.append(("ALL", mine, set()))
        return True


def _as_calculate(toks: list, measures: dict[str, str], row_formulas: set[str]) -> list:
    """`SUMX(FILTER(ALL(T), test), a value of the row)` as `CALCULATE(SUMX(T, the value), FILTER(ALL(T), test))`, COUNTROWS of such
    a FILTER alike, and SUMX over the values of a column of a measure that adds up as CALCULATE of the measure: the same rows."""
    head, inner = _call_head(toks)
    parts = _split_top(inner) if head in ("SUMX", "AVERAGEX", "MINX", "MAXX", "COUNTX", "COUNTROWS") else []
    table = _call_head(parts[0]) if len(parts) == (1 if head == "COUNTROWS" else 2) else (None, [])
    over, columns = _call_head(_split_top(table[1])[0]) if table[0] == "FILTER" and table[1] else (None, [])
    if over not in ("ALL", "ALLSELECTED", "ALLEXCEPT"):
        return toks
    name = _split_top(columns)[0] if columns else []
    if len(name) == 1 and name[0][0] in ("func", "str"):
        if parts[1:] and _not_row_level(parts[1], measures, row_formulas):
            return toks
        value = [("func", head), ("lparen", "("), *name, *([("comma", ","), *parts[1]] if parts[1:] else []), ("rparen", ")")]
    elif head == "SUMX" and _additive(_text_of(parts[1]), measures) and any(k == "col" for k, _v in parts[1]):
        value = parts[1]
    else:
        return toks
    return [("func", "CALCULATE"), ("lparen", "("), *value, ("comma", ","), *parts[0], ("rparen", ")")]


def _own_bound_form(formula: str, measures: dict[str, str], table_of: dict[str, str], row_formulas: set[str],
                    types: dict | None, depth: int = 0) -> dict | None:
    """The parts of such a CALCULATE, or None for any other formula."""
    try:
        parsed = _definitions(_strip_parens(tokenize(formula or "")))
    except CompileError:
        return None
    if parsed is None or not types:
        return None
    variables, toks = parsed
    toks = _strip_parens(toks)
    if len(toks) == 1 and toks[0][0] == "col" and depth < 8:
        key = _column_ref(toks[0][1]).lower()
        return (_own_bound_form(measures[key], measures, table_of, row_formulas, types, depth + 1)
                if key in measures and key not in row_formulas else None)
    head, inner = _call_head(_as_calculate(toks, measures, row_formulas))
    args = _split_top(inner) if head == "CALCULATE" else []
    if len(args) < 2:
        return None
    reader = _Reader(measures, table_of, row_formulas, variables, types)
    if not all(reader.filter(arg) for arg in args[1:]) or not reader.bounds:
        return None
    expression = args[0]
    named = {v.upper() for k, v in expression if k == "func"}
    whole = _expanded_tokens(_text_of(expression), measures)
    if named & set(variables) or not _calls(whole) <= _OVER_ROWS or _tables_read(
            _text_of(_what_is_aggregated(whole)), measures, table_of, rows_only=True) != {_bare(reader.table)}:
        return None
    return {"table": reader.table, "name": reader.name, "expression": expression, "bounds": reader.bounds, "tests": reader.tests,
            "removed": reader.removed, "taken": reader.taken, "tested": reader.tested, "kept": reader.kept, "beside": reader.beside}


def _without_bound_variables(formula: str, measures: dict[str, str], table_of: dict[str, str], row_formulas: set[str],
                             types: dict | None) -> list | None:
    """The tokens of a formula whose variables hold such a CALCULATE, or a value that one compares with, with each variable
    written out. None where that is not the same formula, or where there is no such CALCULATE in it."""
    try:
        parsed = _definitions(_strip_parens(tokenize(formula or "")))
    except CompileError:
        return None
    if parsed is None or not parsed[0]:
        return None
    variables, toks = parsed
    found = False

    def written(expression: list) -> list:
        """The CALCULATEs of these tokens, each with the variables that its filters use defined in front of it."""
        nonlocal found
        out, i = [], 0
        while i < len(expression):
            kind, value = expression[i]
            if kind == "func" and value.upper() in _HOLDS_ONE and expression[i + 1:i + 2] and expression[i + 1][0] == "lparen":
                end, _args = _call_args(expression, i + 1)
                call = expression[i:(end or i) + 1]
                used, waiting = [], [call]
                while waiting:                               # a table that a variable holds may use another variable
                    words = {v.upper() for k, v in waiting.pop() if k == "func"}
                    waiting += [variables[n] for n in variables if n in words and n not in used]
                    used += [n for n in variables if n in words and n not in used]
                used = [n for n in variables if n in used]
                if end is not None:
                    whole = [("lparen", "(")]
                    for name in used:
                        whole += [("func", "VAR"), ("func", name), ("op", "="), *variables[name]]
                    whole += ([("func", "RETURN")] if used else []) + call + [("rparen", ")")]
                    if _own_bound_form(_text_of(whole), measures, table_of, row_formulas, types):
                        found = True
                        out += whole
                        i = end + 1
                        continue
            out.append(expression[i])
            i += 1
        return out
    toks = written(toks)
    for name in reversed(list(variables)):
        value = written(variables[name])
        free, depth, inside = [], 0, None
        for n, (kind, word) in enumerate(toks):             # not the ones that a CALCULATE above carries with it
            depth += (kind == "lparen") - (kind == "rparen")
            if inside is None and (kind, word) == ("func", "VAR"):
                inside = depth
            elif inside is not None and depth < inside:
                inside = None
            if inside is None and kind == "func" and word.upper() == name:
                free.append(n)
        for n in reversed(free):
            toks = toks[:n] + [("lparen", "("), *value, ("rparen", ")")] + toks[n + 1:]
    return toks if found else None


def _own_bound_statement(unit: dict, m: dict, form: dict, rules, dialect: str, compile_, *, measures: dict, columns: dict, types: dict,
                         renames: dict | None, graph: list[dict], table_of: dict[str, str], row_formulas: set[str],
                         text_key: bool) -> Result:
    """One statement: the row's values, the table's rows taken for each row of the visual, and the expression over them.
    `compile_` compiles a unit over the columns and the types it is given."""
    res = Result()
    source, name = unit["warehouse_tables"][0], m["name"]

    def refused(why: str) -> Result:
        res.coverage, res.reason = REFUSED, f"measure {name!r}: {why}"
        return res
    renames = renames or {}

    def read_as(column: str) -> str:
        return str(renames.get((_bare(source), column), column)).lower()
    removed = [(how, None if cols is None else {read_as(c) for c in cols}, {read_as(c) for c in but})
               for how, cols, but in form["removed"]]
    kept, tested = {read_as(c) for c in form["kept"]}, {read_as(c) for c in form["tested"]}
    ctx = _UnitContext(source)
    ctx.graph, ctx.types, ctx.renames, ctx.text_key = graph, dict(types), dict(renames), text_key
    ctx.source_compared = not text_key
    reached = ctx.expanded(source)

    def gone(column: str, table: str | None) -> str | None:
        """ALL where the CALCULATE takes the filters off this column, ALLSELECTED where it takes only the visual's row off."""
        column, table, how = str(column).lower(), _bare(table or source), None
        for kind, cols, but in removed:
            here = table in reached if cols is None else table == _bare(source) and column in cols
            if here and not (table == _bare(source) and column in but):
                how = "ALL" if "ALL" in (how, kind) else kind
        return how
    groups = list(unit.get("group_by") or [])
    tables = list(unit.get("group_by_tables") or [None] * len(groups))
    own = [_bare(t or source) == _bare(source) for t in tables]
    filters = list(unit.get("filters") or [])
    by_measure = [f for f in filters if str(f.get("stage") or "").lower() == "measure"]
    if unit.get("top_n") or any(str(f.get("op") or "").lower() == "top_n" for f in filters):
        return refused("a value of the row beside a Top N is not compiled")
    if by_measure and any(how == "ALLSELECTED" for how, *_x in removed):
        return refused("ALLSELECTED reads only the rows that the filter on a measure keeps, which this statement does not know")
    if kept - {str(g).lower() for g, mine in zip(groups, own) if mine}:
        return refused("VALUES of a column that the visual does not show, beside a value of the row, is not compiled")
    if tested & kept:
        return refused("VALUES of the column that is compared with a value of the row is not compiled")
    replaced = {read_as(c) for c in _columns_filtered(_expanded_tokens(_text_of(form["expression"]), measures))}
    page = {str(f["column"]).lower() for f in filters if f.get("column")}
    if replaced & (tested | {c for how, cols, but in form["taken"] if cols is None
                             for c in {read_as(b) for b in but} | (page if how == "ALLSELECTED" else set())}):
        # FILTER holds whole rows: another value of one of their columns finds none of them again.
        return refused("a CALCULATE in it filters by a column that the rows were already taken by")
    stays = [i for i, (g, t) in enumerate(zip(groups, tables)) if gone(g, t) is None or own[i] and str(g).lower() in kept]
    plain = {k: v for k, v in unit.items() if k not in ("totals", "top_n", "sort", "native_source")}
    op = (rules.operator("null_safe_eq", dialect) or {}).get("emit") or {}
    same = (op.get("dialect_templates") or {}).get(str(dialect).lower()) or op.get("template")
    if groups and not same:
        return refused(f"its rows are matched NULL to NULL, which has no form for the {dialect} dialect")

    # -- the row's values, on every row that the visual can show: a member of another table without rows of this one too
    first = dict(plain, blank_rows=None if all(own) else "shown", measures=[
        {"name": bound, "formula": formula, "formula_language": "dax"} for bound, formula, _k in form["bounds"]])
    row = compile_(first, columns, types)
    if row.coverage != TRANSLATED or not row.sql:
        return refused(f"the value of the row that it compares with does not compile ({row.reason})")
    names, values = _leaf_names(row, first)
    if len(values) != len(form["bounds"]):
        return refused("the value of the row that it compares with does not compile")

    # -- the table's rows for each of them
    logical = [k for k, v in table_of.items() if _bare(v) == _bare(source)]
    known_as = {str(x).lower() for x in [*logical, source, _bare(source)]}
    wider = {**types, **{(t, bound): _TYPES[kind] for t in known_as for bound, _f, kind in form["bounds"]}}
    keys = [f"row_key_{i + 1}" for i in range(len(groups))]
    ctx.types, ctx.plan = wider, _JoinPlan("f")
    ctx.plan.table_at["f"] = _bare(source)
    parser = _Parser([], rules, "dax", "f", dialect, measures=measures)
    parser.home, parser.ctx = (table_of, source), ctx
    conditions = []
    try:
        for test in form["tests"]:
            conditions.append(re.sub(r"\bf\.(row_bound_\d+)\b", r"b.\1", parser._row_predicate(test)))
    except CompileError as exc:
        return refused(f"its filter does not compile ({exc})")

    def text(i: int) -> bool:
        return text_key and any(ctx.is_text(t, str(groups[i]).lower()) for t in ({_bare(tables[i])} if tables[i] else known_as))

    def matched(i: int, one: str, other: str) -> str:
        fold = _Parser._text_key if text(i) else (lambda sql: sql)
        return same.replace("{0}", fold(one)).replace("{1}", fold(other))
    again = [str(groups[i]) for i in stays if own[i]]
    if again and not form["beside"] and "CALCULATE" not in _calls(_expanded_tokens(_text_of(form["expression"]), measures)):
        # Nothing in the expression can replace the row's own value of these, so only its rows are taken. A column that the model
        # adds is not one of the table's.
        direct = [i for i in stays if own[i] and not any(f"{t}[{str(groups[i]).lower()}]" in row_formulas for t in known_as)]
        conditions += [matched(i, f"f.{_legal(str(groups[i]))}", f"b.{keys[i]}") for i in direct]
        stays = [i for i in stays if i not in direct]
    selected = [f"r.{n} AS {k}" for n, k in zip(names, keys)] + [f"r.{v} AS {b[0]}" for v, b in zip(values, form["bounds"])]
    rows = ("SELECT " + ", ".join([*(f"b.{k}" for k in keys), "f.*"]) + "\nFROM   (\n    SELECT " + ", ".join(selected)
            + "\n    FROM   (\n" + _indent(row.sql, "        ") + "\n    ) r\n) b\nJOIN " + source + " f\n  ON  "
            + "\n  AND ".join(conditions))

    # -- the expression over them, by the row and by every column whose own filter stays
    formula = _text_of(form["expression"])
    for beside in form["beside"]:
        named = {_column_ref(v).lower() for k, v in beside if k in ("qualified", "quoted_qualified")}
        test = _text_of(beside)
        if _call_head(beside)[0] != "KEEPFILTERS" and (named & form["kept"] or any(cols is None or named & cols for _h, cols, _b in form["taken"])):
            test = f"KEEPFILTERS ( {test} )"                 # beside a FILTER over its column, both hold
        formula = f"CALCULATE ( {formula} , {test} )"
    over = dict(plain, listed_elsewhere=True, blank_rows="hidden", group_by=[*keys, *(groups[i] for i in stays)],
                group_by_tables=[*([source] * len(keys)), *(tables[i] or source for i in stays)],
                filters=[f for f in filters if f not in by_measure and (not f.get("column") or gone(f["column"], f.get("table")) != "ALL"
                                                                        or str(f["column"]).lower() in kept and _bare(f.get("table") or source) == _bare(source))],
                measures=[{"name": "value up to the row", "formula": formula, "formula_language": "dax"}])
    more = {t: ({*c, *keys} if _bare(t) == _bare(source) else c) for t, c in columns.items()}
    value = compile_(over, more, types)
    if value.coverage != TRANSLATED or not value.sql:
        return refused(f"its expression does not compile over the rows of the row ({value.reason})")
    if len(re.findall(rf"\b(?:FROM|JOIN)\s+{re.escape(source)}(?=\s|$)", value.sql, re.I)) != 1:
        return refused("its expression reads the table more than once")
    found, answer = _leaf_names(value, over)
    if not answer:
        return refused("its expression does not compile over the rows of the row")
    taken = _read_statements(value.sql, {source: rows})
    on = [matched(i, f"v.{found[i]}", f"v.{found[len(keys) + n]}") for n, i in enumerate(stays)]
    tokens = _expanded_tokens(formula, measures)
    blank = not any(k == "num" for k, _v in tokens) and _calls(tokens) <= _BLANK_WHERE_NO_ROWS
    alias = _measure_alias(name)
    if blank and unit.get("blank_rows") == "hidden" or not groups:
        res.sql = ("SELECT " + ",\n       ".join([*(f"v.{n} AS {shown}" for n, shown in zip(found, names)), f"v.{answer[0]} AS {alias}"])
                   + "\nFROM   (\n" + _indent(taken) + "\n) v")
        tests = on + ([f"v.{answer[0]} IS NOT NULL"] if groups else [])
        res.sql += "\nWHERE  " + "\n  AND  ".join(tests) if tests else ""
    else:
        # A row of the visual that no row of the table was taken for shows the expression's value over none.
        nothing = compile_(dict(over, group_by=[], group_by_tables=[]), columns, types)
        if nothing.coverage != TRANSLATED or not nothing.sql:
            return refused(f"its value where there are no rows does not compile ({nothing.reason})")
        empty = _read_statements(nothing.sql, {source: f"SELECT *\nFROM   {source} f\nWHERE  1 = 0"})
        joined = [same.replace("{0}", f"v.{found[i]}").replace("{1}", f"b.{names[i]}") for i in range(len(keys))]
        shown = f"CASE WHEN v.taken IS NULL THEN n.{answer[0]} ELSE v.{answer[0]} END"
        inner = (f"SELECT v.*, 1 AS taken\nFROM   (\n{_indent(taken)}\n) v" + ("\nWHERE  " + "\n  AND  ".join(on) if on else ""))
        res.sql = ("SELECT " + ",\n       ".join([*(f"b.{n} AS {n}" for n in names), f"{shown} AS {alias}"])
                   + f"\nFROM   (\n{_indent(row.sql)}\n) b\nCROSS JOIN (\n{_indent(empty)}\n) n\nLEFT JOIN (\n{_indent(inner)}\n) v\n  ON  "
                   + "\n  AND ".join(joined) + (f"\nWHERE  ({shown}) IS NOT NULL" if unit.get("blank_rows") == "hidden" else ""))
    res.rules_used = list(dict.fromkeys([*row.rules_used, *value.rules_used, *parser.used, "engine.dax_bound_of_the_row"]))
    res.gotchas = list(dict.fromkeys([*row.gotchas, *value.gotchas]))
    res.coverage = TRANSLATED
    called = {v.lower(): k for (_t, k), v in renames.items() if _t == _bare(source)}
    again = [called.get(column.lower(), column) for column in again]
    if again:
        res.gotchas.append(f"{name}: its filter takes only {', '.join(sorted(form['tested']))} off the row, as the dashboard's does, so the "
                           f"total starts again for each {', '.join(again)}")
    if any(kind == "str" for *_x, kind in form["bounds"]):
        res.gotchas.append(f"{name}: text is put in order by its characters, which is Power BI's order for plain letters, digits and "
                           f"months such as 2024-05; accents and punctuation may be placed elsewhere")
    return res


# At the end because these modules and this one call each other, and a name is looked up only when a function runs.
from .parser import (  # noqa: E402
    _Parser,
    _column_ref,
    _table_ref,
    tokenize,
)
from .expressions import (  # noqa: E402
    _UnitContext,
    _call_args,
    _call_head,
    _split_top,
)
from .statements import (  # noqa: E402
    _additive,
    _kind_of_value,
    _leaf_names,
    _legal,
    _measure_alias,
    _not_row_level,
    _strip_parens,
    _tables_read,
    _text_of,
)
from .joins import (  # noqa: E402
    _JoinPlan,
    _bare,
    _expanded_tokens,
)
from .units import (  # noqa: E402
    _indent,
    _read_statements,
)
