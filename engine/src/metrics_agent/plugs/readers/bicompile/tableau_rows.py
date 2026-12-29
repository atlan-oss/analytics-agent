# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Atlan Pte. Ltd.
"""The row sources that Tableau aggregates in the logical layer."""
from __future__ import annotations

from collections import defaultdict, deque

from .common import CompileError, PARTIAL, Result, TABLE_CALC_NAMES
from .expressions import _call_args, _tokens, compile_expression
from .joins import _edge_pairs, _filter_reads_column
from .parser import _column_ref
from .statements import _joined_statements, _leaf_names, _legal, _measure_alias, _text_of
from .units import _read_statements


_LANGUAGE = "tableau-calc"
_AGGREGATES = set("SUM AVG MIN MAX COUNT COUNTD MEDIAN PERCENTILE ATTR STDEV STDEVP VAR VARP "
                  "CORR COVAR COVARP".split())
_ENDS = ("from_table", "to_table")


def _aggregate(toks, i):
    kind, word = toks[i]
    if kind != "func" or word.upper() not in _AGGREGATES or toks[i + 1][0] != "lparen":
        return None, []
    end, args = _call_args(toks, i + 1)
    if end is None:
        raise CompileError(f"{word} has an unclosed argument")
    if word.upper() in ("MIN", "MAX") and len(args) == 2:
        return None, []
    return end, args


def tableau_rows(facts):
    tables = facts["tables"]
    physical = {t["name"]: {c["source_column"].lower() for c in t["columns"]
                            if c.get("source_column") and not c.get("is_calculated")}
                for t in tables}
    roles = {str(t.get("logical_name") or t["name"]).lower(): t["name"] for t in tables}
    scopes = {t["name"]: {t["name"], *((t.get("source_lineage") or {}).get("reads") or [])}
              for t in tables}
    homes = {m["name"].lower(): roles.get(str(m.get("home_table") or "").lower(), m.get("home_table"))
             for m in facts["measures"]}
    names = defaultdict(set)
    for t in tables:
        for c in t["columns"]:
            if c.get("source_column") and not c.get("is_calculated"):
                names[c["name"].lower()].add((t["name"], c["source_column"].lower()))
    return physical, scopes, homes, names


def _field(name, home, model):
    physical, scopes, _, names = model
    key = name.lower()
    scope = scopes.get(home, {home})
    hits = {p for p in names.get(key, ()) if p[0] in scope}
    if not hits:
        hits = {(t, key) for t in scope if key in physical.get(t, ())}
    if len(hits) == 1:
        return next(iter(hits))
    if hits:
        raise CompileError(f"field [{name}] names columns on more than one table")
    if scope == {home}:
        # A workbook doesn't list every column. With one table there is only one place for this one.
        return home, key
    raise CompileError(f"field [{name}] cannot be placed on a source table")


def _expanded(formula, formulas, seen):
    for kind, text in _tokens(formula, _LANGUAGE):
        key = _column_ref(text).lower() if kind == "col" else None
        if key in formulas and key not in seen:
            if len(seen) >= 32:
                raise CompileError("too many nested calculated fields")
            yield "lparen", "("
            yield from _expanded(formulas[key], formulas, (*seen, key))
            yield "rparen", ")"
        else:
            yield kind, text


def _plan(measure, home, formulas, model):
    formula = measure.get("formula") or f"[{measure['name']}]"
    toks = list(_expanded(formula, formulas, (measure["name"].lower(),)))
    fields = {i: _field(_column_ref(v), home, model) for i, (k, v) in enumerate(toks)
              if k == "col"}
    parts = []
    i = 0
    while i < len(toks) - 1:
        end, _ = _aggregate(toks, i)
        if end is not None:
            rows = {p[0] for pos, p in fields.items() if i < pos < end}
            parts.append((i, end + 1, frozenset(rows or {home})))
            i = end
        i += 1
    domains = {domain for _, _, domain in parts} or {frozenset(p[0] for p in fields.values())
                                                    or frozenset({home})}
    special = ("level of detail" if any(k == "brace" for k, _ in toks) else
               "table calculation" if (measure.get("table_calc") or {}).get("refusal") or any(
                   k == "func" and TABLE_CALC_NAMES.match(v) for k, v in toks) else None)
    if special and (len(domains) > 1 or any(len(d) > 1 for d in domains)):
        raise CompileError(f"a {special} mixes with aggregates over related tables")
    if not special and parts and any(not any(a <= pos < b for a, b, _ in parts) for pos in fields):
        raise CompileError("the expression mixes row-level fields with aggregates")
    return toks, fields, parts, domains, special


