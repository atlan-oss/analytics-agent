# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Atlan Pte. Ltd.
"""Prove required member scope from common BI units and the exported SQL.

No vendor names or review prose participate. A captured member selection must constrain the
SQL, or an explicitly declared per-member variant must group on that member's source key.
Unproved scope stays held; a parser success alone is not a population proof.
"""

from decimal import Decimal, InvalidOperation

from sqlglot import exp, parse_one
from sqlglot.optimizer.scope import build_scope

from metrics_agent.lib import sqlshape


def required_filter_holds(queries, units):
    bi = [q for q in queries['objects'] if (q.get('provenance') or {}).get('lane') in ('bi', 'merged')]
    if not bi:
        return {}
    if units is None:
        raise ValueError('BI publication requires the completed source-unit scope evidence.')
    indexed = {u['unit_id']: u for u in units['units']}
    if len(indexed) != len(units['units']):
        raise ValueError('Source-unit scope evidence has duplicate identities.')
    held = {}
    for query in bi:
        unit_id = ((query.get('provenance') or {}).get('bi') or {}).get('unit_id')
        if unit_id not in indexed:
            raise ValueError('A BI query has no matching source-unit scope evidence.')
        unit = indexed[unit_id]
        required = [p for p in unit.get('parameters') or [] if p['kind'] == 'member']
        if not required:
            continue
        missing = _unproved(query['sql'], queries['dialect'], unit, required)
        if missing:
            held[query['vq_id']] = {'reason': 'required_filter_missing',
                'detail': 'Its SQL leaves out a filter its tile always applies, on ' + ', '.join(missing)}
    return held


def _norm(value):
    return str(value).strip('"`[]').casefold()


def _table_key(value, dialect=None):
    if isinstance(value, exp.Table):
        return tuple(_norm(p.name) for p in value.parts)
    if not value:
        return None
    try:
        return _table_key(parse_one(str(value), read=dialect, into=exp.Table))
    except Exception:
        return None


def _matches(actual, target, estate):
    if not actual or not target:
        return False
    if actual == target:
        return True
    short, long = sorted((actual, target), key=len)
    # A partially qualified name is evidence only when the declared estate resolves it
    # to exactly one table. A same-named column on a different joined table is no proof.
    choices = {t for t in estate if t and t[-len(short):] == short}
    return long[-len(short):] == short and len(choices) == 1 and target in choices


def _source_column(source, name, seen, norm):
    if isinstance(source, exp.Table):
        return tuple(norm(p.name) for p in source.parts), norm(name)
    key = (id(source), norm(name))
    if key in seen or not isinstance(source.expression, exp.Select):
        return None
    seen = seen | {key}
    projections = source.expression.expressions
    outer = getattr(source, 'outer_columns', []) or []
    if outer:
        positions = [i for i, c in enumerate(outer) if norm(c) == norm(name)]
        selected = [projections[i] for i in positions if i < len(projections)]
    else:
        selected = [p for p in projections if norm(p.alias_or_name) == norm(name)]
    if len(selected) == 1:
        column = selected[0].this if isinstance(selected[0], exp.Alias) else selected[0]
        return column_origin(column, source, seen, norm=norm) if isinstance(column, exp.Column) else None
    if not selected and len(projections) == 1 and projections[0].is_star:
        return column_origin(exp.column(name), source, seen, norm=norm)
    return None


def column_origin(column, scope, seen=frozenset(), *, norm=_norm):
    """Resolve an unambiguous column through transparent projections to its physical source."""
    if not isinstance(column, exp.Column) or column.is_star:
        return None
    sources = {norm(alias): source for alias, (_, source) in scope.selected_sources.items()}
    if column.table:
        source = sources.get(norm(column.table))
    else:
        source = next(iter(sources.values())) if len(sources) == 1 else None
    if source is None:
        return None
    result = _source_column(source, column.name, seen, norm)
    # Repeated source aliases (including a self-joined CTE) cannot establish which
    # occurrence the unit's unaliased physical member declaration intended.
    if result and sum(_source_column(s, column.name, seen, norm) == result for s in sources.values()) > 1:
        return None
    return result


def _text_key(node):
    """Power BI groups text without case or trailing spaces."""
    trimmed = node.this if isinstance(node, exp.Upper) else None
    if (isinstance(trimmed, exp.Trim) and str(trimmed.args.get('position')).upper() == 'TRAILING'
            and not trimmed.expression and isinstance(trimmed.this, exp.Column)):
        return trimmed.this
    return node


