# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Atlan Pte. Ltd.
"""The dates a DAX formula reads: time intelligence, running totals and the filters written like them, as methods of the parser.
Part of bicompile; see __init__.py."""
from __future__ import annotations

import re

# The parser is built on this class, so its module's names are read when a method runs.
from . import parser as _p
from .common import CompileError


class _Dates:
    def _date_column(self, toks, head: str) -> tuple[str, str]:
        self.untranslatable.append({"construct": head, "why": "time intelligence"})
        try:
            col = self._date_column_of(toks, head)
        except CompileError:
            raise
        self.untranslatable.pop()
        return col

    def _date_column_of(self, toks, head: str) -> tuple[str, str]:
        """The date table's date column a time-intelligence function names: (warehouse table,
        column), checked against the relationship the statement's dates come through."""
        col = self._column_arg(toks)
        if col is None or col[1] is None:
            raise CompileError(f"{head} is compiled over a date table's date column, written "
                               f"Table[Column]")
        ctx = self.ctx
        info = ctx.date_keys.get(col) if ctx is not None else None
        if info is None and ctx is not None:
            info = _p._keyed_date(ctx, col, self.home[0] if self.home else None)
        if info is None:
            raise CompileError(
                f"{head} over {col[1]}[{col[0]}]: time intelligence is compiled over the date "
                f"column of a date table that an active many-to-one relationship from the "
                f"measure's table reaches ON THAT COLUMN (the case in which the tool removes "
                f"the date table's other filters too); this column is not one")
        return col

    def _number_arg(self, toks) -> int:
        vals = [v for _k, v in toks]
        if len(toks) == 1 and toks[0][0] == "num" and "." not in vals[0]:
            return int(vals[0])
        if len(toks) == 2 and toks[0] == ("op", "-") and toks[1][0] == "num" \
                and "." not in vals[1]:
            return -int(vals[1])
        raise CompileError("a time-intelligence interval count is compiled as a whole-number "
                           "literal")

    def _date_set(self, head: str, inner, label: str | None = None) -> "_DateSet":
        """A time-intelligence date set as data (`_DateSet`); its SQL is the date-set
        statement's (`_compile_time_unit`). Only the forms whose dates follow from the dates
        of the visual's row are read; the rest are refused by name."""
        parts = _p._split_top(inner) if inner else []
        if not parts:
            raise CompileError(f"{head} needs a date column")
        col = self._date_column(parts[0], label or head)
        units = {"DAY": ("day", 1), "MONTH": ("month", 1), "QUARTER": ("month", 3),
                 "YEAR": ("month", 12)}

        def unit(toks) -> tuple[str, int]:
            word = toks[0][1].upper() if len(toks) == 1 and toks[0][0] == "func" else None
            if word not in units:
                raise CompileError(f"{head}: the interval is DAY, MONTH, QUARTER or YEAR")
            return units[word]

        self.used.append(f"engine.dax_time_{head.lower()}")
        if head in ("DATESYTD", "DATESQTD", "DATESMTD"):
            period = {"DATESYTD": "year", "DATESQTD": "quarter", "DATESMTD": "month"}[head]
            year_end = None
            if len(parts) == 2 and head == "DATESYTD":
                year_end = _p._year_end(parts[1])
            elif len(parts) != 1:
                raise CompileError(f"{head} is compiled with its date column"
                                   + (" and a year-end date" if head == "DATESYTD" else ""))
            return _p._DateSet("to_date", col, period=period, year_end=year_end)
        if head in ("LASTDATE", "FIRSTDATE"):
            if len(parts) != 1:
                raise CompileError(f"{head} takes its date column only")
            return _p._DateSet("edge", col, previous=head == "FIRSTDATE")
        if head == "SAMEPERIODLASTYEAR":
            if len(parts) != 1:
                raise CompileError("SAMEPERIODLASTYEAR takes its date column only")
            return _p._DateSet("shift", col, part="month", n=-12)
        if head == "DATEADD":
            if len(parts) != 3:
                raise CompileError("DATEADD is compiled as DATEADD(dates, n, interval)")
            part, k = unit(parts[2])
            return _p._DateSet("shift", col, part=part, n=self._number_arg(parts[1]) * k)
        if head == "PARALLELPERIOD":
            if len(parts) != 3:
                raise CompileError("PARALLELPERIOD is compiled as PARALLELPERIOD(dates, n, "
                                   "interval)")
            part, k = unit(parts[2])
            if part == "day":
                raise CompileError("PARALLELPERIOD shifts by MONTH, QUARTER or YEAR")
            return _p._DateSet("parallel", col, n=self._number_arg(parts[1]), months=k)
        if head in ("PREVIOUSMONTH", "PREVIOUSQUARTER", "PREVIOUSYEAR"):
            if len(parts) != 1:
                raise CompileError(f"{head} takes its date column only")
            months = {"PREVIOUSMONTH": 1, "PREVIOUSQUARTER": 3, "PREVIOUSYEAR": 12}[head]
            return _p._DateSet("parallel", col, n=-1, months=months, previous=True)
        if head == "DATESINPERIOD":
            if len(parts) != 4:
                raise CompileError("DATESINPERIOD is compiled as DATESINPERIOD(dates, end, n, "
                                   "interval)")
            h2, a2 = _p._call_head(parts[1])
            anchor = anchor_fact = None
            today = self._today(parts[1])
            source = _p._bare(self.home[1]) if self.home else None
            other = self._column_arg(a2) if h2 == "MAX" else None
            if today is not None:
                # TODAY() / UTCTODAY(): the service's date, in UTC (seen live: TODAY() is
                # UTCTODAY(), and DATESINPERIOD(d, TODAY(), -12, MONTH) is the year back from
                # it), the same dates on every row.
                anchor = today
            elif h2 == "DATE":
                # A literal end date: the same dates on every row (seen live:
                # DATESINPERIOD(d, DATE(2025, 3, 31), -3, MONTH) is January to March 2025
                # whatever the row's dates).
                anchor = _p._date_literal(parts[1])
            elif other is not None and other != col and source and other[1] == source:
                # From the last date of a column of the measure's own table in the row's
                # context (seen live: MAX(Sales[OrderDate]) back one month is the month up to
                # the row's last sale, the dates outside the row's own included).
                anchor_fact = other[0]
            elif h2 not in ("MAX", "LASTDATE") or self._column_arg(a2) != col:
                raise CompileError("DATESINPERIOD is compiled from the last date of the "
                                   "visual's row (MAX or LASTDATE of the same date column), "
                                   "from the MAX of a date column of the measure's own table, "
                                   "or from a DATE(year, month, day) literal")
            part, k = unit(parts[3])
            return _p._DateSet("in_period", col, part=part, n=self._number_arg(parts[2]) * k,
                            anchor=anchor, anchor_fact=anchor_fact)
        if head == "DATESBETWEEN":
            if len(parts) != 3:
                raise CompileError("DATESBETWEEN is compiled as DATESBETWEEN(dates, start, end)")
            if self._is_blank(parts[1]) and self._last_date_of(parts[2], col):
                # From the first date to the row's last: a running total. Seen live: on the
                # date table's blank row (facts whose date it does not hold) the end is blank
                # too, which DATESBETWEEN reads as the column's last date, so that row shows
                # the grand running total (`open_end`: every date).
                self.used.append("engine.dax_time_running_total")
                return _p._DateSet("to_date", col, period=None, open_end=True)
            return _p._DateSet("between", col,
                            lo=self._today(parts[1]) or _p._date_literal(parts[1]),
                            hi=self._today(parts[2]) or _p._date_literal(parts[2]))
        raise CompileError(f"{head} is not compiled")

    @staticmethod
    def _is_blank(toks) -> bool:
        head, inner = _p._call_head(toks)
        return head == "BLANK" and not inner

    def _last_date_of(self, toks, col) -> bool:
        """`MAX(dates)` / `LASTDATE(dates)` of the same date column: the row's last date."""
        head, inner = _p._call_head(toks)
        return head in ("MAX", "LASTDATE") and self._column_arg(inner) == col

    def _calendar_bounds(self, declarations, predicate, col, anchor):
        """Compile dependent scalar date variables in the original visible calendar context."""
        variables = {anchor.lower(): "c.cutoff"}
        dates = {anchor.lower()}
        pure = {"DATE", "EDATE", "YEAR", "QUARTER", "MONTH", "DAY"}
        while declarations:
            if (len(declarations) < 4 or declarations[0] != ("func", "VAR")
                    or declarations[1][0] != "func" or declarations[2] != ("op", "=")):
                return None
            name = declarations[1][1].lower()
            if name in variables:
                return None
            end = next((i for i in range(3, len(declarations))
                        if declarations[i] == ("func", "VAR")), len(declarations))
            expr, declarations = declarations[3:end], declarations[end:]
            if not expr or any(not (
                    kind in ("num", "lparen", "rparen", "comma")
                    or (kind == "op" and value in ("+", "-", "*"))
                    or (kind == "func" and (value in pure or value.lower() in variables)))
                    for kind, value in expr):
                return None
            sub = self._child(expr, row_filter=None, inlining=self.inlining, share_vars=False)
            sub.vars = [variables]
            variables[name] = sub.parse()
            self._absorb(sub)
            if (_p._call_head(expr)[0] in ("DATE", "EDATE")
                    or (len(expr) == 1 and expr[0][1].lower() in dates)):
                dates.add(name)
        if (len(predicate) != 7 or predicate[3] != ("op", "&&")
                or self._column_arg(predicate[:1]) != col or self._column_arg(predicate[4:5]) != col
                or predicate[1] != ("op", ">=") or predicate[5] != ("op", "<")):
            return None
        lower, upper = predicate[2], predicate[6]
        if any(k != "func" or v.lower() not in dates for k, v in (lower, upper)):
            return None
        return variables[lower[1].lower()], variables[upper[1].lower()]

    def _captured_calendar_boundary(self) -> str | None:
        """A scalar calendar MIN/MAX, captured before FILTER(ALL(calendar), ...)."""
        t = self.t[self.i:]
        if (len(t) < 12 or t[1][0] != "func" or t[2] != ("op", "=")
                or t[3] not in (("func", "MIN"), ("func", "MAX"))
                or t[4][0] != "lparen" or t[6][0] != "rparen"):
            return None
        ret = next((i for i in range(7, len(t)) if t[i] == ("func", "RETURN")), None)
        if ret is None or t[ret + 1:ret + 3] != [("func", "CALCULATE"), ("lparen", "(")]:
            return None
        end, args = _p._call_args(t, ret + 2)
        if end != len(t) - 1 or len(args) != 2:
            return None
        value, filt = args
        col = self._column_arg(t[5:6])
        head, inner = _p._call_head(filt)
        parts = _p._split_top(inner) if head == "FILTER" else []
        if not col or not col[1] or len(parts) != 2:
            return None
        table_op, table = _p._call_head(parts[0])
        if table_op != "ALL" or self._table_arg(table) != col[1]:
            return None
        opening = t[3][1] == "MIN"
        predicate = parts[1]
        if (ret == 7 and len(predicate) == 3 and self._column_arg(predicate[:1]) == col
                and predicate[1] == ("op", "<" if opening else "<=")
                and predicate[2][0] == "func" and predicate[2][1].lower() == t[1][1].lower()):
            ds = _p._DateSet("before_first" if opening else "through_last", col)
        else:
            bounds = self._calendar_bounds(t[7:ret], predicate, col, t[1][1])
            if bounds is None:
                return None
            ds = _p._DateSet("captured_range", col, anchor="min" if opening else "max",
                          lo=bounds[0], hi=bounds[1])
        aggregate = value
        if len(value) == 1 and value[0][0] == "col":
            name = _p._column_ref(value[0][1]).lower()
            aggregate = _p._tokens(self.measures.get(name, ""), self.language)
        fn, column = _p._call_head(aggregate)
        if fn != "SUM" or self._column_arg(column) is None:
            return None
        model_col = ((_p._table_ref(t[5][1]) or "").lower(), _p._column_ref(t[5][1]).lower())
        if not self.ctx or not str(self.ctx.types.get(model_col, "")).lower().startswith(
                ("date", "timestamp")):
            return None
        if (self.row_level or self.date_set or self.row_filter
                or self.window is not None or self.slot_drops or self.slot_keep is not None
                or self.ctx.expanded(col[1]) - {col[1]}):
            raise CompileError("calendar boundary needs an unexpanded calendar in the visual context")
        if any((e.get("cross_filter") or "").lower() in ("both", "bothdirections", "bidirectional")
               for e in self.ctx.graph):
            raise CompileError("calendar boundary under a bidirectional relationship is not compiled")
        col = self._date_column(t[5:6], "a calendar boundary")
        if self.slots is None:
            raise _p._TimeIntelligence()
        sub = self._child(value, row_filter=None, inlining=self.inlining, share_vars=True)
        sub.date_set = _p._DateChain.then(None, [ds])
        try:
            sql = sub.parse()
        finally:
            self._absorb(sub)
        self.i += end + 1
        return sql

    def _bound(self, toks, depth: int = 0) -> tuple | None:
        """A value read once in the row's own context that a filter compares a column with:
        MIN, MAX or SELECTEDVALUE of a column of another table, a whole number, a variable that
        holds one, and any of them plus or minus whole numbers. (aggregate, column, offset),
        the aggregate None for a number alone; None for anything else."""
        toks = _p._strip_parens(list(toks))
        if not toks or depth > 8:
            return None
        nesting = 0
        for i in range(len(toks) - 1, 0, -1):
            kind, value = toks[i]
            nesting += (kind == "rparen") - (kind == "lparen")
            if not nesting and kind == "op" and value in ("+", "-"):
                left, right = self._bound(toks[:i], depth + 1), self._bound(toks[i + 1:], depth + 1)
                if left is None or right is None or right[0] is not None:
                    return None
                return left[0], left[1], left[2] + (right[2] if value == "+" else -right[2])
        if len(toks) == 1:
            kind, value = toks[0]
            if kind == "num" and value.isdigit():
                return None, None, int(value)
            found = self._defined(value) if kind == "func" else None
            return (self._bound(found.tokens, depth + 1)
                    if isinstance(found, _p._Variable) and found.context == self._context() else None)
        head, inner = _p._call_head(toks)
        head = {"LASTDATE": "MAX", "FIRSTDATE": "MIN"}.get(head, head)
        col = self._column_arg(inner) if head in ("MIN", "MAX", "SELECTEDVALUE") else None
        source = _p._bare(self.home[1]) if self.home else None
        return (head, col, 0) if col is not None and col[1] and col[1] != source else None

    def _column_type(self, column: str, table: str) -> str | None:
        """`date`, `num` or `str`: the declared type of a column of a table (as the warehouse
        names it, bare)."""
        names = {table} | {k.lower() for k, v in (self.home[0] if self.home else {}).items()
                           if _p._bare(v) == table}
        kind = next((t for (tab, col), t in self.ctx.types.items()
                     if col == column and (tab in names or _p._bare(tab) in names)), None) or ""
        return next((k for k, pattern in (("date", r"date|time"), ("str", r"string|text|varchar|char"),
                                          ("num", r"int|double|decimal|number|float|currency"))
                     if re.match(f"(?i){pattern}", kind)), None)

    def _bounded_tests(self, pred) -> list[tuple] | None:
        """`T[c] <= MAX(T[c])`, several of them joined by &&, or ISONORAFTER(T[c], MAX(T[c]),
        DESC), what Power BI's own running total writes, as the tests of a `bounded` set:
        (table, column, operator, bound, type)."""
        pred = _p._strip_parens(list(pred))
        joined, start, nesting, tests = [], 0, 0, []
        for i, (kind, value) in enumerate(pred):
            nesting += (kind == "lparen") - (kind == "rparen")
            if not nesting and (kind, value) == ("op", "&&"):
                joined.append(pred[start:i])
                start = i + 1
        if joined:
            for part in [*joined, pred[start:]]:
                found = self._bounded_tests(part)
                if found is None:
                    return None
                tests += found
            return tests
        head, inner = _p._call_head(pred)
        if head == "ISONORAFTER":
            parts = _p._split_top(inner)
            if len(parts) != 3 or parts[2] != [("func", "DESC")]:
                return None
            left, op, right = parts[0], "<=", parts[1]
        else:
            at = [i for i, (kind, value) in enumerate(pred) if kind == "op" and value in _p._COMPARISONS]
            if len(at) != 1:
                return None
            left, op, right = pred[:at[0]], pred[at[0]][1], pred[at[0] + 1:]
            if self._column_arg(left) is None:
                left, op, right = right, {"<": ">", "<=": ">=", ">": "<", ">=": "<="}.get(op, op), left
        col, bound = self._column_arg(left), self._bound(right)
        if col is None or not col[1] or bound is None or bound[1] and bound[1][1] != col[1]:
            return None
        kind = self._column_type(*col) if self.ctx is not None else None
        if (kind is None or kind == "str" and (op not in ("=", "<>") or bound[0] is None or bound[2])
                or bound[1] and self._column_type(*bound[1]) != kind
                or kind == "date" and bound[0] is None):
            return None
        return [(col[1], col[0], op, bound, kind)]

    def _running_dates(self, toks) -> "_DateSet | None":
        """The members of a table up to the row's last one, as a running total is written, and
        the sets written the same way (this year up to today, all of last year):

            FILTER(ALL('Date'), 'Date'[Date] <= MAX('Date'[Date]))
            FILTER(ALLSELECTED('Date'[Date]), ISONORAFTER('Date'[Date], MAX('Date'[Date]), DESC))
            FILTER(ALL('Date'), 'Date'[Year] = MAX('Date'[Year]) - 1)

        or the shorthand `'Date'[Date] <= MAX('Date'[Date])`, over a table that the measure's
        reaches along one relationship. MAX is read in the row's own context, since FILTER adds
        only a row context. ALL replaces every filter on the table or the column it names,
        ALLSELECTED only the visual's own grouping; a set over the date column that the
        relationship is on replaces the whole date table's, as the tool does there. None for
        any other filter."""
        head, inner = _p._call_head(toks)
        pred, over, selected = toks, None, False
        if head == "FILTER":
            parts = _p._split_top(inner)
            if len(parts) != 2:
                return None
            th, tin = _p._call_head(parts[0])
            if th not in ("ALL", "REMOVEFILTERS", "ALLSELECTED"):
                return None
            selected, pred = th == "ALLSELECTED", parts[1]
            col, whole = self._column_arg(tin), self._table_arg(tin)
            if col is None and whole is None:
                return None
            over = col or (None, whole)
        tests = self._bounded_tests(pred) if self.ctx is not None else None
        if not tests or not any(bound[0] for *_t, bound, _k in tests):
            return None
        table = tests[0][0]
        columns = {column for _t, column, *_x in tests}
        if len({t for t, *_x in tests}) != 1 or over and over[1] != table:
            return None
        if (over is None or over[0]) and (len(columns) != 1 or over and over[0] not in columns):
            return None                       # a filter over one column tests that column only
        if head != "FILTER" and tests[0][3][0] is None:
            return None
        date = next((c for c in sorted(columns) if ((c, table) in self.ctx.date_keys
                                                    or self._column_type(c, table) == "date"
                                                    and _p._keyed_date(self.ctx, (c, table), self.home[0] if self.home else None))), None)
        whole = over is not None and over[0] is None or date is not None
        key = (date, table) if date is not None else _p._lookup_key(self.ctx, table)
        if key is None:
            return None
        if any(_p._bare(end) == table and str(e.get("cross_filter") or "").lower() in ("both", "bothdirections")
               for e in self.ctx.graph for end in (e.get("from_table"), e.get("to_table"))) \
                and [t[1:4] for t in tests] != [(key[0], "<=", ("MAX", key, 0))]:
            # The rows of the sales then filter the calendar too, so its last year is the last one
            # with sales. A plain running total holds the same rows either way.
            raise CompileError(f"a bound read from {table}, whose relationship filters both ways, is not compiled")
        self.used.append("engine.dax_time_running_total")
        over = tuple(sorted(str(self.ctx.renames.get((table, c), c)).lower() for c in columns))
        return _p._DateSet("bounded", key, tests=tuple((c, op, bound, kind) for _t, c, op, bound, kind in tests),
                        over=None if whole else over, selected=selected)

    def _beside_removals(self, ds: "_DateSet", removal: list) -> "_DateSet":
        """A `bounded` set that replaces the filters of some columns, with what an ALL beside it
        in the same CALCULATE takes off its table as well (`ALL('Date'), 'Date'[Year] = y`)."""
        table = ds.column[1]
        for head, gone in removal if ds.kind == "bounded" else ():
            whole = gone["all"] or table in gone["tables"]
            columns = {c for c, t in gone["columns"] if t in (table, None)}
            if not whole and not columns:
                continue
            if head == "ALLSELECTED" or gone["except"]:
                raise CompileError(f"{head} beside a filter up to a bound of the row, on the same table, "
                                   f"is not compiled")
            if ds.over is not None:
                ds = _p._DateSet("bounded", ds.column, tests=ds.tests, selected=ds.selected,
                              over=None if whole else tuple(sorted({*ds.over, *columns})))
        return ds

    def _lookup_dates(self, toks) -> "_DateSet | None":
        """The prior-period date set retail models write with a date table's own mapping
        column instead of a time-intelligence function:

            FILTER(ALL('Date'), 'Date'[Calendar Date] IN VALUES('Date'[Previous Year Same Date]))

        For the visual's row, the dates whose `Calendar Date` is one of the row's dates'
        `Previous Year Same Date` values: last year's same days, by whatever rule the date
        table encodes (a 364-day retail year, a fiscal calendar), which no fixed shift
        reproduces. ALL / REMOVEFILTERS of the date table takes every other filter on it off,
        as for any date set. Read through the relationship the measure's table reaches the
        date table on, whatever its key (a `Date Sk` integer as often as the date itself), so
        the set is mapped onto that key (`_compile_time_unit`). None for any other filter."""
        head, inner = _p._call_head(toks)
        if head != "FILTER" or self.ctx is None:
            return None
        parts = _p._split_top(inner)
        if len(parts) != 2:
            return None
        th, tin = _p._call_head(parts[0])
        if th not in ("ALL", "REMOVEFILTERS"):
            return None
        table = self._table_arg(tin)
        pred = parts[1]
        at = [i for i, (k, v) in enumerate(pred) if k == "func" and v.upper() == "IN"]
        if table is None or len(at) != 1:
            return None
        left, right = pred[:at[0]], pred[at[0] + 1:]
        vh, vin = _p._call_head(right)
        match, via = self._column_arg(left), self._column_arg(vin) if vh in (
            "VALUES", "DISTINCT", _p._EACH_DATE) else None
        if match is None or via is None or match[1] != table or via[1] != table:
            return None
        key = _p._lookup_key(self.ctx, table)
        if key is None:
            return None
        self.used.append("engine.dax_time_lookup")
        if vh == _p._EACH_DATE:
            self.used.append("engine.dax_time_lookup_each_date")
        return _p._DateSet("lookup", key, match=match[0], via=via[0], per_date=vh == _p._EACH_DATE)

    def _treatas_dates(self, toks) -> "_DateSet | None":
        """`TREATAS(SUMMARIZE(D, D[via]), D[match])` (or `VALUES(D[via])`): the dates whose
        `match` is one of the row's dates' `via` values, as the lookup (`_lookup_dates`)
        reads them, where the visual neither groups nor filters by anything that reaches D.
        TREATAS keeps D's other filters where `FILTER(ALL(D), …)` removes them; with none,
        the two are the same set. Anywhere else, None (and the declared limit)."""
        head, inner = _p._call_head(toks)
        if head != "TREATAS" or self.ctx is None or self.home is None:
            return None
        if (self.row_filter or self.window is not None or self.date_set is not None
                or self.slot_drops or self.slot_keep is not None):
            # Inside another CALCULATE, a filter on D's other columns may hold, which TREATAS
            # keeps and the lookup's ALL(D) would drop.
            return None
        parts = _p._split_top(inner)
        if len(parts) != 2:
            return None
        sh, sin = _p._call_head(_p._strip_parens(parts[0]))
        sargs = _p._split_top(sin) if sh in ("SUMMARIZE", "VALUES") else []
        via_toks = (sargs[1] if sh == "SUMMARIZE" and len(sargs) == 2 else
                    sargs[0] if sh == "VALUES" and len(sargs) == 1 else None)
        if via_toks is None:
            return None
        via, match = self._column_arg(via_toks), self._column_arg(parts[1])
        if via is None or match is None or via[1] != match[1] or (
                sh == "SUMMARIZE" and self._table_arg(sargs[0]) != match[1]):
            return None
        table = match[1]
        physical = next((t for t in self.home[0].values() if _p._bare(t) == table), table)
        narrowing = {t for _c, t, _k in self.ctx.groups if t} | {
            t for _c, t in self.ctx.filters if t}
        if any(_p._bare(t) == table for t in narrowing) or (
                narrowing and _p._filter_reaches(narrowing, physical, list(self.ctx.graph or []))):
            return None
        key = _p._lookup_key(self.ctx, table)
        if key is None:
            return None
        self.used.append("engine.dax_time_lookup_treatas")
        return _p._DateSet("lookup", key, match=match[0], via=via[0])

    def _today(self, toks) -> "_SqlDate | None":
        """`TODAY()` / `UTCTODAY()` as one argument: the current date in UTC as the dialect
        spells the current moment (the `op.relative_range` row's `now`), else None."""
        head, inner = _p._call_head(toks)
        if head not in ("TODAY", "UTCTODAY") or inner:
            return None
        row = self.rules.operator("relative_range", self.dialect)
        now = (((row or {}).get("emit") or {}).get("now") or {}).get(
            str(self.dialect or "").lower())
        if not now:
            raise CompileError(f"{head}() has no current moment for the {self.dialect} "
                               f"dialect (the op.relative_range row's `now`)")
        self.used.append("engine.dax_today")
        return _p._SqlDate(f"CAST({now} AS DATE)")

    def _balance_snapshot(self, up: str) -> str:
        """Evaluate a stock SUM on one calendar member, retaining the other dimensions."""
        end, args = _p._call_args(self.t, self.i)
        period = _p._BALANCE_PERIODS[up]
        if end is None or len(args) not in (2, 3) or (len(args) == 3 and period != "year"):
            raise CompileError(f"{up} requires a sum and date column, with an optional fiscal year end")
        head, field = _p._call_head(args[0])
        if head != "SUM" or self._column_arg(field) is None:
            raise CompileError(f"{up} is compiled for a sum of a fact column")
        year_end = _p._year_end(args[2]) if len(args) == 3 else None
        if year_end and year_end[0] == 2:
            raise CompileError(f"{up} with a February fiscal cutoff needs a leap-year policy")
        dates = self._date_column(args[1], up)
        ds = _p._DateSet("balance", dates, period=period, year_end=year_end,
                      previous=up.startswith("OPENING"))
        return self._at_period_dates(up, end, args[0], ds)

    def _period_total(self, up: str) -> str:
        """`TOTALYTD(expr, dates[, year_end])` (and QTD / MTD): `CALCULATE(expr,
        DATESYTD(dates[, year_end]))`. With a filter argument (`TOTALYTD(expr, dates, filter[,
        year_end])`) it is `CALCULATE(expr, DATESYTD(dates[, year_end]), filter)`, the filter
        read as any CALCULATE filter is."""
        start = self.i
        end, args = _p._call_args(self.t, start)
        if end is None or len(args) < 2:
            raise CompileError(f"{up} needs an expression and a date column")
        head = {"TOTALYTD": "DATESYTD", "TOTALQTD": "DATESQTD", "TOTALMTD": "DATESMTD"}[up]
        rest = args[1:]

        def is_str(toks) -> bool:
            return len(toks) == 1 and toks[0][0] == "str"
        if len(rest) > 1 and not (up == "TOTALYTD" and len(rest) == 2 and is_str(rest[1])):
            # A filter argument, then (TOTALYTD only) the year end.
            filt, year_end = rest[1], rest[2:]
            if is_str(filt) or len(year_end) > 1 or (year_end and (
                    up != "TOTALYTD" or not is_str(year_end[0]))):
                raise CompileError(f"{up} is compiled as {up}(expression, dates[, filter]"
                                   + ("[, year_end]" if up == "TOTALYTD" else "") + ")")
            dates = [("func", head), ("lparen", "(")] + rest[0]
            for ye in year_end:
                dates += [("comma", ",")] + ye
            toks = ([("func", "CALCULATE"), ("lparen", "(")] + args[0] + [("comma", ",")]
                    + dates + [("rparen", ")"), ("comma", ",")] + filt + [("rparen", ")")])
            sub = self._child(toks, row_filter=self.row_filter, inlining=self.inlining,
                              share_vars=True)
            try:
                sql = sub.parse()
            finally:
                self._absorb(sub)
                self.calc_columns |= sub.calc_columns
            self.i = end + 1
            self.used.append("engine.dax_period_total_filter")
            return sql
        inner: list = []
        for i, a in enumerate(rest):
            inner += ([("comma", ",")] if i else []) + a
        ds = self._date_set(head, inner, label=up)
        return self._at_period_dates(up, end, args[0], ds)

    def _at_period_dates(self, up, end, expression, ds) -> str:
        if self.slots is None:
            raise _p._TimeIntelligence()
        if self.window is not None:
            raise CompileError(f"{up} inside an ALL is not compiled")
        sub = self._child(expression, row_filter=self.row_filter, inlining=self.inlining,
                          share_vars=True)
        sub.date_set = _p._DateChain.then(self.date_set, [ds])
        try:
            sql = sub.parse()
        finally:
            self._absorb(sub)
        self.i = end + 1
        return f"({sql})"