def _row_links(domain, graph):
    root = min(domain)
    if len(domain) == 1:
        return root, ()
    adj = defaultdict(list)
    for i, e in enumerate(graph):
        if e.get("kind") in ("relationship", "range", "asof") and e.get("is_active", True):
            a, b = (e[k] for k in _ENDS)
            adj[a].append((b, i))
            adj[b].append((a, i))

    def path(target, omit=None):
        seen, todo = {root}, deque([(root, ())])
        while todo:
            table, steps = todo.popleft()
            if table == target:
                return steps
            for other, i in adj[table]:
                if other not in seen and i != omit:
                    seen.add(other)
                    todo.append((other, (*steps, i)))
        return None

    links = {}
    for table in sorted(domain - {root}):
        steps = path(table)
        if steps is None:
            raise CompileError(f"{root} and {table} are not connected by relationships")
        if any(path(table, i) is not None for i in steps):
            raise CompileError(f"more than one path connects {root} and {table}")
        for i in steps:
            edge = graph[i]
            a, b = (edge[k] for k in _ENDS)
            if edge.get("kind") != "relationship" or edge.get("condition"):
                raise CompileError(f"the relationship between {a} and {b} does not join columns by equality")
            missing = {a, b} - domain
            if missing:
                extra = sorted(missing)[0]
                raise CompileError(f"{root} and {table} connect through {extra}, which the calculation does not use")
            links[i] = edge
    return root, links.values()


def _row_source(domain, graph, columns, physical, unit):
    root, links = _row_links(domain, graph)
    aliases = {root: "r0"}
    joins = []
    for edge in links:
        a, b = (edge[k] for k in _ENDS)
        if a in aliases and b in aliases:
            continue
        table = b if a in aliases else a
        alias = aliases[table] = f"r{len(aliases)}"
        pairs = [(left.lower(), right.lower()) for left, right in _edge_pairs(edge)]
        if any(x not in physical[a] or y not in physical[b] for x, y in pairs):
            raise CompileError(f"a relationship key between {a} and {b} cannot be placed on its table")
        on = " AND ".join(f"{aliases[a]}.{_legal(x)} = {aliases[b]}.{_legal(y)}" for x, y in pairs)
        joins.append(f"INNER JOIN {table} {alias} ON {on}")

    source = "__tableau_joined_rows"
    all_names = set().union(*(columns.get(t, set()) for t in domain))
    hints = list(unit.get("group_by_tables") or [])
    group = [(g, hints[i] if i < len(hints) else None) for i, g in enumerate(unit.get("group_by") or [])]
    filters = [(f["column"], f.get("table")) for f in unit.get("filters") or []
               if f.get("column") and _filter_reads_column(f)]
    preferred = {c.lower(): t for c, t in [*group, *filters] if t in domain}
    projected, names = {}, set()
    for t, name in sorted((t, c) for t in domain for c in physical.get(t, ())):
        preferred.setdefault(name, t)
        output = name if preferred[name] == t else f"__tableau_field_{len(projected)}"
        while output in names or (output != name and output in all_names):
            output += "_"
        projected[t, name] = output
        names.add(output)
    marker = "__tableau_measure_row"
    while marker in all_names or marker in names:
        marker += "_"
    values = [f"{aliases[t]}.{_legal(c)} AS {_legal(out)}" for (t, c), out in projected.items()]
    select = ", ".join([f"1 AS {marker}", *values])
    sql = f"SELECT {select}\nFROM {root} r0\n" + "\n".join(joins)

    graph_out = []
    for e in graph:
        a, b = (e[k] for k in _ENDS)
        if (a in domain) == (b in domain):
            if a not in domain:
                graph_out.append(e)
            continue
        if e.get("kind") != "relationship":
            graph_out.append({**e, "from_table": source if a in domain else a,
                              "to_table": source if b in domain else b})
            continue
        pairs = []
        for x, y in _edge_pairs(e):
            col_a = projected.get((a, x.lower())) if a in domain else x
            col_b = projected.get((b, y.lower())) if b in domain else y
            if not col_a or not col_b:
                raise CompileError(f"a relationship key between {a} and {b} cannot be placed on its table")
            pairs.append({"from_column": col_a, "to_column": col_b})
        graph_out.append({**e, "from_table": source if a in domain else a,
                          "to_table": source if b in domain else b, **pairs[0], "columns": pairs})

    def hint(c, t):
        if t in domain:
            if (t, c.lower()) in projected and projected[t, c.lower()] != c.lower():
                raise CompileError(f"the view uses [{c}] from more than one joined table")
            return source
        return t

    sub = dict(unit, group_by_tables=[hint(c, t) for c, t in group],
               filters=[{**f, "table": hint(f.get("column") or "", f.get("table"))}
                        if f.get("table") else f for f in unit.get("filters") or []])
    calculated = all_names - set().union(*(physical.get(t, set()) for t in domain))
    return sub, source, graph_out, {**columns, source: names | calculated | {marker}}, projected, sql, marker


def _guard_rows(toks, marker, shelf):
    """An unmatched dimension member has no row for the aggregate to read."""
    def guard(text):
        return f"IF [{marker}] = 1 THEN ({text}) END"

    if shelf:
        return guard(_text_of(toks))
    i, out = 0, []
    while i < len(toks):
        end, args = _aggregate(toks, i) if i + 1 < len(toks) else (None, [])
        if end is None or not args:
            out.append(toks[i][1])
            i += 1
            continue
        word = toks[i][1]
        args = [guard(_text_of(arg)) if index == 0 or word.upper() != "PERCENTILE" else _text_of(arg)
                for index, arg in enumerate(args)]
        out.append(f"{word}({', '.join(args)})")
        i = end + 1
    return " ".join(out)


