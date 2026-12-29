"""The dashboard page: a tile for each of the run's metrics and its charts, every number a query's result.

Every Codex dashboard step of the earlier review's scenario rounds had the model write its own build script and its own SQL from
the metric cards (in /tmp, in `.atlan-analytics/`, or in the run folder: final round 5, `build_dashboard.py`): the page
is the same work every time, so a tool does it. Each tile is the metric's own statement (its formula over its source and
mandatory filters, as its check runs it). When the metrics came from a report, each of its charts is drawn from the saved query
that was made and tested for it. A breakdown that the request names groups a metric by one of its declared dimensions. What can't be
drawn is returned with its reason, so that the person hears of it.
"""
from datetime import date
import html
import json
import re
from pathlib import Path

import check_record
from context_state import digest

PLACEHOLDER = re.compile(r'\{\{\s*([A-Za-z_][A-Za-z_0-9]*)\s*\}\}')
CURRENCY = {'GBP': '£', 'USD': '$', 'EUR': '€', 'JPY': '¥', 'INR': '₹'}
BREAKDOWN_ROWS = 30
FETCH_ROWS = 500
PERIOD = re.compile(r'\d{4}(?:-(?:\d{2}(?:-\d{2})?|Q[1-4]))?')


class PageError(ValueError):
    pass


def _from(definition):
    """The FROM clause the metric's statement uses (the card's source, aliased as it names itself)."""
    source = definition.get('source') or {}
    frm = str(source.get('sql') or '').strip() or str(source.get('table') or source.get('entity') or '').strip()
    if frm.startswith('(') and frm.endswith(')') and source.get('alias'):
        frm += ' AS "%s"' % str(source['alias']).replace('"', '""')
    return frm


def _filters(definition):
    """The metric's own conditions. One that holds an OR gets brackets, or the next AND would bind to half of it."""
    found = [str(f).strip() for f in definition.get('mandatory_filters') or [] if str(f).strip()]
    return ['(%s\n)' % f if '--' in f else '(%s)' % f if re.search(r'\bOR\b', f, re.I) else f for f in found]


def tile_sql(definition):
    formula = str(definition.get('formula') or '').strip()
    frm = _from(definition)
    if not formula or not frm:
        return ''
    filters = _filters(definition)
    return 'SELECT %s AS "value"\nFROM %s' % (formula, frm) + ('\nWHERE ' + '\n  AND '.join(filters) if filters else '')


def _spaced(sql):
    """One space wherever the SQL has any, except inside quotes."""
    return re.sub(r"""('(?:[^']|'')*'|"(?:[^"]|"")*")|\s+""", lambda m: m[1] or ' ', str(sql)).strip()


def breakdown_sql(definition, dimension, order):
    """The metric's statement grouped by one of its declared dimensions, with the join that dimension declares unless the
    source already has it. A left join, so that the rows add up to the metric's own number."""
    formula, frm = str(definition.get('formula') or '').strip(), _from(definition)
    join = ''
    if dimension.get('required_join'):
        found = next((j for j in definition.get('joins') or [] if j.get('name') == dimension['required_join']), None)
        if not found or not found.get('to') or not found.get('sql'):
            raise PageError('The dimension "%s" needs the join "%s", which its metric does not declare. Choose another '
                            'dimension.' % (dimension['name'], dimension['required_join']))
        same = r'(?i:\bJOIN)\s+%s\s+(?i:ON)\s+\(?\s*%s\s*\)?\s*(?=$|,|(?i:(?:(?:NATURAL|LEFT|RIGHT|FULL|INNER|CROSS|OUTER)\s+)*JOIN\b))' % (
            re.escape(_spaced(found['to'])), re.escape(_spaced(found['sql'])))
        if re.search(same, _spaced(frm)):
            pass   # the source has this very join
        elif re.search(r'\bJOIN\s+%s(?!\w)' % re.escape(_spaced(found['to'])), _spaced(frm), re.I):
            # The same table for another role, such as the buyer where this is the seller: the total fits, and the names are wrong.
            raise PageError('The metric already joins %s in another way, so "%s" could name the wrong rows. Choose another dimension.'
                            % (found['to'], dimension['name']))
        else:
            join = '\nLEFT JOIN %s ON %s' % (found['to'], found['sql'])
    filters = _filters(definition)
    return ('SELECT %s AS "label", %s AS "value"\nFROM %s%s' % (dimension['sql'], formula, frm, join)
            + ('\nWHERE ' + '\n  AND '.join(filters) if filters else '')
            + '\nGROUP BY 1\nORDER BY 2 %s' % ('ASC' if order == 'asc' else 'DESC'))


