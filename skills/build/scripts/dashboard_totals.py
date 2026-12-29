"""Plan and judge independent dashboard totals through the shared engine."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

sys.dont_write_bytecode = True

from context_state import digest
import check_record
import local_data


def engine_call(operation, data):
    if importlib.util.find_spec('metrics_agent'):
        from metrics_agent.dashboard import judge, totals

        if operation == 'totals':
            return totals(Path(data))
        outcomes = {}
        for key, pair in data.items():
            result = judge(pair['metric'], pair['dashboard'])
            if result['status'] == 'same':
                row, = pair['dashboard']['rows']
                result['dashboard'], = row.values() if isinstance(row, dict) else row
            outcomes[key] = result
        return outcomes
    runtime = local_data.locked_runtime
    command = runtime.command(Path(__file__), [operation])
    try:
        result = subprocess.run(command, env=runtime.environment(), input=json.dumps(data),
                                text=True, encoding='utf-8', errors='replace', capture_output=True, timeout=90)
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError('Could not start the dashboard formula check.') from None
    if result.returncode:
        raise ValueError('Could not plan or judge the dashboard formula checks.')
    return json.loads(result.stdout)


PLAN = 'dashboard-total-plan.json'
UNAVAILABLE = "Could not plan the dashboard formula check from this build's files."
CHANGED = 'You changed its rule, so it no longer has to match the dashboard.'
AGAIN = 'It gave another number than the dashboard. Compare it again with PROJECT check-dashboard.'
UNION = '\nUNION ALL\n'
MOST_SHOWN = 18000   # characters of SQL in one reply: more, and an agent's shell cuts it


class RequestError(ValueError):
    pass


def label(result):
    if result.get('status') == 'different':
        return "Differs from the dashboard's own formula: %s here, %s there" % (result['metric'], result['dashboard'])
    if result.get('status') == 'again':
        return AGAIN
    if result.get('status') == "can't be compared":
        return result.get('reason', '')
    if result.get('status') == 'unpaired':
        return "It gave another number than the dashboard, and now they can't be compared: " + result.get('reason', 'no matching number.')
    return ''


def record(check, result):
    run_status = check.pop('dashboard_run_status', None)
    if run_status:
        old_reason = label(check['dashboard_total'])
        check['errors'] = [error for error in check['errors'] if error != old_reason]
        if not check['errors']:
            check['status'] = run_status
    check['dashboard_total'] = result
    status = result['status']
    if status in ('different', 'again') or run_status and status != 'same' and result.get('reason') != CHANGED:
        error = label(result)
        if error not in check['errors']:
            check['errors'].append(error)
        check['dashboard_run_status'] = check['status']
        check['status'] = 'held'


def retry_total(prior):
    total = prior.get('dashboard_total') or {}
    if total.get('status') in ('different', 'again') or prior.get('dashboard_run_status'):
        return {'status': 'again'}
    return total


def after_edit(engine, prior, computed):
    total = retry_total(prior)
    if total.get('status') == 'again':
        return total
    if not prior or prior.get('errors') or total == {'status': 'unpaired'} or not from_dashboard(engine):
        return None
    return {'status': 'unpaired', 'reason': CHANGED} if computed else total


def revisions(checks):
    return {key: [check.get('definition_hash'), check['query_id']] if check.get('query_id') else check.get('definition_hash')
            for key, check in checks.items()
            if key.startswith('metric:') and isinstance(check, dict) and check.get('status') != 'schema_checked'}


def unavailable(reason):
    return {'status': "can't be compared", 'reason': reason}


def from_dashboard(engine):
    """Whether a dashboard went into this build. Without one there is nothing to compare, and nothing to say about it."""
    try:
        return all((engine / name).is_file() for name in ('bi_facts.json', 'metric_cards.json'))
    except (OSError, TypeError):
        return False


def waiting(check):
    total = check.get('dashboard_total') or {}
    return total.get('status') == 'again' or check_record.passed(check) and not total


def pairs_for(items, engine, compose):
    try:
        plan = engine_call('totals', str(engine))
    except Exception:  # This worker is optional, including when an older build lacks one of its inputs.
        return {}, dict.fromkeys(items, unavailable(UNAVAILABLE))
    planned = {entry['source_id']: entry for group in ('pairs', 'unpaired') for entry in plan[group]}
    pairs, outcomes = {}, {}
    for key, item in items.items():
        pair = planned.get(item['body'].get('source_id'))
        if not pair:
            outcomes[key] = {'status': 'unpaired'}
        elif 'reason' in pair:
            outcomes[key] = {'status': 'unpaired', 'reason': pair['reason']}
        else:
            definition = item['body']['definition']
            if definition['dialect'] == plan['dialect'] and compose(definition) == pair['metric_sql']:
                pairs[key] = {'metric': pair['metric_sql'], 'dashboard': pair['dashboard_sql']}
            else:
                outcomes[key] = {'status': 'unpaired', 'reason': 'The metric changed after the dashboard pair was planned.'}
    return pairs, outcomes


def judge_pairs(pairs):
    if pairs:
        try:
            return engine_call('judge', pairs)
        except Exception:  # A failed comparison worker must leave the regular checks usable.
            return dict.fromkeys(pairs, unavailable('Could not judge the dashboard formula results.'))
    return {}


def group_sql(queries):
    groups, group, size = [], [], 0
    for key, sql in queries.items():
        if group and (len(group) == 25 or size + len(UNION) + len(sql) > 12000):
            groups.append(group)
            group, size = [], 0
        size += (len(UNION) if group else 0) + len(sql)
        group.append(key)
    return groups + [group] if group else groups


def warehouse_rows(result, group):
    rows = result.get('rows') if isinstance(result, dict) and not result.get('error') else None
    if not isinstance(rows, list) or len(rows) != len(group):
        return {}
    pairs = {}
    for row in rows:
        if isinstance(row, dict):
            cols = {name.lower(): value for name, value in row.items()}
            row = [cols.get(name) for name in ('id', 'metric', 'dashboard')]
        if not isinstance(row, list) or len(row) != 3 or not isinstance(row[0], str) or row[0] in pairs:
            return {}
        ident, metric, dashboard = row
        pairs[ident] = {'metric': {'rows': [[metric]]}, 'dashboard': {'rows': [[dashboard]]}}
    return pairs if pairs.keys() == set(group) else {}


def warehouse(project, request, plan, outcomes, binding):
    queries = plan['queries']
    plan_id = digest(plan)
    results = request.get('results', {})
    groups = plan['groups']
    if 'results' in request and (
            request.get('plan_id') != plan_id or not isinstance(results, dict)
            or not results.keys() <= {str(index) for index in range(1, len(groups) + 1)}):
        raise RequestError('Use the current plan_id and statement numbers from PROJECT check-dashboard -.')
    statements, retry, judged = {}, [], {}

    def split_or_record(group, reason):
        if len(group) == 1:
            outcomes[queries[group[0]]['key']] = unavailable(reason)
        else:
            half = len(group) // 2
            retry.extend((group[:half], group[half:]))

    for index, group in enumerate(groups, 1):
        key = str(index)
        if key not in results:
            retry.append(group)
        elif rows := warehouse_rows(results[key], group):
            judged.update(rows)
        else:
            result = results[key]
            reason = ('A query failed on the warehouse.' if isinstance(result, dict) and result.get('error') else
                      'The warehouse did not return one row with both totals for each metric.')
            split_or_record(group, reason)

    for group in retry:
        try:
            statement = project.warehouse_sql({'sql': UNION.join(queries[ident]['sql'] for ident in group)}, execution=binding)
        except ValueError:
            statement = {}
        if statement.get('status') == 'execute_in_host':
            statements[str(len(statements) + 1)] = (group, statement)
        else:
            split_or_record(group, 'The comparison could not be sent to the read-only warehouse tool.')

    outcomes.update({queries[ident]['key']: result for ident, result in judge_pairs(judged).items()})
    plan['groups'] = [group for group, _ in statements.values()]
    plan['queries'] = {ident: queries[ident] for group in plan['groups'] for ident in group}
    return {key: statement for key, (_, statement) in statements.items()}


def compare(project, request, engine, compose, candidates, state):
    path, plan_path = (project.context / name for name in ('candidate-checks.json', PLAN))
    dashboard = from_dashboard(engine)
    items = {item['key']: item for item in candidates if item['kind'] == 'metric' and waiting(item['check'])
             and (dashboard or (item['check'].get('dashboard_total') or {}).get('status') == 'again')}
    binding = digest(state)
    current = revisions({item['key']: item['check'] for item in candidates if item['check']})
    statements, outcomes = {}, {}
    if items and state:
        if state['kind'] == 'warehouse':
            plan = project.read(plan_path) if plan_path.is_file() else {}
            pending = {query['key'] for query in plan.get('queries', {}).values()}
            if not (plan.get('revisions') == current and plan.get('binding') == binding and pending == items.keys()):
                pairs, outcomes = pairs_for(items, engine, compose)
                queries = {}
                for number, (key, pair) in enumerate(pairs.items(), 1):
                    ident = 'm%d' % number
                    sql = "SELECT '%s' AS id, (%s\n) AS metric, (%s\n) AS dashboard" % (ident, pair['metric'], pair['dashboard'])
                    queries[ident] = {'key': key, 'sql': sql}
                plan = {'revisions': current, 'binding': binding, 'queries': queries,
                        'groups': group_sql({ident: query['sql'] for ident, query in queries.items()})}
            statements = warehouse(project, request, plan, outcomes, state)
            project.write(plan_path, plan)
        else:
            pairs, outcomes = pairs_for(items, engine, compose)
            results = {}
            for key, pair in pairs.items():
                try:
                    metric, dashboard = local_data.call_batch(state, [{'sql': sql, 'limit': 2} for sql in pair.values()])
                except local_data.DataError:
                    metric, dashboard = {'error': 'Query failed.'}, {}
                results[key] = {'metric': metric, 'dashboard': dashboard}
            outcomes.update(judge_pairs(results))
    elif items:
        outcomes = dict.fromkeys(items, unavailable('No connection was recorded for the dashboard formula check.'))

    if outcomes:
        with project.store.lock():
            checks = project.read(path) if path.exists() else {}
            latest = project.execution_binding()
            outcomes = {key: result for key, result in outcomes.items()
                        if check_record.source_id(latest) == check_record.source_id(state)
                        and (check := check_record.current(checks.get(key), items[key]['definition_hash'], latest))
                        and check.get('query_id') == items[key]['check'].get('query_id') and waiting(check)}
            for key, result in outcomes.items():
                record(checks[key], result)
            if outcomes:
                project.write(path, checks)
    if statements:
        shown, size = {}, 0
        for key, statement in statements.items():
            size += len(statement['sql'])
            if shown and size > MOST_SHOWN:
                break
            shown[key] = statement
        return {'status': 'execute_in_host', 'done': False, 'statements': shown, 'more_after_these': len(statements) - len(shown),
                'plan_id': digest(plan), 'next': 'Run each numbered statement through the recorded read-only tool. Send the plan_id and results '
                        'to PROJECT check-dashboard -, with rows or an error under each statement number.'}
    return {'status': 'ok', 'done': True, 'dashboard_totals': outcomes, 'next': 'The dashboard formula check is done.'}


if __name__ == '__main__':
    print(json.dumps(engine_call(sys.argv[1], json.load(sys.stdin)), ensure_ascii=False, default=str))