def compile_tableau_rows(unit, rules, dialect, model, columns, formulas, graph, compile_leaf):
    """Compile each aggregate at its own grain, then join its answers on the view's keys."""
    tables = unit["warehouse_tables"]
    physical, _, homes, _ = model
    measures = unit.get("measures") or []
    planned, refused = [], []
    needs_plan = False
    related_view = bool(unit.get("group_by") or unit.get("filters")) and any(
        e.get("kind") == "relationship" and all(e[k] in tables for k in _ENDS) for e in graph)
    for m in measures:
        home = homes.get(m["name"].lower()) or tables[0]
        if m.get("formula_language") != _LANGUAGE and (m.get("formula") or not m.get("aggregation")):
            planned.append((m, home, None))
            continue
        try:
            plan = _plan(m, home, formulas, model)
            toks, fields, _, domains, special = plan
            changed = not special and (related_view or domains != {frozenset({tables[0]})} or
                      any(_column_ref(toks[i][1]).lower() != name for i, (_, name) in fields.items()))
            needs_plan |= changed
            planned.append((m, home, plan if changed or not special else None))
        except CompileError as exc:
            refused.append({"in_measure": m["name"], "construct": "Tableau row source", "why": str(exc)})
    if not needs_plan and not refused:
        return None

    parts, outer = [], {}
    for n, (m, home, plan) in enumerate(planned):
        try:
            if plan is None:
                leaves = [(m, [], {}, frozenset({home}))]
            else:
                toks, fields, spans, domains, _ = plan
                if len(domains) == 1:
                    leaves = [(m, toks, fields, next(iter(domains)))]
                else:
                    if unit.get("top_n") or any(f.get("stage") == "measure" for f in unit.get("filters") or []):
                        raise CompileError("a ranking or measure filter over aggregates of different tables")
                    leaves, expr, start = [], [], 0
                    for i, (a, b, domain) in enumerate(spans):
                        name = f"__tableau_{n}_part_{i}"
                        expr.extend(toks[start:a])
                        expr.append(("col", f"[{_measure_alias(name)}]"))
                        leaves.append((dict(m, name=name, aggregation="custom"), toks[a:b],
                                       {j - a: p for j, p in fields.items() if a <= j < b}, domain))
                        start = b
                    expr.extend(toks[start:])
                    outer[m["name"]] = compile_expression(_text_of(expr), _LANGUAGE, rules, "s", dialect)[0]
            local = []
            for leaf, toks, fields, domain in leaves:
                sub, use, cols, sql, marker = unit, graph, columns, None, None
                if toks and (len(domain) > 1 or (related_view and any(
                        e.get("kind") == "relationship" and domain.intersection(e[k] for k in _ENDS)
                        for e in graph))):
                    sub, source, use, cols, rename, sql, marker = _row_source(domain, graph, columns, physical, unit)
                else:
                    source = next(iter(domain))
                    rename = {}
                if toks:
                    toks = list(toks)
                    for i, p in fields.items():
                        toks[i] = ("col", f"[{rename.get(p, p[1])}]")
                    shelf = leaf.get("aggregation") not in (None, "", "none", "custom")
                    formula = _guard_rows(toks, marker, shelf) if marker else _text_of(toks)
                    leaf = dict(leaf, formula=formula, formula_language=_LANGUAGE)
                sub = dict(sub, measures=[leaf], warehouse_tables=[source, *[t for t in tables if t not in domain]],
                           join_graph=use)
                result = compile_leaf(sub, cols, use)
                if not result.sql or _measure_alias(leaf["name"]) not in _leaf_names(result, sub)[1]:
                    raise CompileError(result.reason or "its aggregate could not be compiled")
                if sql:
                    result.sql = _read_statements(result.sql, {source: sql})
                local.append((sub, result))
            parts.extend(local)
        except CompileError as exc:
            outer.pop(m["name"], None)
            refused.append({"in_measure": m["name"], "construct": "Tableau row source", "why": str(exc)})

    if not parts:
        return Result(reason="; ".join(f"measure {r['in_measure']!r}: {r['why']}" for r in refused),
                      untranslatable=refused)
    leaves = [m for sub, _ in parts for m in sub["measures"]]
    combined = dict(unit, measures=leaves)
    res = _joined_statements(combined, parts, rules, dialect)
    if res.sql and outer:
        keys, values = _leaf_names(res, combined)
        select = [f"s.{k}" for k in keys]
        for measure in measures:
            name = measure["name"]
            alias = _measure_alias(name)
            if name in outer:
                select.append(f"{outer[name]} AS {alias}")
            elif alias in values:
                select.append(f"s.{alias}")
        res.sql = f"SELECT {', '.join(select)}\nFROM (\n{res.sql}\n) s"
    if refused and res.sql:
        res.coverage = PARTIAL
        res.untranslatable += refused
        res.reason = "; ".join(s for s in [res.reason, *(f"measure {r['in_measure']!r}: {r['why']}"
                                                          for r in refused)] if s)
    return res