def bind(sql, definition, kind):
    """Trident placeholders as the local engine's own bindings, each with the default the source declares."""
    needed = set(PLACEHOLDER.findall(sql))
    defaults = {p['name']: p['default'] for p in (definition.get('source') or {}).get('parameters', []) if 'default' in p}
    missing = sorted(needed - defaults.keys())
    if missing:
        raise PageError('needs a value for ' + ', '.join(missing))
    marker = '$' if kind == 'duckdb' else ':'
    return PLACEHOLDER.sub(lambda m: marker + m.group(1), sql), {k: defaults[k] for k in needed}


def today():
    return date.today().isoformat()


def numeric(value):
    """A number as one: DuckDB and warehouses send exact decimals as text."""
    if isinstance(value, str) and re.fullmatch(r'-?\d+(\.\d+)?', value.strip()):
        return float(value) if '.' in value else int(value)
    return value


def short(text):
    """The first sentence of a description: what the number counts."""
    text = ' '.join(str(text or '').split())
    found = re.match(r'.{20,}?[.!?](?=\s+[A-Z]|$)', text)
    return found[0] if found else text


def _under_way(label):
    """A day, month, quarter or year that isn't over."""
    now = today()
    if len(label) == 7 and 'Q' in label:
        return label >= '%s-Q%d' % (now[:4], (int(now[5:7]) + 2) // 3)
    return label >= now[:len(label)]


def chart_rows(rows, unit, order=None):
    """(the rows to draw, how many there are). Periods stay in their order, everything else goes by size."""
    found = [{'label': 'No name' if r[0] is None else str(r[0]), 'value': numeric(r[1])} for r in rows]
    found = [r for r in found if isinstance(r['value'], (int, float)) and not isinstance(r['value'], bool)]
    periods = bool(found) and all(PERIOD.fullmatch(r['label']) for r in found)
    if periods:
        kept = sorted(found, key=lambda r: r['label'])[-BREAKDOWN_ROWS:]
    else:
        kept = sorted(found, key=lambda r: r['value'], reverse=order != 'asc')[:BREAKDOWN_ROWS]
    return [{**r, 'shown': fmt(r['value'], unit), **({'note': 'not over yet'} if periods and _under_way(r['label']) else {})} for r in kept], len(found)


def fmt(value, unit):
    """A value as the page shows it. Geometry aside, the page shows nothing a query did not return: a fraction reads as
    its percentage, money to the penny it came back with."""
    value = numeric(value)
    if value is None:
        return 'No value'
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return str(value)
    unit = re.sub(r'^currency\b *', '', str(unit or ''))   # money, and the data doesn't say which
    if unit.lower() in ('fraction', 'ratio', 'share') or 0 <= value <= 1 and re.match(r'(fraction|ratio|share)\b', unit, re.I):
        return '%.1f%%' % (value * 100)
    sign = '-' if value < 0 else ''
    number = abs(value)
    text = '{:,.0f}'.format(number) if float(number).is_integer() else '{:,.2f}'.format(number)
    if re.fullmatch(r'[A-Z]{3}', unit):
        return sign + (CURRENCY.get(unit) or unit + ' ') + text
    return sign + text + (' ' + unit if unit and unit.lower() not in ('number', 'count', 'decimal', 'integer') else '')


def _link(name, links):
    url = (links or {}).get(name)
    return url if isinstance(url, str) and re.fullmatch(r'https://[^\s"<>]+', url) else None


def _chart(chart):
    e, rows = html.escape, chart['rows']
    top = max([abs(r['value']) for r in rows] or [1]) or 1
    low = min([r['value'] for r in rows] + [0])
    high = max([r['value'] for r in rows] + [0])
    span = (high - low) or top
    lines = []
    for r in rows:
        # Widths are geometry only: the bar's length, never a number shown. An amount follows its bar, so it can't lie on it.
        before = (min(r['value'], 0) - low) / span
        lines.append('<div class="row"><span class="lab">%s%s</span><span class="track"><i style="width:calc((100%% - 7em) * %.4f)"></i>'
                     '<b class="bar%s" style="width:calc((100%% - 7em) * %.4f)"></b><span class="num">%s</span></span></div>' % (
                         e(r['label']), ' <small>%s</small>' % e(r['note']) if r.get('note') else '', before,
                         ' neg' if r['value'] < 0 else '', abs(r['value']) / span, e(r['shown'])))
    if not rows:
        lines.append('<p>No rows.</p>')
    more = '<p class="says">%d of %s are shown.</p>' % (len(rows), chart['of']) if chart['of'] != len(rows) else ''
    table = ''.join('<tr><td>%s</td><td class="r">%s</td></tr>' % (e(r['label']), e(r['shown'])) for r in rows)
    return ('<section><h2>%s</h2>%s<div class="chart">%s</div>%s<details><summary>As a table</summary><table><thead><tr><th>%s</th>'
            '<th class="r">%s</th></tr></thead><tbody>%s</tbody></table></details></section>') % (
        e(chart['title']), '<p class="says">%s</p>' % e(chart['says']) if chart.get('says') else '', ''.join(lines), more,
        e(chart['by']), e(chart['metric'] or 'Value'), table)


def render(title, tiles, charts):
    e = html.escape
    cards, full = [], []
    for t in tiles:
        name = '<a href="%s">%s</a>' % (e(t['link']), e(t['metric'])) if t.get('link') else e(t['metric'])
        says = short(t.get('description'))
        cards.append('<article class="tile"><h3>%s</h3><div class="value">%s</div>%s</article>' % (
            name, e(t['shown']), '<p>%s</p>' % e(says) if says else ''))
        if ' '.join(str(t.get('description') or '').split()) != says:
            full.append('<dt>%s</dt><dd>%s</dd>' % (e(t['metric']), e(t['description'])))
    rules = '<details class="rules"><summary>How each number is counted</summary><dl>%s</dl></details>' % ''.join(full) if full else ''
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, '
            'initial-scale=1"><meta name="generator" content="atlan-analytics dashboard-page"><title>%s</title><style>'
            ':root{--bg:#fff;--fg:#1f2328;--muted:#5b616b;--card:#f6f7f9;--line:#e3e6ea;--bar:#2a5bd7;--neg:#c2410c}'
            '@media (prefers-color-scheme:dark){:root{--bg:#18191b;--fg:#e8e9eb;--muted:#a1a6ad;--card:#222326;'
            '--line:#33353a;--bar:#7aa2ff;--neg:#fb923c}}'
            'body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.45 system-ui,-apple-system,sans-serif}'
            'main{max-width:1080px;margin:0 auto;padding:24px 16px}h1{font-size:24px;margin:0 0 20px}'
            'h2{font-size:17px;margin:0}.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:12px}'
            '.tile{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px}'
            '.tile h3{font-size:13px;font-weight:600;color:var(--muted);margin:0 0 6px}.tile a{color:inherit}'
            '.value{font-size:24px;font-weight:650}.tile p,.says,dd,small,summary,footer{font-size:13px;color:var(--muted)}.tile p{margin:8px 0 0}'
            '.charts{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%%,440px),1fr));gap:12px;margin-top:12px}'
            'section{border:1px solid var(--line);border-radius:10px;padding:16px;min-width:0}.says{margin:4px 0 0}.chart{margin:14px 0 10px}'
            '.row{display:grid;grid-template-columns:minmax(0,38%%) minmax(0,1fr);gap:10px;align-items:center;font-size:13px;margin:7px 0}'
            '.lab{overflow-wrap:anywhere}.track{display:flex;align-items:center}.bar{height:16px;min-width:2px;border-radius:3px;background:var(--bar)}'
            '.bar.neg{background:var(--neg)}.num{margin-left:6px;color:var(--muted);white-space:nowrap}'
            'summary{cursor:pointer}table{border-collapse:collapse;width:100%%;margin-top:8px;font-size:13px}'
            'td,th{border-bottom:1px solid var(--line);padding:6px 8px;text-align:left}.r{text-align:right}'
            '.rules{margin-top:20px}dt{font-weight:600;margin-top:10px}dd{margin:2px 0 0}footer{margin-top:20px}'
            '</style></head><body><main><h1>%s</h1><div class="grid">%s</div>%s%s<footer>Numbers from %s. The page does not update by itself.'
            '</footer></main></body></html>') % (
        e(title), e(title), ''.join(cards), '<div class="charts">%s</div>' % ''.join(map(_chart, charts)) if charts else '', rules, today())


