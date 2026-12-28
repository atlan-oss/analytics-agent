# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Atlan Pte. Ltd.
"""Compare SQL row filters with the aliases resolved to their source columns."""
from sqlglot import exp
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers
from sqlglot.optimizer.scope import Scope, build_scope

from metrics_agent.lib import sqlshape
from metrics_agent.lib.metric_validation import read_query
from metrics_agent.lib.required_filters import column_origin


def single_total(sql, dialect):
    tree = read_query(sql, dialect)
    if (not isinstance(tree, exp.Select) or len(tree.selects) != 1 or tree.selects[0].is_star
            or any(tree.args.get(key) for key in ("group", "limit", "offset"))):
        return None
    return sqlshape.strip_comments(tree)


def terms(node):
    node = node.unnest()
    if isinstance(node, exp.And):
        yield from terms(node.this)
        yield from terms(node.expression)
    else:
        yield node


def signature(term, scope):
    if term.find(exp.Query):
        return None
    origins = []

    def replace(node):
        if not isinstance(node, exp.Column):
            return node
        origin = column_origin(node, scope, norm=str)
        origins.append(origin)
        return exp.column(f"c{len(origins)}")

    if isinstance(term, exp.In) and len(term.expressions) == 1:
        term = exp.EQ(this=term.this, expression=term.expressions[0])
    normalized = term.transform(replace)
    return None if None in origins else (normalized.sql(), tuple(origins))


def source_scopes(scope, visited):
    if id(scope) in visited:
        return
    visited.add(id(scope))
    yield scope
    for _, source in scope.selected_sources.values():
        if isinstance(source, Scope):
            yield from source_scopes(source, visited)


def predicates(tree, dialect):
    """Return None when a filter cannot be tied to its physical columns."""
    found = set()
    root = build_scope(normalize_identifiers(tree.copy(), dialect=dialect))
    if root is None:
        return None
    for scope in source_scopes(root, set()):
        query = scope.expression
        if scope.set_operation_scopes or query.args.get("limit") or query.args.get("offset"):
            return None
        clauses = [(key, query.args[key].this) for key in ("where", "having", "qualify") if query.args.get(key)]
        for join in query.args.get("joins") or []:
            if on := join.args.get("on"):
                clauses.extend((f"join {join.side} {join.kind}", item) for item in terms(on)
                               if not (isinstance(item, exp.EQ) and isinstance(item.this, exp.Column)
                                       and isinstance(item.expression, exp.Column) and item.this.table
                                       and item.expression.table and item.this.table != item.expression.table))
        for kind, clause in clauses:
            for term in terms(clause):
                key = signature(term, scope)
                if key is None:
                    return None
                found.add((kind, key))
    return found