def _literal(node):
    if isinstance(node, exp.Null):
        return ('null', None)
    if isinstance(node, exp.Boolean):
        return ('boolean', bool(node.this))
    if isinstance(node, exp.Literal):
        if node.is_string:
            return ('text', node.this)
        try:
            number = Decimal(node.this)
            return ('number', number) if number.is_finite() else None
        except InvalidOperation:
            return None
    if isinstance(node, exp.Neg) and isinstance(node.this, exp.Literal):
        inner = _literal(node.this)
        return ('number', -inner[1]) if inner and inner[0] == 'number' else None
    return None


def _captured(value):
    if value is None:
        return ('null', None)
    if type(value) is bool:
        return ('boolean', value)
    if isinstance(value, str):
        return ('text', value)
    if type(value) in (int, float):
        number = Decimal(str(value))
        return ('number', number) if number.is_finite() else None
    return None


def _conjuncts(node):
    while isinstance(node, exp.Paren):
        node = node.this
    return _conjuncts(node.this) + _conjuncts(node.expression) if isinstance(node, exp.And) else [node]


def _selection(node, scope):
    if isinstance(node, exp.EQ):
        left, right = node.this, node.expression
        if not isinstance(left, exp.Column):
            left, right = right, left
        v = _literal(right)
        # SQL equality with NULL never binds a blank member.
        return (column_origin(left, scope), {v}) if v and v[0] != 'null' else (None, None)
    if isinstance(node, exp.In) and not node.args.get('query'):
        values = [_literal(v) for v in node.expressions]
        if values and all(v and v[0] != 'null' for v in values):
            return column_origin(node.this, scope), set(values)
    if isinstance(node, exp.Is) and isinstance(node.expression, exp.Null):
        return column_origin(node.this, scope), {('null', None)}
    return None, None


def _filter_values(f):
    if f.get('value_kind') == 'absent':
        return []
    op, raw = str(f.get('op', '')).lower(), f.get('value')
    if op in ('eq', '=') and raw is not None:
        return [raw]
    if op == 'in' and isinstance(raw, list) and raw:
        return raw
    if op == 'is' and raw is None:
        return [None]
    return []


def _selected(unit, parameter):
    column = parameter['column'].casefold()
    return any(str(f.get('column', '')).casefold() == column and _filter_values(f)
               for f in unit['filters'])


def _native_origins(name, unit, scope):
    sources = list(scope.selected_sources)
    if not unit.get('native_source') or (len(sources) != 1 and not unit.get('variant_of')):
        return set()
    # A variant may join the native query that supplies its member's output column.
    return {column_origin(exp.column(name, table=alias, quoted=True), scope) for alias in sources} - {None}


def _expected_values(filters, column, target, estate, dialect):
    expected = []
    for f in filters:
        if _norm(f.get('column', '')) != column:
            continue
        table = _table_key(f.get('table'), dialect) or (estate[0] if len(estate) == 1 else None)
        if not _matches(table, target, estate):
            continue
        values = [_captured(v) for v in _filter_values(f)]
        if values and all(v is not None for v in values):
            expected.append(set(values))
    return expected


def _proves(parameter, unit, scope, grouped, restrictions, estate, dialect):
    name = parameter['column']
    column = _norm(name)
    target = _table_key(parameter.get('table'), dialect) or (estate[0] if len(estate) == 1 else None)
    native_refs = _native_origins(name, unit, scope)

    def member(ref):
        return ref is not None and (ref in native_refs
                                    or (ref[1] == column and _matches(ref[0], target, estate)))

    if unit.get('variant_of') and column in {_norm(c) for c in unit['group_by']}:
        if any(member(ref) for ref in grouped):
            return True
    expected = _expected_values(unit['filters'], column, target, estate, dialect)
    return any(member(ref) and values in expected for ref, values in restrictions)


def _unproved(sql, dialect, unit, required):
    if not unit.get('variant_of'):
        absent = [p['column'] for p in required if not _selected(unit, p)]
        if absent:
            return absent

    missing = [p['column'] for p in required]
    try:
        scope = build_scope(sqlshape.parse(sql, dialect))
        if scope is None or not isinstance(scope.expression, exp.Select):
            return missing
        estate = [_table_key(t, dialect) for t in unit['warehouse_tables']]
        where = scope.expression.args.get('where')
        restrictions = [_selection(n, scope) for n in _conjuncts(where.this)] if where else []
        group = scope.expression.args.get('group')
        grouped = [column_origin(_text_key(g), scope) for g in group.expressions] if group else []
        return [p['column'] for p in required
                if not _proves(p, unit, scope, grouped, restrictions, estate, dialect)]
    except Exception:
        # Unsupported lineage or SQL syntax is unproved scope.
        return missing