def not_built(project):
    """Tiles of the report's own pages that no saved query stands for: the build couldn't read them."""
    path = project.context / 'queries.json'
    made = {}
    for q in project.read(path) if path.exists() else []:
        marks = ((q.get('definition') or {}).get('extensions') or {}).get('metrics_agent') or {}
        unit = str((((marks.get('evidence') or {}).get('provenance') or {}).get('bi') or {}).get('unit_id') or '')
        made.setdefault(unit.rsplit('::', 1)[0], set()).add(unit)
    found = []
    for fragment in sorted(project.root.glob('*/fragments/*.widget.json'))[:500]:
        tile = project.read(fragment)
        unit = str(tile.get('unit_id') or '')
        page = made.get(unit.rsplit('::', 1)[0])
        if page and unit not in page:
            found.append({'title': str(tile.get('title') or unit.rsplit('::', 1)[-1]), 'reason': 'the build could not turn it into SQL'})
    return found


def _counts(definition):
    """What decides a metric's number."""
    return [definition.get(k) for k in ('formula', 'source', 'mandatory_filters', 'joins')]


def report_charts(project, metrics):
    """The charts of the report that the metrics came from: each a saved query made for one visual, with its breakdown."""
    path = project.context / 'queries.json'
    queries = project.read(path) if path.exists() else []
    export = project.root / 'engine-export' / 'metrics.json'
    first = {m.get('name'): _counts(m.get('definition') or {}) for m in (project.read(export) if export.exists() else metrics)}
    marks = lambda x: ((x.get('definition') or {}).get('extensions') or {}).get('metrics_agent') or {}   # noqa: E731
    metric_of = {vq: m for m in metrics for vq in marks(m).get('derived_from') or []}
    # Which rows count. A HAVING only drops the empty bars.
    rows_of = lambda x: sorted({json.dumps([f.get(k) for k in ('column', 'op', 'value', 'negated')], default=str) for f in x.get('filters') or []   # noqa: E731
                                if isinstance(f, dict) and f.get('stage') != 'having'})
    evidence = {marks(q).get('vq_id'): marks(q).get('evidence') or {} for q in queries}

    def by(x):
        """What its rows are broken down by. `group_by` also names a grouping deep inside a total's SQL; the result's columns don't."""
        columns = (x.get('witness') or {}).get('columns')
        return columns[:-1] if columns else x.get('group_by') or []

    charts = []
    for q in queries:
        vq = marks(q).get('vq_id')
        seen, m = evidence.get(vq) or {}, metric_of.get(vq)
        lane = seen.get('provenance') or {}
        if lane.get('lane') != 'bi' or not by(seen):
            continue
        definition = (m or {}).get('definition') or {}
        # A total of the same metric without a breakdown: with the same filters, the chart has none of its own.
        plain = any(not by(evidence.get(o) or {}) and rows_of(evidence.get(o) or {}) == rows_of(seen)
                    for o in marks(m or {}).get('derived_from') or [] if o in evidence)
        charts.append({'key': 'sql_query:' + str(q.get('name')), 'title': str((lane.get('bi') or {}).get('visual') or q.get('name')),
                       'sql': (q.get('definition') or {}).get('sql'), 'definition': q.get('definition') or {}, 'metric': m, 'by': by(seen),
                       'says': short(m.get('description')) if m and plain else short(q.get('description')), 'own_filter': not plain,
                       'changed': bool(m) and first.get(m.get('name'), _counts(definition)) != _counts(definition)})
    return charts


