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


_REVERSE = {'gt': 'lt', 'gte': 'lte', 'lt': 'gt', 'lte': 'gte'}
_COMPLEMENT = {'gt': 'lte', 'gte': 'lt', 'lt': 'gte', 'lte': 'gt'}
_OPS = {'=': 'eq', '<>': 'neq', '!=': 'neq', 'ne': 'neq',
        '>': 'gt', '>=': 'gte', '<': 'lt', '<=': 'lte', 'ge': 'gte', 'le': 'lte',
        'not in': 'not_in', 'is_null': 'is', 'is not': 'is_not', 'not_null': 'is_not'}


def _predicates(op, values, negated):
    if not values or None in values:
        return ()
    if op in ('eq', 'neq', 'in', 'not_in') and all(v[0] != 'null' for v in values):
        return (('in', negated ^ (op in ('neq', 'not_in')), frozenset(values)),)
    if op in ('is', 'is_not') and values == [('null', None)]:
        return (('null', negated ^ (op == 'is_not')),)
    if op in _REVERSE and values[0][0] != 'null':
        return ((_COMPLEMENT[op] if negated else op, values[0]),)
    if op == 'between' and len(values) == 2 and all(v[0] != 'null' for v in values):
        return (('not_between', *values),) if negated else (('gte', values[0]), ('lte', values[1]))
    return ()


def _selection(node, scope):
    negated = False
    while isinstance(node, (exp.Not, exp.Paren)):
        negated ^= isinstance(node, exp.Not)
        node = node.this
    op, left = node.key, node.this
    if isinstance(node, exp.In) and not (node.args.get('query') or node.args.get('unnest')):
        values = node.expressions
    elif isinstance(node, exp.Between) and not node.args.get('symmetric'):
        values = [node.args['low'], node.args['high']]
    elif op in ('eq', 'neq', *_REVERSE, 'is'):
        right = node.expression
        if op != 'is' and not isinstance(left, exp.Column):
            left, right = right, left
            op = _REVERSE.get(op, op)
        values = [right]
    else:
        return []
    origin = column_origin(left, scope)
    return [(origin, p) for p in _predicates(op, [_literal(v) for v in values], negated)] if origin else []


def _filter_predicates(f):
    op, raw = str(f.get('op', '')).lower(), f.get('value')
    op = _OPS.get(op, op)
    negated = bool(f.get('negated'))
    if op == 'range' and isinstance(raw, dict) and not raw.keys() - {'min', 'max'}:
        low, high = raw.get('min'), raw.get('max')
        if low is not None and high is not None:
            op, raw = 'between', [low, high]
        elif low is not None:
            op, raw = 'gte', low
        elif high is not None:
            op, raw = 'lte', high
    if op in ('in', 'not_in', 'between') and isinstance(raw, list):
        return _predicates(op, [_captured(v) for v in raw], negated)
    if op in ('eq', 'neq', 'is', 'is_not', *_REVERSE):
        return _predicates(op, [_captured(raw)], negated)
    return ()


def _native_origins(name, unit, scope):
    sources = list(scope.selected_sources)
    if not unit.get('native_source') or (len(sources) != 1 and not unit.get('variant_of')):
        return set()
    # A variant may join the native query that supplies its member's output column.
    return {column_origin(exp.column(name, table=alias, quoted=True), scope) for alias in sources} - {None}


def _expected_predicates(filters, column, target, estate, dialect):
    expected = []
    for f in filters:
        if _norm(f.get('column', '')) != column or f.get('value_kind') == 'absent':
            continue
        table = _table_key(f.get('table'), dialect) or (estate[0] if len(estate) == 1 else None)
        if not _matches(table, target, estate):
            continue
        expected.append(_filter_predicates(f))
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
    expected = _expected_predicates(unit['filters'], column, target, estate, dialect)
    proven = {predicate for ref, predicate in restrictions if member(ref)}
    return bool(expected) and all(parts and proven.issuperset(parts) for parts in expected)


def _unproved(sql, dialect, unit, required):
    missing = [p['column'] for p in required]
    try:
        scope = build_scope(sqlshape.parse(sql, dialect))
        if scope is None or not isinstance(scope.expression, exp.Select):
            return missing
        estate = [_table_key(t, dialect) for t in unit['warehouse_tables']]
        where = scope.expression.args.get('where')
        restrictions = [part for node in _conjuncts(where.this) for part in _selection(node, scope)] if where else []
        group = scope.expression.args.get('group')
        grouped = [column_origin(_text_key(g), scope) for g in group.expressions] if group else []
        return [p['column'] for p in required
                if not _proves(p, unit, scope, grouped, restrictions, estate, dialect)]
    except Exception:
        # Unsupported lineage or SQL syntax is unproved scope.
        return missing
