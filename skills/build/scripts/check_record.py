"""Which execution evidence belongs to a definition and can be used."""
import hashlib
import json


def execution_binding(state, legacy):
    execution = state.get('execution') if isinstance(state, dict) else None
    warehouse = legacy.get('warehouse') if isinstance(legacy, dict) else None
    if isinstance(execution, dict) and execution:
        if (execution.get('kind') == 'warehouse' and 'binds' not in execution and isinstance(warehouse, dict)
                and warehouse.get('tool') == execution.get('tool') and warehouse.get('binds') in ('native', 'none')):
            return {**execution, 'binds': warehouse['binds']}
        return execution
    if isinstance(warehouse, dict) and warehouse.get('tool'):
        return {**warehouse, 'kind': 'warehouse', 'dialect': warehouse.get('dialect') or warehouse.get('kind')}
    return None


def source_id(binding):
    if not binding:
        return None
    kind = binding.get('kind')
    fields = ('dialect', 'tool') if kind == 'warehouse' else ('path', 'schema')
    data = [kind, *(binding.get(field) for field in fields)]
    return hashlib.sha256(json.dumps(data, separators=(',', ':')).encode()).hexdigest()[:24]


def current(check, revision, source=None):
    if not isinstance(check, dict) or check.get('definition_hash') != revision:
        return {}
    if check.get('source_id') is not None and check['source_id'] != source_id(source):
        return {}
    return check


def passed(check):
    if not isinstance(check, dict) or check.get('status') not in ('executed', 'example_executed') or check.get('errors'):
        return False
    composition = check.get('composition') or {}
    total = check.get('dashboard_total') or {}
    return (isinstance(composition, dict) and composition.get('status', 'executed') == 'executed'
            and isinstance(total, dict) and total.get('status') not in ('again', 'different'))