def build(project, request, execute, keep):
    """The page's tiles and charts from the run's metrics. `execute(sql, parameters, limit)` runs one statement on
    the run's local data; `keep(result)` keeps its rows in the run. On a warehouse the host's read-only tool runs the
    statements this returns, and the same request comes back with their rows as `results`. Writes the page into the
    working folder when the request names a file, and returns what it shows."""
    if not isinstance(request, dict):
        raise PageError('Send a JSON object: {"title", "breakdowns": [{"metric", "by", "order", "title"}], "file", "links"}.')
    metrics = project.read(project.context / 'metrics.json') if (project.context / 'metrics.json').exists() else []
    if not metrics:
        raise PageError('This run has no metrics yet: build them before the dashboard.')
    by_name = {m.get('name'): m for m in metrics}
    binding = project.execution_binding() or {}
    kind = binding.get('kind')
    if kind not in ('duckdb', 'sqlite', 'warehouse'):
        raise PageError('This run has no data to query yet: bind its database or record its warehouse first.')
    path = project.context / 'candidate-checks.json'
    checks = project.read(path) if path.exists() else {}

    def held(m, key='metric:'):
        """Why this metric is held back, or ''. Its number is one that the build itself doesn't stand behind."""
        check = check_record.current(checks.get(key + str(m.get('name'))), digest(m.get('definition') or {}), binding)
        return '' if not check or check_record.passed(check) or check.get('status') == 'schema_checked' and not check.get('errors') else \
            'held back: ' + next(iter(check.get('errors') or []), 'its check did not pass')

    statements = []   # (key, sql, parameters, limit), or the reason a tile's statement cannot be made
    for m in metrics:
        definition = m.get('definition') or {}
        try:
            if held(m):
                raise PageError(held(m))
            sql = tile_sql(definition)
            if not sql:
                raise PageError('has no formula or source')
            statements.append(('metric:' + str(m.get('name')),) + _bound(sql, definition, kind) + (2,))
        except PageError as exc:
            statements.append(('metric:' + str(m.get('name')), None, str(exc), 0))
    asked = request.get('breakdowns') if request.get('breakdowns') is not None else [request['breakdown']] if request.get('breakdown') else []
    if not isinstance(asked, list):
        raise PageError('Send "breakdowns" as a list of {"metric", "by", "order", "title"}.')
    charts, not_drawn = [], not_built(project)

    def broken_down(m, dimension, order, title, says=None):
        definition = m.get('definition') or {}
        charts.append({'title': title, 'metric': m.get('name'), 'by': dimension['name'], 'order': order, 'says': says or short(m.get('description')),
                       'unit': (definition.get('output') or {}).get('unit')})
        statements.append(('chart:%d' % len(charts),) + _bound(breakdown_sql(definition, dimension, order), definition, kind) + (FETCH_ROWS,))

    for one in asked:
        if not isinstance(one, dict) or one.get('metric') not in by_name:
            raise PageError('Name the breakdown\'s metric as the run names it: ' + ', '.join(sorted(map(str, by_name))) + '.')
        m = by_name[one['metric']]
        if held(m):
            raise PageError('"%s" is %s' % (one['metric'], held(m)))
        dims = {d.get('name'): d for d in (m.get('definition') or {}).get('dimensions') or [] if d.get('sql')}
        if one.get('by') not in dims:
            raise PageError('Break "%s" down by one of its dimensions: %s.' % (one['metric'], ', '.join(sorted(dims)) or 'it declares none'))
        if one.get('order', 'desc') not in ('asc', 'desc'):
            raise PageError('Give "order" as "asc" (smallest first, such as the jobs that lost most) or "desc".')
        broken_down(m, dims[one['by']], one.get('order', 'desc'), str(one.get('title') or '%s by %s' % (one['metric'], one['by'])))
    given = {(c['metric'], c['by']) for c in charts}
    for chart in report_charts(project, metrics):
        m = chart['metric']
        dims = [d for d in ((m or {}).get('definition') or {}).get('dimensions') or [] if d.get('sql')]
        same = next((d for d in dims if str(d['sql']).split('.')[-1].strip('"`[] ').lower() == str(chart['by'][0]).lower()), None)
        why = held({'name': chart['key'].split(':', 1)[1], 'definition': chart['definition']}, 'sql_query:') or (held(m) if m else '')
        if same and (m.get('name'), same['name']) in given and not chart['own_filter']:
            continue
        if why:
            not_drawn.append({'title': chart['title'], 'reason': why})
        elif len(chart['by']) > 1:
            not_drawn.append({'title': chart['title'], 'reason': 'it is broken down by %s at once, and this page draws one' % ' and '.join(map(str, chart['by']))})
        elif not chart['changed']:
            charts.append({'title': chart['title'], 'metric': (m or {}).get('name'), 'by': same['name'] if same else str(chart['by'][0]), 'says': chart['says'],
                           'unit': (((m or {}).get('definition') or {}).get('output') or {}).get('unit'), 'report': True})
            statements.append(('chart:%d' % len(charts),) + _bound(chart['sql'], chart['definition'], kind) + (FETCH_ROWS,))
        elif same and not chart['own_filter']:
            broken_down(m, same, 'desc', chart['title'])
        else:
            not_drawn.append({'title': chart['title'], 'reason': 'its rule was changed since, and the chart counts something of its own beside it'})
    results = {}
    if kind == 'warehouse':
        given = request.get('results') if isinstance(request.get('results'), dict) else {}
        due = [s for s in statements if s[1] is not None and s[0] not in given]
        if due:
            return {'status': 'run_on_warehouse',
                    'statements': [{'key': k, 'sql': q, 'parameters': p, 'limit': n} for k, q, p, n in due],
                    'next': 'Run each statement once with the recorded read-only tool (%s), binding each {{parameter}} '
                            'natively, then send this same request again with "results": {"<key>": {"rows": [[...]]}} '
                            'for every key, the rows as the tool returned them, or {"error": "<why>"}.'
                            % binding.get('tool', 'the warehouse query tool')}
        for key, _sql, _p, _n in statements:
            got = given.get(key)
            if isinstance(got, dict) and isinstance(got.get('rows'), list):
                results[key] = {'rows': got['rows']}
                keep(results[key])
            elif key in given:
                results[key] = {'error': str((got or {}).get('error') if isinstance(got, dict) else got)[:200]}
    else:
        for key, sql, parameters, limit in statements:
            if sql is None:
                continue
            try:
                results[key] = execute(sql, parameters, limit)
                keep(results[key])
            except Exception as exc:   # noqa: BLE001 - what will not run is named, the rest is drawn
                results[key] = {'error': str(exc)[:200]}
    tiles, failed = [], []
    for (key, sql, why, _n), m in zip(statements, metrics):
        definition = m.get('definition') or {}
        unit = (definition.get('output') or {}).get('unit')
        got = results.get(key, {'error': why if sql is None else 'no result'})
        rows = got.get('rows') or []
        tile = {'metric': m.get('name'), 'description': m.get('description') or '', 'unit': unit,
                'link': _link(m.get('name'), request.get('links')),
                'value': rows[0][0] if rows and rows[0] else None}
        if 'error' in got:
            failed.append({'metric': m.get('name'), 'reason': got['error']})
        tile['shown'] = 'Not available' if 'error' in got else fmt(tile['value'], unit)
        tiles.append(tile)
    drawn = []
    for n, chart in enumerate(charts, 1):
        got = results.get('chart:%d' % n) or {'error': 'no result'}
        rows = got.get('rows') or []
        if 'error' in got and not chart.get('report'):
            raise PageError('The breakdown did not run: ' + got['error'])
        if 'error' in got or any(len(r) != 2 for r in rows):
            not_drawn.append({'title': chart['title'], 'reason': got.get('error') or 'it shows more than one number for each %s, and this page draws one' % chart['by']})
            continue
        kept, of = chart_rows(rows, chart['unit'], chart.get('order'))
        drawn.append({**{k: chart[k] for k in ('title', 'metric', 'by', 'says')}, 'rows': kept, 'of': 'more than %d' % of if len(rows) >= FETCH_ROWS else of})
    title = str(request.get('title') or 'Dashboard')
    out = {'status': 'ok', 'title': title, 'tiles': [{k: t[k] for k in ('metric', 'value', 'shown', 'unit')} for t in tiles],
           'charts': drawn, 'failed': failed, 'not_drawn': not_drawn}
    name = request.get('file')
    if name:
        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*\.html', name):
            raise PageError('Give "file" as a plain file name ending in .html, such as "job-profit-dashboard.html".')
        folder = project.root.parent.parent if project.root.parent.name == '.atlan-analytics' else Path.cwd()
        page = folder / name
        page.write_text(render(title, tiles, drawn), encoding='utf-8')
        out.update(file=str(page), url=page.as_uri())
    out['next'] = (('Say where it is in one line, as the dashboard reference words it, and what it shows in one more. '
                    + ('Name the metrics in `failed` as not drawn, and why, in one line. ' if failed else '')
                    + ('Name each chart in `not_drawn`, and why, in one line. ' if not_drawn else '')
                    + 'Write no file of your own for it.') if name else
                   'Fill the host\'s dashboard with exactly these tiles and charts, each number as `shown`, each with what it counts.')
    return out


def _bound(sql, definition, kind):
    """(sql, parameters): on local data with the engine's own bindings; on a warehouse as written, for its tool."""
    if kind == 'warehouse':
        defaults = {p['name']: p['default'] for p in (definition.get('source') or {}).get('parameters', []) if 'default' in p}
        return sql, {k: defaults[k] for k in sorted(set(PLACEHOLDER.findall(sql))) if k in defaults}
    return bind(sql, definition, kind)
