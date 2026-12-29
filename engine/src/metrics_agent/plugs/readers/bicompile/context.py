# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Atlan Pte. Ltd.
"""Evaluate DAX expressions on relations of filter and row contexts."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
import re

from metrics_agent.plugs.readers.numeric_sql import aggregate, comes_before, day as sql_day, division_in, quotient
from metrics_agent.sockets import Compiled, TRANSLATED
from .common import TOO_DEEP, CompileError
from .context_routing import _DATE_TABLES, crosses_both, dax_unit, source_words
from .context_values import SCALAR_VALUES, blank_as_lowest, direction, lookup_value, percentile, rank_window, require, scalar_value, top_rows
from .units import _date_set_range, _date_step, _kept_rows, without_booleans
from .expressions import _BALANCE_PERIODS, _DateSet, _apply, _brace_end, _emit_for, _call_args, _call_head, _split_top
from .joins import _NO_BOOLEAN, _bare, _card_ends, _edge_pairs, _expanded_tokens, _join_day, _test_pred, _typed_filter
from .parser import _Parser, _balanced, _column_ref, _table_ref, _zero, is_qualified_measure, tokenize
from .windows import exact_numbers
from .statements import _DIALECT, _ident, _legal, _measure_alias, _unique_aliases


# What `a / b` gives in Power BI where b is zero or blank, and a database can't hold. SQLite turns NaN into NULL, and holds 9e999.
_CANNOT_HOLD = {"sqlite": ("SQLite", "NaN"), "tsql": ("SQL Server", "Infinity or NaN")}


@dataclass(frozen=True)
class Filter:
    column: tuple
    sql: str
    origin: str
    relation: str = ""
    keys: tuple = ()
    dependencies: frozenset = frozenset()


@dataclass
class Frame:
    relation: str
    keys: tuple
    batches: dict = field(default_factory=dict)
    aggregates: dict = field(default_factory=dict)
    measures: dict = field(default_factory=dict)


@dataclass
class Rows:
    frame: Frame
    columns: dict
    weight: str | None = None
    extra: dict = field(default_factory=dict)
    order: tuple = ()


class Plan:
    def __init__(self, unit, model, rules, dialect):
        self.unit, self.model, self.rules, self.dialect = unit, model, rules, dialect
        self.used = ["engine.dax_filter_context"]
        self.variable_types, self.divisions = {}, {}
        self.by_zero, self.notes, self.without_value = {}, [], set()
        self.key_types = {"card": "counter"}
        self.key_compare = _emit_for(rules.operator("null_safe_eq", dialect) or {}, dialect)
        self.ctes, self.serial = [], 0
        self.taken = source_words(model)
        self.relations, self.references = {}, {}
        self.sources, self.names, self.columns, self.kinds = {}, {}, {}, {}
        self.tables = {t["name"]: t for t in model["context_tables"]}
        self.ambiguous = set()
        seen = set()
        for info in model["context_tables"]:
            if info["name"] in seen:
                self.ambiguous.add(info["name"])
            seen.add(info["name"])
        self.edges = []
        self.date_pairs = set()
        self.limited = {}
        self.calculations, self.computed, self.projections = {}, {}, {}
        self.raw_sources, self.projection_tables = {}, {}
        for t, info in self.tables.items():
            for name in (t, info.get("logical_name") or t):
                self.names[name.lower()] = t
            for c in info["columns"]:
                src = c.get("source_column") or c["name"]
                key = (t, src)
                for name in (src, c["name"]):
                    self.columns[t, name.lower()] = key
                self.kinds[key] = c.get("data_type") or ""
                if c.get("is_calculated"):
                    self.calculations[key] = c.get("formula")
        def edge_col(table, column):
            return self.columns.get((table, column.lower()), (table, column))

        for edge in model["graph"]:
            a, b = _card_ends(edge.get("cardinality"))
            many, one = edge["from_table"], edge["to_table"]
            pairs = _edge_pairs(edge)
            if a == "one":
                many, one, pairs = one, many, [(y, x) for x, y in pairs]
            regular = {a, b} == {"many", "one"} and edge.get("kind") in (None, "relationship")
            both = str(edge.get("cross_filter") or "").lower() in ("both", "bothdirections")
            if edge.get("is_active") is not False:
                if not regular:
                    forward = [(edge_col(one, y), edge_col(many, x)) for x, y in pairs] if a == b == "many" else []
                    self.limited[one, many] = forward
                if both or not regular and not (a == b == "many"):
                    # Look up the one-side key on the expanded row so orphans select the blank member.
                    self.limited[many, one] = [(edge_col(one, y) if regular else edge_col(many, x),
                                                edge_col(one, y)) for x, y in pairs] if regular or a == b == "many" else []
            if not regular:
                continue
            keys = [(edge_col(many, x), edge_col(one, y)) for x, y in pairs]
            if edge.get("date_part_only"):
                self.date_pairs.update(keys)
            self.edges.append((many, one, keys, edge.get("is_active") is not False))

    def name(self, prefix, kind=None):
        self.serial += 1
        while prefix + str(self.serial) in self.taken:
            self.serial += 1
        label = prefix + str(self.serial)
        if kind:
            self.key_types[label] = kind
        return label

    def equal(self, left, right, label=None, kind=None):
        kind = kind or self.key_types.get(label)
        if kind == "counter":
            return f"{left} = {right}"
        form = self.key_compare.get("hash_templates", {}).get(self.dialect)
        if form and kind:
            zero = {"str": "''", "date": "'1899-12-30'", "num": "0", "bool": "FALSE"}[kind]
            return form.format(left, right, zero)
        form = self.key_compare.get("template")
        require(form, f"No comparison for blank keys in {self.dialect}.")
        return form.format(left, right)

    def frame_match(self, left, right, keys):
        return " AND ".join(self.equal(f"{left}.{k}", f"{right}.{k}", k) for k in keys)

    def relation(self, sql):
        if sql in self.relations:
            return self.relations[sql]
        # Lineage follows every path to a source, including repeated reads of the same CTE.
        refs = re.findall(r"\b(?:JOIN|FROM)\s+([\w.]+)", sql, re.I)
        cost = sum(self.references.get(r, 1) for r in refs)
        require(cost <= 4096, "Filter context has too many paths to its sources")
        name = self.name("ctx")
        self.references[name] = max(1, cost)
        self.relations[sql] = name
        self.ctes.append(f"{name} AS (\n{sql}\n)")
        return name

    def table(self, name):
        table = self.names.get(str(name).lower())
        require(table and table not in self.ambiguous, f"Unknown or ambiguous table {name}")
        return table

    def col(self, table, name):
        if table is None:
            require(not any(group.get("column") == name.lower() for group in self.model.get("calc_groups", {}).values()),
                    f"Calculation group column {name}")
        key = self.columns.get((self.table(table), name.lower()))
        require(key, f"Unknown column {table}[{name}]")
        require(not self.tables[key[0]].get("calculation_group"), "Calculation group")
        return key

    def key(self, tokens):
        require(len(tokens) == 1 and tokens[0][0] in ("qualified", "quoted_qualified"),
                "The formula needs a column of the model here, and it names something else, such as a column that the formula makes itself.")
        value = tokens[0][1]
        return self.col(_table_ref(value), _column_ref(value))

    def kind(self, col):
        dtype = self.kinds.get(col, "").lower()
        if dtype.startswith(("string", "text", "varchar", "char")):
            return "str"
        if dtype.startswith(("date", "time")):
            return "date"
        if dtype.startswith("bool"):
            return "bool"
        if dtype.startswith(("int", "double", "float", "number", "decimal", "currency", "long")):
            return "num"
        raise CompileError(f"Unknown type of {col[1]}")

    def date_key(self, col, filters=()):
        if not self.kinds.get(col, "").lower().startswith("date"):
            return False
        if any(y == col for _, _, pairs, active in self.edges if active for _, y in pairs):
            return True
        table = self.tables[col[0]]
        if ("date_table_column" not in table and any(one == col[0] and active for _, one, _, active in self.edges)
                and any(f.column[0] == col[0] and f.column != col for f in filters)):
            raise CompileError(f"The model does not say whether {table.get('logical_name') or col[0]} "
                               f"is marked as a date table on {col[1]}.")
        mark = table.get("date_table_column") or ""
        return self.columns.get((col[0], mark.lower())) == col

    def replacements(self, col, ctx):
        if self.date_key(col, ctx):
            return {col, *(f.column for f in ctx if f.column[0] == col[0])}
        return {col}

    def normalized(self, col, value):
        return _Parser._text_key(value) if self.kind(col) == "str" else value

    def source(self, table):
        if table in self.sources:
            return self.sources[table]
        self.table(table)
        info = self.tables[table]
        lineage = info.get("source_lineage") or {}
        require(not lineage.get("refusal"), lineage.get("refusal"))
        require(not info.get("calculation_group")
                and not info.get("is_calculated") and table.lower() not in self.model.get("source_compared", ()),
                f"It isn't known which table of the database {table} is loaded from.")
        fixed = self.model.get("fixed", {}).get(table.lower())
        if fixed:
            from metrics_agent.plugs.readers.fixedtables import _sql_literal

            cols = [self.col(table, c)[1] for c in info["fixed_rows"]["columns"]]
            require(fixed["rows"], "Fixed table without typed rows")
            selects = ["SELECT " + ", ".join(f"{_sql_literal(v, self.dialect)} AS {_legal(c)}" for v, c in zip(row, cols))
                       for row in fixed["rows"]]
            self.raw_sources[table] = self.sources[table] = self.relation("\nUNION ALL\n".join(selects))
            return self.sources[table]
        sql = lineage.get("native_sql") or self.model["statements"].get(table)
        require(sql or lineage.get("object"), f"It isn't known which table of the database {table} is loaded from.")
        require(sql or re.fullmatch(r'[a-zA-Z_][\w$]*(?:\.[a-zA-Z_][\w$]*)*', table), "Unknown table identifier")
        source = self.relation(sql.strip().rstrip(";")) if sql else table
        self.raw_sources[table] = source
        if any(t == table for t, _ in self.calculations):
            name = self.name("src")
            self.projections[table] = (name, source)
            source = name
        self.sources[table] = source
        return source

    def value(self, col, alias):
        t, c = col
        require(col in self.kinds, f"Unknown relationship column {c}")
        if col in self.calculations and col not in self.computed:
            require(self.calculations[col], f"Missing expression for calculated column {c}")
            tokens = tokenize(self.calculations[col])
            refs = {}
            for i, (kind, token) in enumerate(tokens):
                if kind in ("col", "qualified", "quoted_qualified"):
                    ref = self.col(_table_ref(token) or t, _column_ref(token))
                    require(ref not in self.calculations, f"Calculated column dependency in {c}")
                    if ref[0] != t:
                        require(i >= 2 and tokens[i-2][1].upper() == "RELATED",
                                f"Related column without RELATED in {c}")
                    refs[ref] = None
                    if kind == "col":
                        tokens[i] = ("qualified", t + token)
                if kind == "func":
                    require(token.upper() in _SCALARS | SCALAR_VALUES | {"TRUE", "FALSE", "RELATED"}, f"Calculated column function {token}")
            needed = self.projection_tables.setdefault(t, set())
            needed.update(table for table, _ in refs)
            aliases, _ = self.expanded(t, needed=needed, physical=True)
            for ref in refs:
                require(ref[0] in aliases, f"No active relationship for calculated column {c}")
                refs[ref] = self.value(ref, aliases[ref[0]])
            self.computed[col] = Scalar(self, Frame("", ()), [], [refs]).read(tokens)
        native = (self.tables[t].get("source_lineage") or {}).get("native_sql")
        return f"{alias}.{_ident(c) if native and col not in self.calculations else _legal(c)}"

    def join_keys(self, pairs, many, one):
        terms = []
        for x, y in pairs:
            val = self.normalized(x, self.value(x, many))
            if (x, y) in self.date_pairs:
                val = _join_day(val, self.dialect)
            terms.append(val + " = " + self.normalized(y, self.value(y, one)))
        return " AND ".join(terms)

    def expanded(self, table, blank=False, needed=None, physical=False):
        aliases, joins = {table: "t"}, []
        reachable = set(needed or ())
        if needed is not None:
            while True:
                parents = {m for m, o, _, active in self.edges if active and o in reachable}
                if parents <= reachable:
                    break
                reachable.update(parents)
        def visit(t):
            for many, one, pairs, active in self.edges:
                if many != t or not active or needed is not None and one not in reachable:
                    continue
                require(one not in aliases, "Ambiguous relationship path")
                aliases[one] = f"d{list(self.tables).index(one)}" if physical else f"d{len(aliases)}"
                on = self.join_keys(pairs, aliases[t], aliases[one])
                source = self.source(one)
                joins.append(f"LEFT JOIN {self.raw_sources[one] if physical else source} {aliases[one]} ON {on}")
                visit(one)
        visit(table)
        source = self.source(table)
        if physical:
            source = self.raw_sources[table]
        if blank:
            tests = []
            def missing(t, path):
                require(t not in path, "Cycle in blank members")
                for many, one, pairs, _ in self.edges:
                    if one != t:
                        continue
                    on = self.join_keys(pairs, "m", "d")
                    tests.append(f"EXISTS (SELECT 1 FROM {self.source(many)} m LEFT JOIN {self.source(t)} d"
                                 f" ON {on} WHERE {self.value(pairs[0][1], 'd')} IS NULL)")
                    missing(many, path | {t})
            missing(table, set())
            if tests:
                source = self.relation(f"SELECT * FROM {source}\nUNION ALL\nSELECT d.* FROM (SELECT 1 AS n) b "
                                       + f"LEFT JOIN {source} d ON 1 = 0 WHERE " + " OR ".join(tests))
        return aliases, " ".join([f"{source} t", *joins])

    def propagated(self, table, filters):
        if not filters or not self.limited:
            return []
        paths = [(o, m, None) for m, o, _, active in self.edges if active]
        paths.extend((a, b, (a, b)) for a, b in self.limited)
        needed = {}
        def visit(t, origin, seen, crossings):
            if t == table:
                require(len(crossings) <= 1, f"Several nonregular relationships filter {table}")
                if crossings:
                    needed.setdefault(crossings[0], set()).add(origin)
                return
            for near, far, edge in paths:
                if near == t and far not in seen:
                    visit(far, origin, seen | {far}, crossings + ([edge] if edge else []))
        for origin in {f.column[0] for f in filters}:
            visit(origin, origin, {origin}, [])
        added = []
        for edge, origins in needed.items():
            pairs = self.limited[edge]
            require(len(pairs) == 1, f"Nonregular relationship from {edge[0]} to {edge[1]}")
            source_key, target_key = pairs[0]
            upstream = [f for f in filters if f.column[0] in origins]
            aliases, src, binds, sets = self.scan(edge[0], upstream, False, [source_key], propagate=False)
            key = self.normalized(source_key, self.value(source_key, aliases[source_key[0]]))
            source, keys = self.grouped(src, [*binds, (key, "")], sets, [])
            member = self.name("member", self.kind(target_key))
            fields = [f"a.k{len(binds)} AS {member}"]
            frame_keys = {}
            same = []
            for expr, label in keys:
                if not label:
                    continue
                if label in frame_keys:
                    same.append(self.equal(expr, frame_keys[label], label))
                else:
                    frame_keys[label] = expr
                    fields.append(f"{expr} AS {label}")
            rel = self.relation(f"SELECT DISTINCT {', '.join(fields)} FROM {source}" +
                                (" WHERE " + " AND ".join(same) if same else ""))
            added.append(Filter(target_key, member, "rows", rel, tuple(frame_keys)))
        return added

    def scan(self, table, filters, blank, columns=(), propagate=True):
        if propagate:
            filters = [*filters, *self.propagated(table, filters)]
        origins = {f.column[0] for f in filters}
        aliases, source = self.expanded(table, blank, origins | {c[0] for c in columns})
        binds, preds, sets = [], [], {}
        for f in filters:
            if f.column[0] not in aliases or f.origin == "visual member":
                continue
            raw = self.value(f.column, aliases[f.column[0]])
            if f.origin == "rows":
                parts = sets.setdefault((f.relation, f.keys), [])
                parts.append((self.normalized(f.column, raw), f.sql))
            elif f.origin in ("group", "row"):
                binds.append((self.normalized(f.column, raw), f.sql))
            else:
                preds.append(f.sql.replace("@column", raw))
        return aliases, source + (" WHERE " + " AND ".join(f"({p})" for p in preds) if preds else ""), binds, sets

    def restrict_groups(self, grouped, binds, sets):
        joins, result = [], [(f"a.k{i}", k) for i, (_, k) in enumerate(binds)]
        for (rel, keys), parts in sets.items():
            cols = list(dict.fromkeys([*keys, *(v for _, v in parts)]))
            sel = self.relation(f"SELECT DISTINCT {', '.join(cols)} FROM {rel}")
            on = [self.equal(f"a.s{j}", f"{sel}.{v}", v) for j, v in parts]
            joins.append(f"JOIN {sel} ON " + " AND ".join(on))
            result.extend((f"{sel}.{k}", k) for k in keys)
        return f"{grouped} a " + " ".join(joins), result

    @staticmethod
    def set_keys(sets):
        expressions, placed = [], {}
        for rel, parts in sets.items():
            placed[rel] = []
            for expr, v in parts:
                if expr not in expressions:
                    expressions.append(expr)
                placed[rel].append((expressions.index(expr), v))
        return expressions, placed

    def grouped(self, source, binds, sets, values):
        exprs, placed = self.set_keys(sets)
        keys = [f"{k} AS k{i}" for i, (k, _) in enumerate(binds)]
        keys.extend(f"{e} AS s{i}" for i, e in enumerate(exprs))
        group = list(dict.fromkeys([*(k for k, _ in binds), *exprs]))
        partial = self.relation(f"SELECT {', '.join(keys + values)} FROM {source}"
                                + (" GROUP BY " + ", ".join(group) if group else ""))
        return self.restrict_groups(partial, binds, placed)

    def collect(self, frame, source, binds, expr):
        key = (source, tuple(binds))
        if (key, expr) not in frame.aggregates:
            label = self.name("v")
            frame.batches.setdefault(key, {})[expr] = label
            self.divisions[label] = division_in(expr, self.divisions)
            frame.aggregates[key, expr] = label
        return frame.aggregates[key, expr]

    def flush(self, frame):
        if not frame.batches:
            return
        select, joins = ["f.*"], []
        for i, ((source, binds), values) in enumerate(frame.batches.items()):
            keys = [f"{k} AS k{i}" for i, (k, _) in enumerate(binds)]
            cols = keys + [f"{expr} AS a{j}" for j, expr in enumerate(values)]
            group = " GROUP BY " + ", ".join(dict.fromkeys(k for k, _ in binds)) if binds else ""
            grouped = self.relation(f"SELECT {', '.join(cols)} FROM {source}{group}")
            alias = f"r{i}"
            joins.append(self.lookup(grouped, binds, alias=alias))
            select.extend(f"{alias}.a{j} AS {v}" for j, v in enumerate(values.values()))
        frame.relation = self.relation(f"SELECT {', '.join(select)} FROM {frame.relation} f\n" + "\n".join(joins))
        frame.batches.clear()

    def lookup(self, grouped, binds, inner=False, alias=None):
        relation = f"{grouped} {alias}" if alias else grouped
        if not binds:
            return f"CROSS JOIN {relation}"
        on = " AND ".join(self.equal(f"{alias or grouped}.k{i}", f"f.{v}", v) for i, (_, v) in enumerate(binds))
        return ("JOIN " if inner else "LEFT JOIN ") + relation + " ON " + on

    def members(self, frame, table, cols, filters, blank, duplicates=False):
        aliases, source, binds, sets = self.scan(table, filters, blank, cols)
        keys = [f"{k} AS k{i}" for i, (k, _) in enumerate(binds)]
        groups = [k for k, _ in binds]
        labels = {}
        for col in cols:
            require(col[0] in aliases, "Grouping column outside the expanded table")
            expr = self.value(col, aliases[col[0]])
            groups.append(self.normalized(col, expr))
            label = labels[col] = self.name("c", self.kind(col))
            keys.append(f"MIN(RTRIM({expr})) AS {label}" if self.kind(col) == "str" else f"{expr} AS {label}")
        weight = self.name("w") if duplicates else None
        if weight:
            keys.append(f"COUNT(*) AS {weight}")
        exprs, placed = self.set_keys(sets)
        keys.extend(f"{e} AS s{i}" for i, e in enumerate(exprs))
        grouped = self.relation(f"SELECT {', '.join(keys)} FROM {source} GROUP BY " + ", ".join(dict.fromkeys(groups + exprs)))
        if sets:
            source, binds = self.restrict_groups(grouped, binds, placed)
            keys = [f"{k} AS k{i}" for i, (k, _) in enumerate(binds)]
            groups = [k for k, _ in binds]
            for col, label in labels.items():
                expr = f"a.{label}"
                groups.append(self.normalized(col, expr))
                keys.append(f"MIN(RTRIM({expr})) AS {label}" if self.kind(col) == "str" else f"{expr} AS {label}")
            if weight:
                keys.append(f"SUM(a.{weight}) AS {weight}")
            grouped = self.relation(f"SELECT {', '.join(keys)} FROM {source} GROUP BY " + ", ".join(dict.fromkeys(groups)))
        self.flush(frame)
        fields = [*labels.values(), *([weight] if weight else [])]
        rel = self.relation("SELECT f.*, " + ", ".join(f"{grouped}.{k}" for k in fields)
                            + f" FROM {frame.relation} f " + self.lookup(grouped, binds, True))
        return Rows(Frame(rel, (*frame.keys, *labels.values())), labels, weight)

    def binds(self, frame, labels, origin):
        out = []
        for col, label in labels.items():
            key = self.normalized(col, label)
            if key != label:
                alias = self.name("k", self.kind(col))
                self.flush(frame)
                frame.relation = self.relation(f"SELECT f.*, {key} AS {alias} FROM {frame.relation} f")
                key = alias
            out.append(Filter(col, key, origin))
        return out

    def projected(self, table, columns):
        if not columns:
            return []
        filters = self.page[table]
        aliases, source, _, _ = self.scan(table, filters, True)
        labels = {col: self.name("p", self.kind(col)) for col in columns}
        fields = [self.normalized(col, self.value(col, aliases[table])) + f" AS {label}"
                  for col, label in labels.items()]
        rel = self.relation(f"SELECT DISTINCT {', '.join(fields)} FROM {source}")
        return [Filter(col, label, "rows", rel) for col, label in labels.items()]

    def remove(self, filters, columns):
        if self.model.get("value_filter_behavior") == "independent":
            for table, picked in self.page.items():
                choices = {f.column for f in picked}
                if choices & columns and choices - columns:
                    raise CompileError(f"The page has independent selections on {self.tables[table].get('logical_name') or table}. "
                                       "The formula changes only some of them, so the remaining rows are uncertain.")
        remaining = [f for f in filters if f.column not in columns]
        for table in dict.fromkeys(f.column[0] for f in filters if f.origin == "external" and f.column in columns):
            retained = [f for f in remaining if f.column[0] == table and f.origin in ("external", "visual member")]
            if retained:
                remaining = [f for f in remaining if f not in retained]
                remaining.extend(self.projected(table, list(dict.fromkeys(f.column for f in retained))))
        return remaining

    def check_selection(self, table):
        paths = {(one, many) for many, one, _, active in self.edges if active} | set(self.limited)
        if crosses_both(paths, self.page, table):
            raise CompileError("ALLSELECTED cannot determine the selection because a page filter "
                               "reaches this table through a relationship that filters in both directions.")

    def selected(self, columns):
        restored = []
        for table, page in self.page.items():
            picked = {f.column for f in page}
            restored.extend(self.projected(table, [c for c in self.groups if c in columns and c in picked]))
        return restored

    def run(self, visual_groups=None):
        unit = self.unit
        for field in ("top_n", "sort", "member_labels", "unresolved_reason"):
            require(not unit.get(field), f"Visual {field} needs its own rule")
        filters = []
        for f in [*(unit.get("filters") or []), *(unit.get("disconnected_filters") or [])]:
            require(f.get("stage") == "dimension" and not f.get("negated"), "Visual filter stage or negation")
            col = self.col(f.get("table"), f["column"])
            f = _typed_filter(f, self.kinds[col])
            pred, why = _test_pred("@column", f["op"], f.get("value"), f, self.rules, self.dialect, Compiled(),
                                   self.kind(col) == "str", force=True)
            if f["op"] == "in" and f.get("value") == []:
                pred = "FALSE"
            require(pred, why or f"Visual filter {f['op']}")
            filters.append(Filter(col, pred, "external"))
        names, tables = unit.get("group_by") or [], unit.get("group_by_tables") or []
        require(len(names) == len(tables) and len(set(names)) == len(names), "Ambiguous visual grouping")
        groups = [self.col(t, c) for t, c in zip(tables, names)]
        self.groups = groups if visual_groups is None else visual_groups
        self.page = {t: [f for f in filters if f.column[0] == t] for t in {f.column[0] for f in filters}}
        if any(c in self.calculations for c in groups) and self.page:
            paths = {(one, many) for many, one, _, active in self.edges if active} | set(self.limited)
            for col in groups:
                if col in self.calculations and crosses_both(paths, self.page, col[0]):
                    raise CompileError("The page filters this calculated group through a two-way "
                                       "relationship. Its visible groups cannot be determined.")
        frame = Frame(self.relation("SELECT 1 AS card"), ("card",))
        labels = self.labels = {}
        for table in dict.fromkeys(t for t, _ in groups):
            rows = self.members(frame, table, [c for c in groups if c[0] == table],
                                [f for f in filters if f.column[0] == table], True)
            labels.update(rows.columns)
            frame = rows.frame
        filters += [Filter(c, "", "visual member") for c in groups if c[0] in self.page
                    and all(f.column != c for f in self.page[c[0]])]
        filters += self.binds(frame, labels, "group")
        unique = _unique_aliases(unit)
        values, listed = {}, {}     # listed: when a measure divides by zero. Power BI lists that row too.
        branches = []
        root = frame.relation
        for i, m in enumerate(unit["measures"]):
            p = Scalar(self, frame, filters, [])
            p.by_zero = []
            sql = p.read(tokenize(m["formula"]))
            name = unique.get(m["name"], _measure_alias(m["name"]))
            if p.by_zero:
                listed[name] = " OR ".join(dict.fromkeys(p.by_zero))
                sql = f"CASE WHEN {listed[name]} THEN NULL ELSE {sql} END"
                self.without_value.add(m["name"])
                database, value = _CANNOT_HOLD[self.dialect]
                self.notes.append(f"Power BI shows {value} for {m['name']!r} where it divides {'0 by 0' if value == 'NaN' else 'by zero'} or by a blank. "
                                  f"{database} can't hold that, so there is no value there.")
            require(name.lower() not in {g.lower() for g in names}, "Duplicate output name")
            values[name] = sql
            if frame.relation != root and i + 1 < len(unit["measures"]):
                self.flush(frame)
                branches.append((frame.relation, values))
                frame, values = Frame(root, frame.keys), {}
        self.flush(frame)
        if branches:
            branches.append((frame.relation, values))
            values, sources = {}, []
            for i, (relation, expressions) in enumerate(branches):
                cols = list(frame.keys)
                for name, expression in expressions.items():
                    label = self.name("v")
                    cols.append(f"{expression} AS {label}")
                    values[name] = f"b{i}.{label}"
                    if name in listed:
                        flag = self.name("v")
                        cols.append(f"CASE WHEN {listed[name]} THEN 1 ELSE 0 END AS {flag}")
                        listed[name] = f"b{i}.{flag} = 1"
                leaf = self.relation(f"SELECT {', '.join(cols)} FROM {relation}")
                if i:
                    on = self.frame_match("b0", f"b{i}", frame.keys)
                    sources.append(f"JOIN {leaf} b{i} ON {on}")
                else:
                    sources.append(f"{leaf} b0")
            labels = {key: "b0." + label for key, label in labels.items()}
            frame.relation = "\n".join(sources)
        select = [f"{labels[k]} AS {_legal(n)}" for k, n in zip(groups, names)]
        select += [f"{sql} AS {_legal(n)}" for n, sql in values.items()]
        result = f"SELECT {', '.join(select)} FROM {frame.relation}"
        if groups and unit.get("blank_rows") == "hidden":
            result += " WHERE " + " OR ".join([*(f"({sql}) IS NOT NULL" for sql in values.values()), *listed.values()])
        projections = []
        for table, (name, _) in self.projections.items():
            cols = ["t.*", *(f"{v} AS {_legal(c)}" for (t, c), v in self.computed.items() if t == table)]
            _, source = self.expanded(table, needed=self.projection_tables.get(table, set()), physical=True)
            projections.append(f"{name} AS (SELECT {', '.join(cols)} FROM {source})")
        raw = set(self.raw_sources.values())
        inputs = [cte for cte in self.ctes if cte.split(" ", 1)[0] in raw]
        steps = [cte for cte in self.ctes if cte.split(" ", 1)[0] not in raw]
        definitions = {cte.split(" ", 1)[0]: cte for cte in [*inputs, *projections, *steps]}
        needed = set()
        pending = re.findall(r"\b(?:ctx|src)\d+\b", result)
        while pending:
            name = pending.pop()
            if name in definitions and name not in needed:
                needed.add(name)
                pending.extend(re.findall(r"\b(?:ctx|src)\d+\b", definitions[name]))
        return "WITH " + ",\n".join(cte for name, cte in definitions.items() if name in needed) + "\n" + result


_AGGS = {"SUM": "SUM", "MIN": "MIN", "MAX": "MAX", "AVERAGE": "AVG", "COUNT": "COUNT", "COUNTA": "COUNT",
         "STDEV.S": "STDDEV_SAMP", "STDEV.P": "STDDEV_POP", "VAR.S": "VAR_SAMP", "VAR.P": "VAR_POP"}
_ITERATOR_STATS = {"STDEVX.S": "STDDEV_SAMP", "STDEVX.P": "STDDEV_POP", "VARX.S": "VAR_SAMP", "VARX.P": "VAR_POP",
                   "PRODUCTX": "PRODUCT", "GEOMEANX": "GEOMEAN"}
_SCALARS = {"TRUNC", "LN", "LOG", "LOG10", "CONTAINSSTRING", "IFERROR", "ISERROR", "ERROR", "ABS", "COALESCE", "IF", "DIVIDE", "ISBLANK", "BLANK", "ROUND", "ROUNDUP", "ROUNDDOWN",
            "AND", "OR", "NOT", "SWITCH", "DATE", "YEAR", "MONTH", "DAY", "SQRT", "POWER", "SIGN", "QUARTER", "EOMONTH", "EDATE", "DATEDIFF", "WEEKDAY"}


class Scalar(_Parser):
    def __init__(self, plan, frame, filters, rows, variables=None, stack=()):
        super().__init__([], plan.rules, "dax", "", plan.dialect)
        self.plan, self.frame, self.filters, self.rows = plan, frame, filters, rows
        self.variables, self.stack = variables or {}, stack
        self.number_types, self.divisions = {}, plan.divisions
        # When a division that this value reaches gives what the database can't hold. None where a missing value would change other numbers.
        self.by_zero, self.parts, self.placed = None, [], []

    def divides_by_zero(self, conditions, guard=None):
        if conditions:
            database, value = _CANNOT_HOLD[self.dialect]
            require(self.by_zero is not None, f"A division in a filter or a list can give {value} in Power BI. {database} can't hold that, and leaving it out would "
                                              "change the other numbers.")
            self.by_zero.extend(f"(({guard}) AND {c})" if guard else c for c in conditions)

    def may_be_infinite(self, value):
        return self.dialect == "sqlite" and "Infinity" in division_in(value, self.divisions)

    def rows_divide_by_zero(self, conditions, source, binds, value=None):
        """One row without a value leaves its whole group without one. `value`: what is added up, where Infinity can meet minus Infinity."""
        if conditions:
            flag = f"MAX(CASE WHEN {' OR '.join(dict.fromkeys(conditions))} THEN 1 ELSE 0 END)"
            if value and self.may_be_infinite(value):
                flag = f"CASE WHEN SUM({value}) IS NULL AND COUNT({value}) > 0 THEN 1 ELSE {flag} END"
            self.divides_by_zero([f"{self.plan.collect(self.frame, source, binds, flag)} = 1"])

    def sub(self, **kw):
        return Scalar(self.plan, kw.get("frame", self.frame), kw.get("filters", self.filters),
                      kw.get("rows", self.rows), kw.get("variables", self.variables), kw.get("stack", self.stack))

    def read(self, tokens):
        self.t, self.i = tokens, 0
        sql = self.expr()
        require(self.i == len(self.t), "Unconsumed DAX expression")
        self.plan.used.extend(self.used)
        return sql

    def expr(self):
        if not self._kw("VAR"):
            return self._dax_binary(0)
        require(self.error_conds is None, "The errors in a variable cannot be checked for each branch.")
        variables = dict(self.variables)
        self.plan.flush(self.frame)
        root, checkpoints = self.frame.relation, {}
        while self._kw("VAR"):
            self.take()
            name = self.expect("func")
            require(self.take() == ("op", "="), "Expected a variable definition")
            self.variables = variables
            depth, stop = 0, self.i
            while stop < len(self.t):
                k, v = self.t[stop]
                if not depth and k == "func" and v.upper() in ("VAR", "RETURN"):
                    break
                depth += int(k == "lparen") - int(k == "rparen")
                stop += 1
            tokens = self.t[self.i:stop]
            if self.is_table(tokens) or self.is_model_table(tokens):
                variables[name.lower()] = (self.table_rows(tokens), self.frame.keys)
                self.i = stop
                continue
            reads = {v.lower() for k, v in tokens if k == "func"}
            start = next((rel for n, rel in reversed(checkpoints.items()) if n in reads), root)
            frame = self.frame if start == self.frame.relation else Frame(start, self.frame.keys)
            parser = self.sub(frame=frame, variables=variables)
            parser.by_zero = []
            value = parser.read(tokens)
            self.i = stop
            self.plan.flush(frame)
            alias, kind = self.plan.name("v"), parser._blank_kind(value)
            as_number = kind == "bool" and self.dialect in _NO_BOOLEAN
            if as_number:
                value = f"CASE WHEN {value} THEN 1 WHEN NOT ({value}) THEN 0 END"
            made, taken = f"{value} AS {alias}", f"d.{alias}"
            if parser.by_zero:
                flag = self.plan.name("v")
                made += f", CASE WHEN {' OR '.join(dict.fromkeys(parser.by_zero))} THEN 1 ELSE 0 END AS {flag}"
                taken += f", d.{flag}"
                self.plan.by_zero[alias] = [f"{flag} = 1"]
            if frame is self.frame or frame.relation == start:
                self.frame.relation = self.plan.relation(f"SELECT f.*, {made} FROM {self.frame.relation} f")
            else:
                # A variable only needs the frame up to the last variable its definition reads.
                keys = ", ".join(frame.keys)
                defined = self.plan.relation(f"SELECT {keys}, {made} FROM {frame.relation}")
                on = self.plan.frame_match("f", "d", frame.keys)
                self.frame.relation = self.plan.relation(f"SELECT f.*, {taken} FROM {self.frame.relation} f JOIN {defined} d ON {on}")
            variables[name.lower()] = (f"({alias} = 1)" if as_number else alias, kind)
            if parser.by_zero:
                self.plan.by_zero[variables[name.lower()][0]] = self.plan.by_zero[alias]
            self.plan.variable_types[alias] = parser._row_number_type(value)
            self.plan.divisions[alias] = division_in(value, self.plan.divisions)
            checkpoints[name.lower()] = self.frame.relation
        self._expect_kw("RETURN")
        return self.expr()

    def typed(self, value, kind):
        if kind:
            self.kinds[value] = kind
            bare = value
            while bare.startswith("(") and bare.endswith(")") and _balanced(bare[1:-1]):     # `_blank_kind` looks under all of them
                bare = bare[1:-1].strip()
                self.kinds[bare] = kind
        return value

    def _dax_unary(self):
        signed = self.peek() == ("op", "-")
        sql = super()._dax_unary()
        return self.typed(sql, "num") if signed else sql

    def _row_number_type(self, sql):
        return self.number_types.get(sql) or self.plan.variable_types.get(sql) or super()._row_number_type(sql)

    def _dax_sum(self, terms):
        value = super()._dax_sum(terms)
        if sum(self.may_be_infinite(v) for _, v in terms) > 1:
            self.divides_by_zero([f"(({value}) IS NULL AND ({' OR '.join(f'{v} IS NOT NULL' for _, v in terms)}))"])
        if all(self._row_number_type(v) in ("int64", "integer") for _, v in terms):
            self.number_types[value] = "int64"
        return self.typed(value, self._blank_kind(value) if any(self._is_date(v) for _, v in terms) else "num")

    @staticmethod
    def constant_flag(value):
        flag = value.strip("() ").upper()
        return {"TRUE": True, "FALSE": False}.get(flag)

    def _dax_op(self, op, a, b):
        if op in ("&&", "||"):
            left, right = self.constant_flag(a), self.constant_flag(b)
            if left is not None and right is not None:
                return self.typed(str((left and right) if op == "&&" else (left or right)).upper(), "bool")
        if self.rows and op in ("*", "/"):
            fixed = self._currency_row_op(op, a, b)
            if fixed is not None:
                self.currency_results.add(fixed)
                self.used.append("engine.dax_currency_arithmetic")
                return self.typed(fixed, "num")
        if op == "/" and self.dialect in _CANNOT_HOLD and not (self._literal_kind(b) == "num" and self._nonzero(b)):
            a, b = self._number_operand(a), self._number_operand(b)
            zero = f"({a} IS NOT NULL AND COALESCE({b}, 0) = 0)"
            value = quotient(a, f"NULLIF({b}, 0)", self.dialect)
            if self.error_conds is not None:
                self.error_conds.append(zero)
            elif self.dialect == "sqlite":
                self.divides_by_zero([f"({a} = 0 AND COALESCE({b}, 0) = 0)"])
                value = f"(CASE WHEN {zero} THEN CASE WHEN {a} > 0 THEN 9e999 WHEN {a} < 0 THEN -9e999 END ELSE {value} END)"
            else:
                self.divides_by_zero([zero])
        else:
            value = super()._dax_op(op, a, b)
        if op in ("*", "/", "^", "&") and (self.may_be_infinite(a) or self.may_be_infinite(b)) and not (op != "&" and self._literal_kind(b) == "num" and self._nonzero(b)):
            # Infinity times 0 is NaN, and as a text it isn't written as Power BI writes it.
            self.divides_by_zero([f"(ABS({a}) = 9e999 OR ABS({b}) = 9e999)" if op == "&" else f"({a} IS NOT NULL AND {b} IS NOT NULL AND ({value}) IS NULL)"])
        return self.typed(value, "num" if op in ("*", "/", "^") else "str" if op == "&" else "bool")

    def _switch(self):
        held, self.parts = self.parts, []
        sql = super()._switch()
        (first, by_zero), *rest = self.parts
        self.parts = held
        self.typed(sql, next((kind for value, _ in [*rest[1::2], *rest[len(rest) // 2 * 2:]] if (kind := self._blank_kind(value))), None))
        self.divides_by_zero(by_zero)
        if any(by_zero for _, by_zero in rest):
            # A condition counts where none before it is met, and a result where its own is the first.
            tests = [t if first.upper() == "TRUE" else f"{first} IS NULL" if t == "NULL" else f"{first} = {t}" for t, _ in rest[:len(rest) // 2 * 2:2]]
            for i, (_, by_zero) in enumerate(rest):
                before = " ".join(f"WHEN {t} THEN {n}" for n, t in enumerate(tests[:(i + 1) // 2], 1))
                self.divides_by_zero(by_zero, before and f"CASE {before} ELSE 0 END = {(i + 1) // 2 * (i % 2)}")
        return sql

    def _switch_part(self):
        held, self.by_zero = self.by_zero, []
        value = self.expr()
        self.parts.append((value, self.by_zero))
        self.by_zero = held
        return value

    def transition(self):
        ctx = self.filters[:]
        for row in self.rows:
            binds = self.plan.binds(self.frame, {c: v for c, v in row.items() if c[0]}, "row")
            dates = {col[0] for col in row if col[0] and self.plan.date_key(col)}
            ctx = self.plan.remove(ctx, set(row) | {f.column for f in ctx if f.column[0] in dates}) + binds
        return ctx

    def _atom(self):
        k, v = self.peek()
        if self._kw("VAR"):
            return self.expr()
        if k == "func" and v.lower() == "dt" and self.t[self.i+1:self.i+2] and self.t[self.i+1][0] == "str":
            self.take()
            literal = self.take()[1]
            require(re.fullmatch(r'"\d{4}-\d{2}-\d{2}"', literal), "Expected an ISO date literal")
            try:
                day = date.fromisoformat(literal[1:-1])
            except ValueError as error:
                raise CompileError("Invalid ISO date literal") from error
            return self.typed(sql_day(day.isoformat(), self.dialect), "date")
        if (k == "col" and _column_ref(v).lower() in self.plan.model["measures"]
                or is_qualified_measure(k, v, self.plan.model.get("qualified_measures", ()))):
            self.take()
            name = _column_ref(v).lower()
            require(name not in self.stack and name not in self.plan.model["row_formulas"], f"Recursive or row formula [{name}]")
            ctx = self.transition()
            key = (name, tuple(ctx), tuple(on for _, _, _, on in self.plan.edges), frozenset(self.plan.limited))
            if self.error_conds is not None:
                sub = self.sub(filters=ctx, rows=[], variables={}, stack=(*self.stack, name))
                sub.error_conds = self.error_conds
                value = sub.read(tokenize(self.plan.model["measures"][name]))
                return self.typed(f"({value})", sub._blank_kind(value))
            if key not in self.frame.measures:
                sub = self.sub(filters=ctx, rows=[], variables={}, stack=(*self.stack, name))
                sub.by_zero = []
                value = sub.read(tokenize(self.plan.model["measures"][name]))
                wrapped = f"({value})"
                self.plan.variable_types[wrapped] = sub._row_number_type(value)
                self.frame.measures[key] = (wrapped, sub._blank_kind(value), sub.by_zero)
            value, kind, by_zero = self.frame.measures[key]
            self.divides_by_zero(by_zero)
            return self.typed(value, kind)
        if k in ("qualified", "quoted_qualified"):
            col = self.plan.key([self.take()])
            for row in reversed(self.rows):
                if col in row:
                    self.number_types[row[col]] = self.plan.kinds[col].lower()
                    return self.typed(row[col], self.plan.kind(col))
            raise CompileError(f"No current row for {v}")
        if k == "col":
            for row in reversed(self.rows):
                extra = (None, _column_ref(v).lower())
                if extra in row:
                    self.take()
                    return self.typed(*row[extra])
            raise CompileError(f"Unknown measure {v}")
        if k == "func" and v.lower() in self.variables:
            self.take()
            ref, kind = self.variables[v.lower()]
            require(not isinstance(ref, Rows), f"Table variable {v} used as a scalar")
            self.divides_by_zero(self.plan.by_zero.get(ref))
            return self.typed(ref, kind)
        return super()._atom()

    def _dax_binary(self, level):
        value = super()._dax_binary(level)
        if level >= len(self._DAX_LEVELS) or "=" not in self._DAX_LEVELS[level] or not self._kw("IN"):
            return value
        self.take()
        start = self.i
        if self.peek() == ("brace", "{"):
            end = _brace_end(self.t, start)
            require(end is not None, "Unclosed IN list")
            self.i = end + 1
            tests = []
            for arg in _split_top(self.t[start + 1:end]):
                p = self.sub()
                member = p.read(arg)
                tests.append(self.same_member(value, self._blank_kind(value), member, p._blank_kind(member)))
            return self.typed("(" + " OR ".join(tests or ["FALSE"]) + ")", "bool")
        self.take()
        if self.peek()[0] == "lparen":
            end, _ = _call_args(self.t, self.i)
            require(end is not None, "Unclosed IN table")
            self.i = end + 1
        rows = self.table_rows(self.t[start:self.i])
        fields = self.fields(rows)
        require(len(fields) == 1, "IN needs one column")
        member, kind = fields[0]
        return self.contains(rows, self.same_member(value, self._blank_kind(value), member, kind))

    def fields(self, rows):
        fields = dict((label, self.plan.kind(col)) for col, label in rows.columns.items())
        fields.update(rows.extra.values())
        return [(label, fields[label]) for label in dict.fromkeys((*rows.order, *fields))]

    def same_member(self, a, ka, b, kb):
        if a != "NULL" and b != "NULL":
            require(ka and kb, "Unknown type in membership test")
            if ka != kb:
                return "FALSE"
        if ka == "str" or kb == "str":
            a, b = self._text_key(a), self._text_key(b)
        return self.plan.equal(a, b, kind=ka or kb)

    def contains(self, rows, predicate):
        expr = f"MAX(CASE WHEN {predicate} THEN 1 ELSE 0 END)"
        found = self.plan.collect(self.frame, rows.frame.relation, [(k,k) for k in self.frame.keys], expr)
        return self.typed(f"(COALESCE({found}, 0) = 1)", "bool")

    def table_name(self, tokens):
        require(len(tokens) == 1 and tokens[0][0] in ("func", "str"), "The formula needs a table of the model here, and it names something else.")
        return self.plan.table(tokens[0][1].strip("'").replace("''", "'"))

    def is_model_table(self, tokens):
        return (len(tokens) == 1 and tokens[0][0] in ("func", "str")
                and tokens[0][1].strip("'").lower() in self.plan.names and tokens[0][1].lower() not in self.variables)

    def is_table(self, tokens):
        head, _ = _call_head(tokens)
        if tokens[:1] == [("brace", "{")] or head in ("RELATEDTABLE", "FIRSTNONBLANK", "LASTNONBLANK"):
            return True
        if head in _DATE_TABLES or head in ("FILTER", "VALUES", "DISTINCT", "SUMMARIZE", "ALL", "ALLSELECTED", "ALLNOBLANKROW",
                    "TOPN", "ADDCOLUMNS", "SELECTCOLUMNS", "CALCULATETABLE", "EXCEPT", "INTERSECT", "UNION",
                    "CROSSJOIN", "TREATAS", "GENERATESERIES", "DATESINPERIOD", "DATESBETWEEN"):
            return True
        return len(tokens) == 1 and isinstance(self.variables.get(tokens[0][1].lower(), (None,))[0], Rows)

    def row_scalar(self, rows, tokens, by_zero=None):
        child = self.sub(frame=rows.frame, rows=[*self.rows, {**rows.columns, **rows.extra}])
        child.by_zero = by_zero
        value = child.read(tokens)
        self.plan.flush(rows.frame)
        return value, child._blank_kind(value)

    def _date_column(self, tokens, head):
        col = self.plan.key(tokens)
        require(self.plan.kind(col) == "date", f"{head} requires a date column")
        return col[1].lower(), _bare(col[0])

    def date_rows(self, head, inner, ds=None):
        args = _split_top(inner)
        col = self.plan.key(args[0])
        table = col[0]
        self._date_column(args[0], head)
        math = ((self.rules.function("dax", "DATESYTD", "") or {}).get("emit") or {}).get("date_math", {}).get(self.dialect)
        require(math, f"{head} has no date arithmetic on {self.dialect}")

        def fmt(name, *values):
            return math[name].format(*values)

        if head in ("DATESINPERIOD", "DATESBETWEEN"):
            if head == "DATESINPERIOD":
                require(len(args) == 4 and len(args[3]) == 1, head)
                n = self._number_arg(args[2])
                unit = args[3][0][1].lower()
                require(unit in ("day", "month", "quarter", "year"), head)
                anchor = self.sub().read(args[1])
                ds = _DateSet("in_period", col, part="day" if unit == "day" else "month",
                              n=n * {"quarter": 3, "year": 12}.get(unit, 1))
                lo, hi = (v.replace("c.hi", anchor) for v in _date_set_range(ds, fmt))
            else:
                require(len(args) == 3, head)
                lo, hi = (self.sub().read(a) for a in args[1:])
            rows = self.plan.members(self.frame, table, [col], [], False)
            v = rows.columns[col]
            pred = f"{v} BETWEEN {lo} AND {hi}" if head == "DATESINPERIOD" else (
                f"{v} IS NOT NULL AND ({lo} IS NULL OR {v} >= {lo}) AND ({hi} IS NULL OR {v} <= {hi})")
            rows.frame.relation = self.plan.relation(f"SELECT * FROM {rows.frame.relation} WHERE {pred}")
            return rows
        ds = ds or self._date_set(head, inner)
        rows = self.plan.members(self.frame, table, [col], self.transition(), True)
        v = rows.columns[col]
        keys = list(self.frame.keys)
        rel = f"SELECT {', '.join(keys)}, {v} AS dt FROM {rows.frame.relation}"
        dates = self.plan.relation(_date_step(ds, rel, keys, self.plan.source(table), _legal(col[1]), fmt))
        on = self.plan.frame_match("f", "d", keys)
        out = self.plan.relation(f"SELECT f.*, d.dt AS {v} FROM {self.frame.relation} f JOIN {dates} d ON {on}")
        return Rows(Frame(out, (*keys, v)), {col: v})

    def table_rows(self, tokens):
        head, inner = _call_head(tokens)
        ctx, blank, duplicates = self.filters, False, False
        if head in _DATE_TABLES:
            return self.date_rows(head, inner)
        if head in ("FIRSTNONBLANK", "LASTNONBLANK"):
            args = _split_top(inner)
            require(len(args) == 2, head)
            col = self.plan.key(args[0])
            rows = self.plan.members(self.frame, col[0], [col], self.filters, True)
            p = self.sub(frame=rows.frame, rows=[*self.rows, rows.columns])
            value = p.read(args[1])
            self.plan.flush(rows.frame)
            label = rows.columns[col]
            term = self.plan.normalized(col, label)
            order = blank_as_lowest("ASC" if head == "FIRSTNONBLANK" else "DESC", self.dialect)
            pos = self.plan.name("pos")
            rank = f"RANK() OVER (PARTITION BY {', '.join(self.frame.keys)} ORDER BY {term} {order})"
            ranked = self.plan.relation(f"SELECT r.*, {rank} AS {pos} FROM {rows.frame.relation} r WHERE ({value}) IS NOT NULL")
            rows.frame.relation = self.plan.relation(f"SELECT * FROM {ranked} WHERE {pos} = 1")
            return rows
        if head == "RELATEDTABLE":
            return self.sub(filters=self.transition(), rows=[]).table_rows(inner)
        if tokens[:1] == [("brace", "{")] or head == "GENERATESERIES":
            if head == "GENERATESERIES":
                args = _split_top(inner)
                require(len(args) in (2,3) and all(len(a) == 1 and a[0][1].isdigit() for a in args),
                        "GENERATESERIES requires integer bounds and step")
                lo, hi, *step = [int(a[0][1]) for a in args]
                step = step[0] if step else 1
                require(step > 0 and (hi - lo) // step < 256, "GENERATESERIES exceeds the inline table limit")
                values = [(str(n), "num") for n in range(lo, hi + 1, step)]
            else:
                require(_brace_end(tokens, 0) == len(tokens)-1, "Unclosed table constructor")
                values = []
                for arg in _split_top(tokens[1:-1]):
                    p = self.sub()
                    v = p.read(arg)
                    values.append((v, p._blank_kind(v)))
            kinds = {k for v,k in values if v != "NULL"}
            require(len(kinds) <= 1 and None not in kinds, "Mixed types in a table constructor")
            self.plan.flush(self.frame)
            label, index = self.plan.name("v", next(iter(kinds), None)), self.plan.name("n", "counter")
            queries = [f"SELECT f.*, {v} AS {label}, {i} AS {index} FROM {self.frame.relation} f"
                       for i, (v, _) in enumerate(values)]
            empty = f"SELECT f.*, NULL AS {label}, 0 AS {index} FROM {self.frame.relation} f WHERE 1=0"
            rel = self.plan.relation("\nUNION ALL\n".join(queries) or empty)
            return Rows(Frame(rel, (*self.frame.keys, index)), {}, extra={(None,"value"): (label, next(iter(kinds),None))})
        if head == "SELECTCOLUMNS":
            args = _split_top(inner)
            require(len(args) >= 3 and len(args) % 2 == 1, head)
            source = self.table_rows(args[0])
            alias, lineage = {}, {}
            for name, arg in zip(args[1::2], args[2::2]):
                require(len(name) == 1 and name[0][0] == "str" and name[0][1].startswith('"'), head)
                key = (None, name[0][1][1:-1].lower())
                require(key not in alias, "Duplicate SELECTCOLUMNS name")
                expr, kind = self.row_scalar(source, arg)
                label = self.plan.name("v", kind)
                source.frame.relation = self.plan.relation(f"SELECT f.*, {expr} AS {label} FROM {source.frame.relation} f")
                alias[key] = (label, kind)
                if len(arg) == 1 and arg[0][0] in ("qualified", "quoted_qualified"):
                    col = self.plan.key(arg)
                    lineage[col] = label
            return Rows(source.frame, lineage, source.weight, alias, tuple(v for v, _ in alias.values()))
        if head == "UNION" or head == "DISTINCT" and self.is_table(inner):
            args = _split_top(inner) if head == "UNION" else [inner]
            require(head != "UNION" or len(args) >= 2, head)
            inputs = [self.table_rows(a) for a in args]
            fields = [self.fields(r) for r in inputs]
            kinds = [k for _, k in fields[0]]
            require(all([k for _, k in values] == kinds for values in fields), f"{head} needs matching column types")
            labels = [self.plan.name("c", kind) for kind in kinds]
            first = inputs[0]
            names = dict(zip((v for v, _ in fields[0]), labels))
            lineage = {}
            extra = {c: (names[v], k) for c, (v, k) in first.extra.items()}
            for col, label in first.columns.items():
                pos = labels.index(names[label])
                if all(r.columns.get(col) == values[pos][0] for r, values in zip(inputs, fields)):
                    lineage[col] = labels[pos]
                elif not any(v == labels[pos] for v, _ in extra.values()):
                    t, c = col
                    shown = next(field["name"] for field in self.plan.tables[t]["columns"]
                                 if (field.get("source_column") or field["name"]) == c)
                    require((None, shown.lower()) not in extra, f"{head} has repeated column names")
                    extra[None, shown.lower()] = (labels[pos], kinds[pos])
            weight = self.plan.name("w")
            selects = []
            for r, values in zip(inputs, fields):
                cols = [*self.frame.keys, *(f"{v} AS {label}" for (v,_), label in zip(values, labels)), f"{r.weight or 1} AS {weight}"]
                selects.append(f"SELECT {', '.join(cols)} FROM {r.frame.relation}")
            combined = self.plan.relation("\nUNION ALL\n".join(selects))
            groups = [*self.frame.keys, *(self._text_key(v) if k == "str" else v for v, k in zip(labels, kinds))]
            vals = [f"MIN(RTRIM({v})) AS {v}" if k == "str" else v for v,k in zip(labels,kinds)]
            if head == "UNION":
                vals.append(f"SUM({weight}) AS {weight}")
            grouped = self.plan.relation(f"SELECT {', '.join([*self.frame.keys, *vals])} FROM {combined} GROUP BY {', '.join(groups)}")
            self.plan.flush(self.frame)
            on = self.plan.frame_match("f", "r", self.frame.keys)
            selected = ", ".join("r."+v for v in (labels + [weight] if head == "UNION" else labels))
            rel = self.plan.relation(f"SELECT f.*, {selected} FROM {self.frame.relation} f JOIN {grouped} r ON {on}")
            return Rows(Frame(rel, (*self.frame.keys, *labels)), lineage, weight if head == "UNION" else None, extra, tuple(labels))
        if len(tokens) == 1 and tokens[0][1].lower() in self.variables:
            rows, keys = self.variables[tokens[0][1].lower()]
            require(isinstance(rows, Rows), "Expected a table variable")
            self.plan.flush(self.frame)
            self.plan.flush(rows.frame)
            names = [*(k for k in rows.frame.keys if k not in keys), *rows.columns.values(), *(v for v, _ in rows.extra.values())]
            if rows.weight:
                names.append(rows.weight)
            replacements = {n: self.plan.name("c", self.plan.key_types.get(n)) for n in names}
            select = ", ".join(f"r.{n} AS {v}" for n, v in replacements.items())
            on = self.plan.frame_match("f", "r", keys)
            rel = self.plan.relation(f"SELECT f.*, {select} FROM {self.frame.relation} f JOIN {rows.frame.relation} r ON {on}")
            return Rows(Frame(rel, (*self.frame.keys, *(replacements[k] for k in rows.frame.keys if k not in keys))),
                        {k: replacements[v] for k, v in rows.columns.items()}, replacements.get(rows.weight),
                        {k: (replacements[v], kind) for k, (v, kind) in rows.extra.items()},
                        tuple(replacements[v] for v in rows.order))
        if head in ("INTERSECT", "EXCEPT", "CROSSJOIN"):
            args = _split_top(inner)
            require(len(args) == 2, head)
            left, right = (self.table_rows(arg) for arg in args)
            self.plan.flush(left.frame)
            self.plan.flush(right.frame)
            on = [self.plan.frame_match("l", "r", self.frame.keys)]
            if head == "CROSSJOIN":
                require(not left.extra and not right.extra, "CROSSJOIN over added columns")
                require(not set(left.columns).intersection(right.columns) and not left.weight and not right.weight,
                        "CROSSJOIN needs distinct columns and member rows")
                labels = {**left.columns, **right.columns}
                select = ", ".join(f"r.{v}" for v in right.columns.values())
                rel = self.plan.relation(f"SELECT l.*, {select} FROM {left.frame.relation} l JOIN {right.frame.relation} r ON "
                                         + " AND ".join(on))
                return Rows(Frame(rel, (*left.frame.keys, *right.columns.values())), labels)
            lhs, rhs = self.fields(left), self.fields(right)
            require(len(lhs) == len(rhs), head)
            right_vals = []
            for (v, kind), (w, other) in zip(lhs, rhs):
                require(kind == other, f"{head} with mixed types")
                x = self._text_key(f"l.{v}") if kind == "str" else f"l.{v}"
                y = self._text_key(w) if kind == "str" else w
                right_vals.append(f"{y} AS {w}")
                on.append(self.plan.equal(x, f"r.{w}", kind=kind))
            r = self.plan.relation("SELECT DISTINCT " + ", ".join([*self.frame.keys, *right_vals, "1 AS present"])
                                   + f" FROM {right.frame.relation}")
            join = "LEFT JOIN" if head == "EXCEPT" else "JOIN"
            tail = " WHERE r.present IS NULL" if head == "EXCEPT" else ""
            left.frame.relation = self.plan.relation(f"SELECT l.* FROM {left.frame.relation} l {join} {r} r ON "
                                                     + " AND ".join(on) + tail)
            return left
        if head == "TREATAS":
            args = _split_top(inner)
            source = self.table_rows(args[0])
            targets = [self.plan.key(a) for a in args[1:]]
            fields = self.fields(source)
            require(len(fields) == len(targets) and len(set(targets)) == len(targets), head)
            require(all(kind in (None, self.plan.kind(k)) for (_, kind), k in zip(fields, targets)), "TREATAS with mixed types")
            require(len({c[0] for c in targets}) == 1, "TREATAS targets several tables")
            binds = self.plan.binds(source.frame, dict(zip(targets, (v for v,_ in fields))), "row")
            kept = [Filter(b.column, b.sql, "rows", source.frame.relation, self.frame.keys) for b in binds]
            return self.plan.members(self.frame, targets[0][0], targets, kept, True)
        if head == "CALCULATETABLE":
            args = _split_top(inner)
            return self.calculate(args, table=True)
        if head in ("TOPN", "ADDCOLUMNS"):
            args = _split_top(inner)
            rows = self.table_rows(args[1] if head == "TOPN" else args[0])
            if head == "ADDCOLUMNS":
                require(len(args) >= 3 and len(args) % 2 == 1, head)
                for name, formula in zip(args[1::2], args[2::2]):
                    require(len(name) == 1 and name[0][0] == "str", head)
                    col = (None, name[0][1].strip('"').lower())
                    value, kind = self.row_scalar(rows, formula)
                    label = self.plan.name("v", kind)
                    rows.frame.relation = self.plan.relation(f"SELECT r.*, {value} AS {label} FROM {rows.frame.relation} r")
                    rows.extra[col] = (label, kind)
                return rows
            return top_rows(self, rows, args)
        if head in ("VALUES", "DISTINCT", "ALL", "ALLNOBLANKROW", "ALLSELECTED"):
            args = _split_top(inner)
            if args and args[0] and args[0][0][0] in ("qualified", "quoted_qualified"):
                cols = [self.plan.key(a) for a in args]
                table = cols[0][0]
                require(all(c[0] == table for c in cols) and (head.startswith("ALL") or len(cols) == 1), head)
            else:
                table = self.table_name(inner)
                cols = list(dict.fromkeys(v for v in self.plan.columns.values() if v[0] == table))
                duplicates = head in ("VALUES", "ALL", "ALLSELECTED", "ALLNOBLANKROW")
                aliases, _ = self.plan.expanded(table)
                if head == "DISTINCT":
                    require(len(aliases) == 1, "DISTINCT of an expanded table")
                else:
                    cols = list(dict.fromkeys(v for v in self.plan.columns.values() if v[0] in aliases))
            blank = head not in ("DISTINCT", "ALLNOBLANKROW")
            if head.startswith("ALL"):
                require(head != "ALLSELECTED" or not self.rows and all(f.origin != "row" for f in ctx),
                        "ALLSELECTED after context transition")
                if head == "ALLSELECTED":
                    self.plan.check_selection(table)
                    require(duplicates or not any(c not in self.plan.groups and any(f.column == c for f in self.plan.page.get(table, []))
                                    for c in cols), "ALLSELECTED of a page selection outside the grouping")
                    covered = set(cols).intersection(self.plan.groups)
                    local = [f for f in ctx if f.column in cols] if duplicates else []
                    ctx = self.plan.remove(local, covered) + self.plan.selected(covered)
                else:
                    ctx = []
        elif head == "SUMMARIZE":
            args = _split_top(inner)
            table, cols = self.table_name(args[0]), [self.plan.key(a) for a in args[1:]]
            require(cols, "SUMMARIZE without groups")
        elif head == "FILTER":
            args = _split_top(inner)
            require(len(args) == 2, "FILTER needs a table and a predicate")
            rows = self.table_rows(args[0])
            p = self.sub(frame=rows.frame, rows=[*self.rows, {**rows.columns, **rows.extra}])
            pred = p.read(args[1])
            self.plan.flush(rows.frame)
            rows.frame.relation = self.plan.relation(f"SELECT * FROM {rows.frame.relation} WHERE {pred}")
            return rows
        else:
            require(not head, f"Table expression {head}")
            table = self.table_name(tokens)
            aliases, _ = self.plan.expanded(table)
            cols = list(dict.fromkeys(v for v in self.plan.columns.values() if v[0] in aliases))
            duplicates = True
        return self.plan.members(self.frame, table, cols, ctx, blank, duplicates)

    def row_aggregate(self, name, args):
        functions = {"SUMX": "SUM", "AVERAGEX": "AVG", "MINX": "MIN", "MAXX": "MAX", **_ITERATOR_STATS}
        if name not in functions or len(args[0]) != 1 or args[0][0][1].strip("'").lower() not in self.plan.names:
            return None
        table = self.table_name(args[0])
        row = {}
        for i, (kind, token) in enumerate(args[1]):
            if kind in ("qualified", "quoted_qualified"):
                if is_qualified_measure(kind, token, self.plan.model.get("qualified_measures", ())):
                    return None
                col = self.plan.key([(kind, token)])
                if col[0] != table:
                    return None
                row[col] = self.plan.value(col, "t")
            elif kind == "func" and token.upper() in ("MIN", "MAX"):
                _, parts = _call_args(args[1], i + 1)
                if len(parts) != 2:
                    return None
            elif kind == "col" or kind == "func" and token.upper() not in _SCALARS | SCALAR_VALUES:
                return None
        if not row:
            return None
        _, source, binds, sets = self.plan.scan(table, self.filters, False)
        parser = self.sub(rows=[row])
        parser.by_zero = []
        value = parser.read(args[1])
        if parser._blank_kind(value) != "num":
            return None
        agg = functions[name]
        if sets and (name in _ITERATOR_STATS or parser.by_zero):
            return None
        self.rows_divide_by_zero(parser.by_zero, source, binds, value)
        if sets:
            if agg == "AVG":
                source, binds = self.plan.grouped(source, binds, sets, [f"SUM({value}) AS sx", f"COUNT({value}) AS n"])
                expr = quotient("SUM(a.sx)", "NULLIF(SUM(a.n), 0)", self.dialect, scaled=True)
            else:
                source, binds = self.plan.grouped(source, binds, sets, [f"{agg}({value}) AS sx"])
                expr = f"{agg}(a.sx)"
        else:
            expr = aggregate(agg, value, self.dialect)
        return self.typed(self.plan.collect(self.frame, source, binds, expr), "num")

    def iterate(self, name, args):
        if len(args) == 2:
            value = self.row_aggregate(name, args)
            if value:
                return value
        rows = self.table_rows(args[0])
        child = self.sub(frame=rows.frame, rows=[*self.rows, {**rows.columns, **rows.extra}])
        child.by_zero = []
        value = child.read(args[1]) if len(args) == 2 else "1"
        kind = child._blank_kind(value)
        self.plan.flush(rows.frame)
        self.rows_divide_by_zero(child.by_zero, rows.frame.relation, [(k, k) for k in self.frame.keys], value)
        w = rows.weight or "1"
        if name == "COUNTROWS":
            expr = f"SUM({w})"
        elif name in ("COUNTX", "COUNTAX"):
            expr = f"SUM(CASE WHEN {value} IS NOT NULL THEN {w} END)"
        elif name in _ITERATOR_STATS:
            require(kind == "num" and not rows.weight, f"{name} requires distinct numeric rows")
            expr = aggregate(_ITERATOR_STATS[name], value, self.dialect)
        elif name in ("SUMX", "AVERAGEX"):
            require(kind in (None, "num"), name + " of a nonnumeric value")
            expr = f"SUM(({value}) * {w})"
            if name == "AVERAGEX":
                expr = "(" + quotient(expr, f"NULLIF(SUM(CASE WHEN {value} IS NOT NULL THEN {w} END), 0)",
                                      self.dialect, scaled=True) + ")"
        else:
            require(kind not in ("str", "bool"), f"{name} over text, or over yes/no values, can't be worked out yet.")
            expr = f"{name[:-1]}({value})"
        out = self.plan.collect(self.frame, rows.frame.relation, [(k, k) for k in self.frame.keys], expr)
        return self.typed(out, kind if name in ("MINX", "MAXX") else "num")

    def changed_context(self, args):
        ctx = self.transition()
        replacements, additions = set(), []
        for arg in args[1:]:
            head, inner = _call_head(arg)
            if head in ("USERELATIONSHIP", "CROSSFILTER"):
                continue
            if head in ("ALL", "ALLEXCEPT", "ALLSELECTED", "REMOVEFILTERS"):
                parts = _split_top(inner) if inner else []
                cols = set()
                if parts and parts[0][0][0] in ("func", "str"):
                    table = self.table_name(parts[0])
                    aliases, _ = self.plan.expanded(table)
                    cols = {f.column for f in ctx if f.column[0] in aliases}
                    require(len(parts) == 1 or head == "ALLEXCEPT", head)
                    cols -= {self.plan.key(p) for p in parts[1:]}
                else:
                    require(head != "ALLEXCEPT", head)
                    cols = {self.plan.key(p) for p in parts} if parts else {f.column for f in ctx}
                require(head != "ALLSELECTED" or not self.rows and all(f.origin != "row" for f in ctx),
                        "ALLSELECTED after context transition")
                if head == "ALLSELECTED":
                    targets = {table} if parts and parts[0][0][0] in ("func", "str") else {c[0] for c in cols}
                    for target in targets:
                        self.plan.check_selection(target)
                    if len(parts) == 1 and parts[0][0][0] in ("qualified", "quoted_qualified"):
                        c = next(iter(cols))
                        require(c in self.plan.groups or all(f.column != c for f in self.plan.page.get(c[0], [])),
                                "ALLSELECTED of a page selection outside the grouping")
                    cols.intersection_update(self.plan.groups)
                    ctx = self.plan.remove(ctx, cols) + self.plan.selected(cols)
                else:
                    ctx = self.plan.remove(ctx, cols)
                continue
            keep = head == "KEEPFILTERS"
            tokens = inner if keep else arg
            if self.is_table(tokens) or len(tokens) == 1 and tokens[0][1].strip("'").lower() in self.plan.names:
                rows = self.table_rows(tokens)
                cols = rows.columns
            else:
                cols = {self.plan.key([tok]) for tok in tokens if tok[0] in ("qualified", "quoted_qualified")}
                require(cols and len({t for t, _ in cols}) == 1, "CALCULATE needs columns from one table")
                constant = all(k != "col" and (k != "func" or v.upper() in _SCALARS | {"TRUE", "FALSE", "DT"})
                               and not is_qualified_measure(k, v, self.plan.model.get("qualified_measures", ()))
                               for k, v in tokens)
                if len(cols) == 1 and constant:
                    col = next(iter(cols))
                    pred = self.sub(rows=[{col: "@column"}]).read(tokens)
                    additions.append(Filter(col, pred, "predicate"))
                    if not keep:
                        replacements.update(self.plan.replacements(col, ctx))
                    continue
                require(not any(k == "col" and _column_ref(v).lower() in self.plan.model["measures"] or
                                k == "func" and v.upper() == "CALCULATE" for k, v in tokens),
                        "A measure or CALCULATE in a boolean filter")
                table = next(iter(cols))[0]
                rows = self.plan.members(self.frame, table, sorted(cols), [], True)
                pred, _ = self.row_scalar(rows, tokens)
                rows.frame.relation = self.plan.relation(f"SELECT * FROM {rows.frame.relation} WHERE {pred}")
            binds = self.plan.binds(rows.frame, rows.columns, "row")
            for bind in binds:
                if not keep:
                    replacements.update(self.plan.replacements(bind.column, ctx))
                additions.append(Filter(bind.column, bind.sql, "rows", rows.frame.relation, self.frame.keys,
                                        frozenset(f.column for f in self.filters if f.column in rows.columns)))
        # The selection is worked out before any argument applies. Without one of its own columns, what is left of its rows isn't known.
        changed = {f.column for f in additions if f.origin != "rows"}
        for f in ctx + additions:
            require(f.origin != "rows" or not f.dependencies.intersection(changed),
                    "A table selection depends on a filter replaced by another argument")
        return self.plan.remove(ctx, replacements) + additions

    def calculate(self, args, table=False):
        filters = self.changed_context(args)
        edges, limited = self.plan.edges, self.plan.limited
        self.plan.limited = limited.copy()
        try:
            for arg in args[1:]:
                head, inner = _call_head(arg)
                if head not in ("USERELATIONSHIP", "CROSSFILTER"):
                    continue
                parts = _split_top(inner)
                require(len(parts) == (2 if head == "USERELATIONSHIP" else 3), head)
                ends = {self.plan.key(p) for p in parts[:2]}
                matches = [e for e in self.plan.edges if len(e[2]) == 1 and set(e[2][0]) == ends]
                require(len(matches) == 1, f"{head} needs the ends of one relationship")
                m, o, pairs, active = matches[0]
                if head == "CROSSFILTER":
                    require(len(parts[2]) == 1 and parts[2][0][1].upper() in ("NONE", "ONEWAY", "BOTH"), "CROSSFILTER direction")
                    direction = parts[2][0][1].upper()
                    active = active and direction != "NONE"
                    self.plan.limited.pop((m, o), None)
                    if direction == "BOTH" and active:
                        self.plan.limited[m, o] = [(y, y) for _, y in pairs]
                else:
                    active = True
                self.plan.edges = [(a, b, ps, active if ps == pairs else False if (a,b) == (m,o) and
                                    head == "USERELATIONSHIP" else on) for a,b,ps,on in self.plan.edges]
            p = self.sub(filters=filters, rows=[])
            if table:
                return p.table_rows(args[0])
            p.by_zero, p.error_conds = self.by_zero, self.error_conds
            value = p.read(args[0])
            return self.typed(f"({value})", p._blank_kind(value))
        finally:
            self.plan.edges, self.plan.limited = edges, limited

    def expanded(self, tokens):
        """These tokens, and those of the measures they name."""
        return [t for token in tokens for t in ([token] if token[0] != "col" else _expanded_tokens(token[1], self.plan.model["measures"]))]

    def call(self, name):
        up = name.upper()
        require(self.peek()[0] == "lparen", f"Unknown variable {name}")
        start = self.i + 1
        end, args = _call_args(self.t, self.i)
        require(end is not None, f"Unclosed {name}")
        if self.error_conds is not None and up not in _SCALARS | {"COUNTROWS", "MIN", "MAX", "SUM", "AVERAGE", "COUNT", "DISTINCTCOUNT", "BLANK"} and (
                up != "CALCULATE" or ("op", "/") in self.expanded(t for arg in args[1:] for t in arg)):
            raise CompileError(f"The errors inside {up} cannot be checked for each branch.")
        if self.error_conds is not None and up == "SWITCH":
            raise CompileError("The errors inside each SWITCH branch cannot be checked separately.")
        if up in ("IF", "COALESCE"):
            self.i = end + 1
            values, kinds = [], set()
            flag = None
            for i, arg in enumerate(args):
                unused = flag is not None and ((i == 1 and not flag) or (i == 2 and flag))
                p = self.sub(frame=Frame(self.frame.relation, self.frame.keys)) if unused else self.sub()
                if self.error_conds is not None:
                    p.error_conds = []
                p.by_zero = []
                value = p.read(arg)
                guard = None if i == 0 else (values[0] if i == 1 else f"NOT COALESCE({values[0]}, FALSE)") if up == "IF" else (
                    " AND ".join(f"({v}) IS NULL" for v in values))
                if not unused:
                    self.divides_by_zero(p.by_zero, guard)
                if p.error_conds and not unused:
                    self.error_conds.extend(f"(({guard}) AND ({c}))" if guard else c for c in p.error_conds)
                if up == "IF" and i == 0:
                    flag = self.constant_flag(value)
                values.append(value)
                if (up == "COALESCE" or i > 0) and value != "NULL":
                    kinds.add(p._blank_kind(value))
            require(len(kinds - {None}) <= 1, f"The results of {up} have different types, such as a number and a text.")
            emit = _emit_for(self._function_rule(up), self.dialect)
            if flag is not None and len(values) in (2, 3):
                chosen = values[1] if flag else values[2] if len(values) == 3 else "NULL"
                return self.typed(chosen, next(iter(kinds)) if len(kinds) == 1 else None)
            if up == "COALESCE":
                require(len(values) >= 2, "COALESCE requires two values")
                values = [", ".join(values)]
            return self.typed(_apply(emit, values, up), next(iter(kinds)) if len(kinds) == 1 else None)
        if up == "CONVERT":
            require(len(args) == 2 and args[1] == [("func", "DOUBLE")], "CONVERT requires a supported target type")
            p = self.sub()
            val = p.read(args[0])
            require(p._blank_kind(val) == "num", "CONVERT to DOUBLE requires a number")
            self.i = end + 1
            dtype = {"bigquery": "FLOAT64", "postgres": "DOUBLE PRECISION", "redshift": "DOUBLE PRECISION", "tsql": "FLOAT"}.get(self.dialect, "DOUBLE")
            return self.typed(f"CAST({val} AS {dtype})", "num")
        if up in SCALAR_VALUES:
            value = scalar_value(self, up, args, end)
            require(up != "MOD" or not self.may_be_infinite(value), "MOD of a division, which can be Infinity, has no form for SQLite.")
            return value
        if up in ("RELATED", "EARLIER"):
            require(len(args) == 1 and self.rows, f"{up} needs row context")
            self.i = end + 1
            col = self.plan.key(args[0])
            row = self.rows[-1] if up == "RELATED" else next((r for r in reversed(self.rows[:-1]) if col in r), {})
            require(col in row and (up != "RELATED" or any(one == col[0] and active for _, one, _, active in self.plan.edges)),
                    f"No related or earlier row for {col[1]}")
            return self.typed(row[col], self.plan.kind(col))
        if up in ("MIN", "MAX") and len(args) == 2:
            values, _ = self._args()
            kinds = {self._blank_kind(v) for v in values if v != "NULL"}
            kind = next(iter(kinds), "num")
            require(kind in ("date", "num") and len(kinds) <= 1,
                    f"{name} needs two numbers or two dates.")
            return self.typed(self._minmax_sql(up, values, _zero(kind, self.dialect)), kind)
        if up in _SCALARS:
            out = super().call(name)
            if up in ("EOMONTH", "DATE", "EDATE"):
                self.kinds[out] = "date"
            elif up in ("DATEDIFF", "QUARTER", "ABS", "TRUNC", "LN", "LOG", "LOG10", "DIVIDE", "DAY", "YEAR", "MONTH", "WEEKDAY", "ROUND", "SQRT"):
                self.kinds[out] = "num"
            elif up == "IFERROR":
                out = self.typed(out, self._blank_kind(self.placed[0]) or self._blank_kind(self.placed[1]))
            if up in ("ISERROR", "ISBLANK", "CONTAINSSTRING"):
                self.kinds[out] = "bool"
            if up in ("DATEDIFF", "DAY", "YEAR", "MONTH", "WEEKDAY", "QUARTER"):
                self.number_types[out] = "int64"
            if up == "ROUND" and self.may_be_infinite(out):     # an older SQLite makes 0 of it
                out = self.typed(f"(CASE WHEN ABS({self.placed[0]}) = 9e999 THEN {self.placed[0]} ELSE {out} END)", "num")
            if up == "DIVIDE" and all(map(self.may_be_infinite, self.placed[:2])):
                self.divides_by_zero([" AND ".join(f"ABS({each}) = 9e999" for each in self.placed[:2])])
            if up in ("LN", "LOG", "LOG10", "SQRT"):
                self.divides_by_zero([f"ABS({each}) = 9e999" for each in self.placed if self.may_be_infinite(each)])
            return out
        self.i = end + 1
        require(args, f"{name} needs an argument")
        require(self.dialect != "sqlite" or not up.startswith(("STDEV", "VAR")), "SQLite has no function for a standard deviation or a variance.")
        if up in ("PERCENTILE.INC", "PERCENTILE.EXC", "PRODUCT", "GEOMEAN"):
            col = self.plan.key(args[0])
            require(self.plan.kind(col) == "num", f"{up} requires a numeric column")
            aliases, source, binds, sets = self.plan.scan(col[0], self.filters, False)
            require(not sets, f"{up} over a row-set filter")
            value = self.plan.value(col, aliases[col[0]])
            if up.startswith("PERCENTILE"):
                require(len(args) == 2 and len(args[1]) == 1 and args[1][0][0] == "num", f"{up} needs a literal percentile")
                fraction = args[1][0][1]
                require(0 <= float(fraction) <= 1, "Percentile outside its range")
                require(up != "PERCENTILE.EXC" or float(fraction) == 0.5, "Exclusive percentile can fall outside the population")
                require(self.dialect in ("snowflake","postgres","duckdb"), f"{up} on {self.dialect}")
                expr = f"PERCENTILE_CONT({fraction}) WITHIN GROUP (ORDER BY {value})"
            else:
                require(len(args) == 1 and self.dialect == "duckdb", f"{up} on {self.dialect}")
                expr = f"{up}({value})"
            return self.typed(self.plan.collect(self.frame, source, binds, expr), "num")
        if up == "LOOKUPVALUE":
            return lookup_value(self, args)
        if up == "CONTAINS":
            require(len(args) >= 3 and len(args) % 2 == 1, up)
            tests = []
            values = []
            for col, arg in zip(args[1::2], args[2::2]):
                p = self.sub()
                v = p.read(arg)
                values.append((self.plan.key(col), v, p._blank_kind(v)))
            rows = self.table_rows(args[0])
            for col, v, kind in values:
                require(col in rows.columns, "CONTAINS column outside its table")
                tests.append(self.same_member(rows.columns[col], self.plan.kind(col), v, kind))
            return self.contains(rows, " AND ".join(tests))
        if up == "CONCATENATEX":
            require(len(args) in (4,5) and len(args[2]) == 1 and args[2][0][0] == "str", up)
            rows = self.table_rows(args[0])
            value, kind = self.row_scalar(rows, args[1])
            order, key_kind = self.row_scalar(rows, args[3])
            require(not rows.weight and kind == "str" and key_kind == "str" and value == order,
                    "CONCATENATEX needs distinct text members ordered by their value")
            way = direction(args, 4, "ASC")
            sep = self.sub().read(args[2])
            sort = f"{self._text_key(order)} {way} NULLS " + ("FIRST" if way == "ASC" else "LAST")
            v = f"COALESCE({value}, '')"
            if self.dialect in ("duckdb","postgres","bigquery"):
                expr = f"STRING_AGG({v}, {sep} ORDER BY {sort})"
            elif self.dialect == "snowflake":
                expr = f"LISTAGG({v}, {sep}) WITHIN GROUP (ORDER BY {sort})"
            else:
                raise CompileError(f"CONCATENATEX on {self.dialect}")
            result = self.plan.collect(self.frame, rows.frame.relation, [(k,k) for k in self.frame.keys],expr)
            return self.typed(result,"str")
        if up == "ISEMPTY" and len(args) == 1 and self.is_model_table(args[0]):
            count = self.sub().read([("func", "COUNTROWS"), ("lparen", "("), *args[0], ("rparen", ")")])
            return self.typed(f"({count} IS NULL)", "bool")
        if up in ("ISEMPTY", "COUNTROWS") and self.is_table(args[0]):
            require(len(args) == 1, up)
            count = self.iterate("COUNTROWS", args)
            return self.typed(f"({count} IS NULL)", "bool") if up == "ISEMPTY" else count
        if up in ("HASONEFILTER", "ISFILTERED", "ISCROSSFILTERED"):
            require(len(args) == 1, up)
            c = self.plan.key(args[0]) if args[0][0][0] in ("qualified", "quoted_qualified") else None
            t = c[0] if c else self.table_name(args[0])
            if up == "ISCROSSFILTERED":
                paths = [(o, m) for m, o, _, active in self.plan.edges if active] + list(self.plan.limited)
                reached = {f.column[0] for f in self.filters}
                pending = list(reached)
                while pending:
                    origin = pending.pop()
                    for near, far in paths:
                        if near == origin and far not in reached:
                            reached.add(far)
                            pending.append(far)
                yes = t in reached
            else:
                direct = [f for f in self.filters if (f.column == c if c else f.column[0] == t)]
                yes = bool(direct)
                if yes and up == "HASONEFILTER":
                    require(c, "HASONEFILTER needs a column")
                    p = self.sub(filters=direct)
                    return self.typed(p.read([("func", "HASONEVALUE"), ("lparen", "("), *args[0], ("rparen", ")")]), "bool")
            return self.typed(str(yes).upper(), "bool")
        if up in ("FIRSTDATE", "LASTDATE", "FIRSTNONBLANK", "LASTNONBLANK"):
            rows = self.table_rows(
                [("func", up), ("lparen", "("), *self.t[start:end], ("rparen", ")")])
            col, label = next(iter(rows.columns.items()))
            require(self.plan.kind(col) != "bool", f"{up} over a boolean")
            result = self.plan.collect(self.frame, rows.frame.relation, [(k,k) for k in self.frame.keys], f"MIN({label})")
            return self.typed(result, self.plan.kind(col))
        if up in _BALANCE_PERIODS:
            require(len(args) == 2, f"{up} requires a value and a date column")
            col = self.plan.key(args[1])
            ds = _DateSet("balance", col, period=_BALANCE_PERIODS[up], previous=up.startswith("OPENING"))
            rows = self.date_rows(up, args[1], ds)
            ctx = self.transition()
            ctx = self.plan.remove(ctx, self.plan.replacements(col, ctx))
            ctx.append(Filter(col, rows.columns[col], "rows", rows.frame.relation, self.frame.keys))
            p = self.sub(filters=ctx, rows=[])
            value = p.read(args[0])
            return self.typed(value, p._blank_kind(value))
        if up in ("TOTALMTD", "TOTALQTD", "TOTALYTD"):
            require(len(args) in (2, 3), up)
            period = [("func", "DATES" + up[5:]), ("lparen", "("), *args[1], ("rparen", ")")]
            return self.calculate([args[0], period, *args[2:]])
        if up == "RANKX":
            require(2 <= len(args) <= 5, up)
            order = direction(args, 3, "DESC")
            ties = "".join(v for _, v in args[4]).upper().strip('"') if len(args) == 5 and args[4] else "SKIP"
            require(ties in ("SKIP", "DENSE"), "RANKX ties")
            place = rank_window(self, args, order, ties)
            if place:
                return place
            rows = self.table_rows(args[0])
            by_zero = []
            value, kind = self.row_scalar(rows, args[1], by_zero)
            self.rows_divide_by_zero(by_zero, rows.frame.relation, [(k, k) for k in self.frame.keys])
            require(kind == "num", "RANKX needs a numeric expression")
            inner = self.sub()
            inner.by_zero = self.by_zero
            target = inner.read(args[2] if len(args) > 2 and args[2] else args[1])
            self.plan.flush(self.frame)
            target_label = self.plan.name("target")
            self.frame.relation = self.plan.relation(f"SELECT f.*, {target} AS {target_label} FROM {self.frame.relation} f")
            on = self.plan.frame_match("r", "f", self.frame.keys)
            source = self.plan.relation(f"SELECT r.*, f.{target_label} FROM {rows.frame.relation} r JOIN {self.frame.relation} f ON {on}")
            v = f"COALESCE({value}, 0)"
            formula = self.expanded(t for arg in args[1:3] for t in arg)
            exact = exact_numbers(formula, lambda t, c: self.plan.kinds.get(self.plan.columns.get((self.plan.names.get(str(t).lower()), c.lower()))))
            wins = comes_before(v, f"COALESCE({target_label}, 0)", order, exact)
            count = f"COUNT(DISTINCT CASE WHEN {wins} THEN {v} END)" if ties == "DENSE" else (
                f"SUM(CASE WHEN {wins} THEN {rows.weight or '1'} ELSE 0 END)")
            pos = self.plan.collect(self.frame, source, [(k, k) for k in self.frame.keys], count)
            return self.typed(f"(1 + COALESCE({pos}, 0))", "num")
        if up == "CALCULATE":
            return self.calculate(args)
        if up in ("PERCENTILEX.INC", "PERCENTILEX.EXC", "MEDIANX"):
            return percentile(self, up, args)
        if up in _ITERATOR_STATS:
            require(len(args) == 2 and (up not in ("PRODUCTX", "GEOMEANX") or self.dialect == "duckdb"), up)
            return self.iterate(up, args)
        if up in ("SUMX", "AVERAGEX", "MINX", "MAXX", "COUNTX", "COUNTAX"):
            require(len(args) == 2, name)
            return self.iterate(up, args)
        require(up in {*_AGGS, "COUNTROWS", "COUNTBLANK", "DISTINCTCOUNT", "DISTINCTCOUNTNOBLANK",
                       "SELECTEDVALUE", "HASONEVALUE", "ISINSCOPE", "ISFILTERED", "MEDIAN"}, f"No context rule for {name}")
        require(len(args) == 1 or up == "SELECTEDVALUE" and len(args) == 2, name)
        plan = self.plan
        col = None if up == "COUNTROWS" else plan.key(args[0])
        table = col[0] if col else self.table_name(args[0])
        if up == "ISINSCOPE":
            yes = any(f.column == col and f.origin == "group" for f in self.filters)
            return self.typed(str(yes).upper(), "bool")
        aliases, src, binds, sets = plan.scan(table, self.filters, up in ("SELECTEDVALUE", "HASONEVALUE"))
        kind = plan.kind(col) if col else "num"
        raw = plan.value(col, aliases[table]) if col else "*"
        if kind == "bool" and up in ("SELECTEDVALUE", "HASONEVALUE", "DISTINCTCOUNT", "DISTINCTCOUNTNOBLANK"):
            raw = f"CASE WHEN {raw} THEN 1 WHEN NOT ({raw}) THEN 0 END"
        if sets and up in ("DISTINCTCOUNT", "DISTINCTCOUNTNOBLANK", "SELECTEDVALUE", "HASONEVALUE"):
            key = plan.normalized(col, raw)
            # Preserve one row per possible value until the selected tuples have been joined.
            source, keys = plan.grouped(src, [*binds, (key, "")], sets, [f"MIN({raw}) AS member"])
            src, raw, sets = source, "a.member", {}
            binds = [(k, v) for k, v in keys if v]
        if sets:
            require(up in ("SUM", "MIN", "MAX", "COUNT", "COUNTA", "COUNTROWS", "AVERAGE") and
                    (kind == "num" or up in ("COUNT", "COUNTROWS", "COUNTA") or kind == "date" and up in ("MIN", "MAX")),
                    f"{up} over a table filter")
            if up == "AVERAGE":
                source, binds = plan.grouped(src, binds, sets, [f"SUM({raw}) AS subtotal", f"COUNT({raw}) AS n"])
                value = plan.collect(self.frame, source, binds, quotient(
                    "SUM(a.subtotal)", "NULLIF(SUM(a.n), 0)", self.dialect, scaled=True))
            else:
                agg = "COUNT" if up in ("COUNT", "COUNTROWS", "COUNTA") else up
                source, binds = plan.grouped(src, binds, sets, [f"{agg}({raw}) AS subtotal"])
                expr = "NULLIF(SUM(a.subtotal), 0)" if agg == "COUNT" else f"{agg}(a.subtotal)"
                value = plan.collect(self.frame, source, binds, expr)
            return self.typed(value, "num" if up.startswith("COUNT") else kind)
        if up in ("SELECTEDVALUE", "HASONEVALUE", "DISTINCTCOUNT", "DISTINCTCOUNTNOBLANK"):
            key = plan.normalized(col, raw)
            count = f"COUNT(DISTINCT {key})"
            if up != "DISTINCTCOUNTNOBLANK":
                count += f" + CASE WHEN COUNT(*) > COUNT({raw}) THEN 1 ELSE 0 END"
            if up in ("SELECTEDVALUE", "HASONEVALUE"):
                n = plan.collect(self.frame, src, binds, count)
                one = f"(COALESCE({n}, 0) = 1)"
                if up == "HASONEVALUE":
                    return self.typed(one, "bool")
                val = plan.collect(self.frame, src, binds, f"MIN({raw})")
                if kind == "bool":
                    val = f"({val} = 1)"
                p = self.sub()
                alt = p.read(args[1]) if len(args) == 2 else "NULL"
                require(alt == "NULL" or p._blank_kind(alt) == kind, "SELECTEDVALUE has a mixed-type alternate")
                value = f"CASE WHEN {one} THEN {val} ELSE {alt} END"
                if alt == "NULL" or p._row_number_type(alt) in ("int64", "integer"):
                    self.number_types[value] = self.plan.kinds[col].lower()
                return self.typed(value, kind)
            expr, kind = f"NULLIF({count}, 0)", "num"
        elif up in ("COUNTROWS", "COUNT", "COUNTA"):
            require(up != "COUNT" or kind != "bool", "COUNT of a boolean")
            expr, kind = f"NULLIF(COUNT({raw}), 0)", "num"
        elif up == "COUNTBLANK":
            expr, kind = f"NULLIF(COUNT(CASE WHEN {raw} IS NULL THEN 1 END), 0)", "num"
        else:
            require(kind == "num" or up in ("MIN", "MAX") and kind == "date", f"{name} over {kind}")
            require(up != "MEDIAN" or self.dialect in ("duckdb", "snowflake", "databricks"), f"MEDIAN on {self.dialect}")
            expr = aggregate(_AGGS.get(up, up), raw, self.dialect)
        value = plan.collect(self.frame, src, binds, expr)
        if up.startswith(("COUNT", "DISTINCTCOUNT")):
            self.number_types[value] = "int64"
        elif up in ("SUM", "MIN", "MAX"):
            self.number_types[value] = plan.kinds[col].lower()
        return self.typed(value, kind)


def compile_in_context(unit, model, rules, dialect, without_value=None):
    """`without_value` collects the measures that have none where they divide by zero."""
    if not model or not dax_unit(unit):
        return Compiled(reason="Filter context requires DAX measures and a model")
    token = _DIALECT.set(dialect)
    try:
        if any(f.get("stage") == "measure" for f in unit.get("filters") or []):
            refused = Compiled(reason="The visual keeps only some values of a measure, in a way that can't be worked out.")
            if unit.get("totals") or any(f.get("stage") == "measure" and
                    (not f.get("measure") or f.get("value") is None or f.get("negated")) for f in unit["filters"]):
                return refused
            missing = set()
            kept = _kept_rows(unit, refused, rules, dialect, {"measures": model["measures"]},
                              lambda sub: compile_in_context(sub, model, rules, dialect, missing))
            tested = {f["measure"].lower() for f in unit["filters"] if f.get("stage") == "measure"}
            if any(name.lower() in tested or name.startswith("tested measure ") for name in missing):
                return Compiled(reason=f"The visual keeps the rows by a measure that divides by zero. {_CANNOT_HOLD[dialect][0]} can't hold what Power BI has there.")
            return kept
        plan = Plan(unit, model, rules, dialect)
        sql = plan.run()
        totals = []
        for total in unit.get("totals") or []:
            cols = total.get("group_by") or []
            require(all(c in unit["group_by"] for c in cols), "Unknown total grain")
            tables = [unit["group_by_tables"][unit["group_by"].index(c)] for c in cols]
            part = Plan(dict(unit, totals=[], group_by=cols, group_by_tables=tables), model, rules, dialect)
            totals.append(dict(total, sql=part.run(plan.groups), reason=None))
            plan.used.extend(part.used)
            plan.notes.extend(part.notes)
        if without_value is not None:
            without_value |= plan.without_value
        return without_booleans(Compiled(sql=sql, coverage=TRANSLATED, totals=totals, rules_used=list(dict.fromkeys(plan.used)),
                                         gotchas=list(dict.fromkeys(plan.notes))), dialect)
    except (CompileError, KeyError, IndexError, RecursionError) as error:
        return Compiled(reason=TOO_DEEP if isinstance(error, RecursionError) else str(error) or "Unresolved DAX expression")
    finally:
        _DIALECT.reset(token)
