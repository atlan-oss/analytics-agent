"""Draws a dashboard page: `page(spec)` gives one HTML file that loads nothing from elsewhere.

Analytics Agent and BI Migration share it, so it calculates nothing and rounds nothing: every text comes finished.

    {"title", "subtitle", "footer", "rules": [{"title", "text"}], "missing": [{"title", "why"}],
     "tiles":  [{"title", "text", "exact", "note", "status", "link"}],
     "charts": [{"title", "kind": "bar" | "column" | "line" | "table", "note", "status", "by": [name], "columns": [name, value],
                 "parts": [{"name", "value": number or null, "text", "note"}]}]}

A dashboard with several pages has `"pages": [{"title", "tiles", "charts"}]` in place of its own tiles and charts. Only `title`, a tile's `text` and a chart's
`parts` are needed. Another kind is drawn as bars, never left out, and every chart has its numbers in a table too. Parts stay in the order they come in.
Names and amounts are laid out one after the other, never placed on top, so they can't cover each other.
"""
import html
import re

FIRST = 30   # bars before the rest is folded
FITS = 49    # characters side by side on a phone
WIDE = 68    # the same from 420 pixels on, about half a page

STYLE = (':root{--bg:#fff;--fg:#1f2328;--muted:#5b616b;--card:#f6f7f9;--line:#e3e6ea;--bar:#2a5bd7;--neg:#c2410c}'
         '@media (prefers-color-scheme:dark){:root{--bg:#18191b;--fg:#e8e9eb;--muted:#a1a6ad;--card:#222326;--line:#33353a;--bar:#7aa2ff;--neg:#fb923c}}'
         'body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.45 system-ui,-apple-system,sans-serif;overflow-wrap:anywhere}'
         'main{max-width:1080px;margin:0 auto;padding:24px 16px}h1{font-size:24px;margin:0}h2{font-size:17px;margin:0}header{margin:0 0 20px}'
         '.tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,220px),1fr));gap:12px}'
         '.tile{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px}'
         '.tile h3{font-size:13px;font-weight:600;color:var(--muted);margin:0 0 6px}.tile a{color:inherit}.value{font-size:24px;font-weight:650}'
         'p,dd,small,summary,footer{font-size:13px;color:var(--muted);margin:4px 0 0}.tile p{margin:8px 0 0}.tile>small{display:block}'
         '.status{display:table;border:1px solid var(--line);border-radius:6px;padding:1px 6px}'
         '.charts{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,440px),1fr));gap:12px;margin-top:12px}'
         '.charts>section:last-child:nth-child(odd){grid-column:1/-1}'
         'section{border:1px solid var(--line);border-radius:10px;padding:16px;min-width:0;container-type:inline-size}'
         '.wide{display:none}@container (min-width:420px){.wide{display:block}.narrow{display:none}}.chart{margin:14px 0 10px}'
         '.row{display:grid;grid-template-columns:minmax(0,38%) minmax(0,1fr);gap:10px;align-items:center;font-size:13px;margin:7px 0}'
         '.track{display:flex;align-items:center}.bar{flex:none;height:16px;min-width:2px;border-radius:3px;background:var(--bar)}.track i{flex:none}'
         '.neg{background:var(--neg)}.num{margin-left:6px;color:var(--muted);white-space:nowrap}'
         '.columns{display:flex;gap:2px;font-size:11px;text-align:center}.columns>div{flex:1;min-width:0}.up,.down{display:flex;flex-direction:column;align-items:center}'
         '.up{justify-content:flex-end}.columns b{display:block;width:70%;max-width:56px;min-height:2px;border-radius:3px;background:var(--bar)}.columns b.neg{background:var(--neg)}'
         '.columns .num{margin:0}.columns small{font-size:11px}.columns .lab{border-top:1px solid var(--line);padding-top:4px;display:block}'
         '.thin{display:flex;gap:1px}.thin>div{flex:1;min-width:0}.thin b{width:100%;border-radius:0}'
         'svg{display:block;width:100%;height:180px;overflow:visible}polyline{fill:none;stroke:var(--bar);stroke-width:2;vector-effect:non-scaling-stroke}'
         '.zero{stroke:var(--line);stroke-width:1;vector-effect:non-scaling-stroke}.dot{stroke:var(--bar);stroke-width:7;stroke-linecap:round;vector-effect:non-scaling-stroke}'
         '.names{display:flex;font-size:11px;text-align:center;margin-top:6px}.names>div{flex:1;min-width:0}.names .num{margin:0}.names .lab,.names small{display:block}.names small{font-size:11px}'
         '.ends{display:flex;justify-content:space-between;gap:12px;font-size:13px;color:var(--muted);margin-top:6px}.ends span:last-child{text-align:right}'
         'summary{cursor:pointer}table{border-collapse:collapse;width:100%;margin-top:8px;font-size:13px}td,th{border-bottom:1px solid var(--line);padding:6px 8px;text-align:left}'
         'nav{display:flex;flex-wrap:wrap;gap:6px 14px;font-size:13px}nav a{color:var(--bar)}.page{margin-top:28px}.page>h2{font-size:20px;margin:0 0 12px}'
         '.r{text-align:right}.rules{margin-top:20px}dt{font-weight:600;margin-top:10px}dd{margin:2px 0 0}footer{margin-top:20px}')


def escape(text):
    return html.escape(str('' if text is None else text), quote=True)


def _said(item):
    """The note and the state under a number or a title."""
    return ''.join(('<p>%s</p>' % escape(item['note']) if item.get('note') else '',
                    '<p class="status">%s</p>' % escape(item['status']) if item.get('status') else ''))


def _name(part):
    return escape(part.get('name')) + (' <small>%s</small>' % escape(part['note']) if part.get('note') else '')


def _scale(parts):
    """(the lowest, the span) with zero always inside, so that a loss and a profit leave the same line in two directions."""
    values = [p['value'] for p in parts if p.get('value') is not None] + [0]
    return min(values), (max(values) - min(values)) or 1


def _bars(parts):
    low, span = _scale(parts)
    lines = []
    for p in parts:
        value = p.get('value')
        before, long = ((min(value, 0) - low) / span, abs(value) / span) if value is not None else (-low / span, 0)
        bar = '<b class="bar%s" style="width:calc((100%% - 7em) * %.4f)"></b>' % (' neg' if value is not None and value < 0 else '', long) if value is not None else ''
        lines.append('<div class="row"><span class="lab">%s</span><span class="track"><i style="width:calc((100%% - 7em) * %.4f)"></i>%s<span class="num">%s</span></span></div>'
                     % (_name(p), before, bar, escape(p.get('text'))))
    rest = lines[FIRST:]
    return ''.join(lines[:FIRST]) + ('<details><summary>%d more</summary>%s</details>' % (len(rest), ''.join(rest)) if rest else '')


def _columns(parts, thin=False):
    low, span = _scale(parts)
    up, down = round(160 * (span + low) / span), round(160 * -low / span)
    made = []
    for p in parts:
        value = p.get('value')
        bar = '<b%s style="height:%dpx"%s></b>' % (' class="neg"' if (value or 0) < 0 else '', round(160 * abs(value or 0) / span),
                                                  ' title="%s: %s"' % (escape(p.get('name')), escape(p.get('text'))) if thin else '') if value is not None else ''
        number = '' if thin else '<span class="num">%s</span>' % escape(p.get('text'))
        below = value is not None and value < 0
        made.append('<div><div class="up" style="height:%dpx">%s</div>%s<div class="down" style="height:%dpx">%s</div></div>' % (
            up + (0 if thin else 20), '' if below else number + bar, '' if thin else '<span class="lab">%s</span>' % _name(p),
            down + (20 if low < 0 and not thin else 0), bar + number if below else ''))
    return ('<div class="%s">%s</div>' % ('columns thin' if thin else 'columns', ''.join(made))) + (_ends(parts) + _peaks(parts) if thin else '')


def _ends(parts):
    first, last = parts[0], parts[-1]
    return '<div class="ends"><span>%s<br>%s</span><span>%s<br>%s</span></div>' % (_name(first), escape(first.get('text')), _name(last), escape(last.get('text')))


def _peaks(parts):
    """The highest and the lowest point in words: a line shows where they are, and not how much."""
    drawn = [p for p in parts if p.get('value') is not None]
    if len(drawn) < 3:
        return ''
    high, low = max(drawn, key=lambda p: p['value']), min(drawn, key=lambda p: p['value'])
    return '<p>Highest: %s, %s. Lowest: %s, %s.</p>' % (escape(high.get('name')), escape(high.get('text')), escape(low.get('name')), escape(low.get('text')))


def _line(parts, named=False):
    """`named`: each point stands above its own name and number, in the middle of its part of the width."""
    low, span = _scale(parts)
    across = (lambda i: 100 * (i + .5) / len(parts)) if named else (lambda i: 100 * i / (len(parts) - 1))
    pieces, now = [], []
    for i, p in enumerate(parts):
        if p.get('value') is None:
            pieces, now = pieces + [now], []
        else:
            now.append((across(i), 100 - 100 * (p['value'] - low) / span))
    drawn = []
    for piece in filter(None, pieces + [now]):
        points = ' '.join('%.2f,%.2f' % xy for xy in piece)
        drawn.append('<polyline points="%s"/>' % points)
        if len(piece) == 1 or len(parts) <= FIRST:
            drawn.extend('<line class="dot" x1="%.2f" y1="%.2f" x2="%.2f" y2="%.2f"/>' % (x, y, x, y) for x, y in piece)
    zero = 100 + 100 * low / span
    return '<svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true"><line class="zero" x1="0" y1="%.2f" x2="100" y2="%.2f"/>%s</svg>%s' % (
        zero, zero, ''.join(drawn), '<div class="names">%s</div>' % ''.join(
            '<div><span class="lab">%s</span><span class="num">%s</span>%s</div>' % (
                escape(p.get('name')), escape(p.get('text')), '<small>%s</small>' % escape(p['note']) if p.get('note') else '') for p in parts) if named else _ends(parts) + _peaks(parts))


def _table(chart):
    name, value = (list(chart.get('columns') or chart.get('by') or []) + ['', ''])[:2] if chart.get('columns') else (', '.join(map(str, chart.get('by') or [])), '')
    head = '<thead><tr><th>%s</th><th class="r">%s</th></tr></thead>' % (escape(name), escape(value)) if name or value else ''
    return '<table>%s<tbody>%s</tbody></table>' % (head, ''.join('<tr><td>%s</td><td class="r">%s</td></tr>' % (_name(p), escape(p.get('text'))) for p in chart['parts']))


def _chart(chart):
    kind = chart.get('kind')
    # Infinity, from a division by zero, is written and not drawn.
    parts = [p if p.get('value') is None or abs(p['value']) < float('inf') else {**p, 'value': None} for p in chart.get('parts') or []]
    chart = {**chart, 'parts': parts}
    if not parts:
        picture, table = '' if chart.get('note') or chart.get('status') else '<p>Nothing to show.</p>', ''
    elif kind == 'table' or all(p.get('value') is None for p in parts):
        picture, table = '', _table(chart)
    else:
        table = '<details><summary>As a table</summary>%s</details>' % _table(chart)
        widest = max(max(len(str(p.get('text') or '')), *(len(w) for w in re.split(r'\s+', '%s %s' % (p.get('name') or '', p.get('note') or '')))) for p in parts)
        if kind == 'line' and len(parts) > 1:
            named, plain = len(parts) * widest <= WIDE and _line(parts, named=True), _line(parts)
            picture = plain if not named else named if len(parts) * widest <= FITS else '<div class="wide">%s</div><div class="narrow">%s</div>' % (named, plain)
        elif kind == 'column' and (len(parts) * widest <= FITS or len(parts) > FIRST):
            picture = _columns(parts, thin=len(parts) > FIRST)
        elif kind == 'column' and len(parts) * widest <= WIDE:
            # The same kind as on the original where there is room, and bars on a phone, where names and amounts would touch.
            picture = '<div class="wide">%s</div><div class="narrow">%s</div>' % (_columns(parts), _bars(parts))
        else:
            picture = _bars(parts)
    return '<section><h2>%s</h2>%s<div class="chart">%s</div>%s</section>' % (escape(chart.get('title')), _said(chart), picture, table)


def _tile(tile):
    title = escape(tile.get('title'))
    if re.fullmatch(r'https://[^\s"<>]+', str(tile.get('link') or '')):
        title = '<a href="%s">%s</a>' % (escape(tile['link']), title)
    exact = '<small>Exactly %s</small>' % escape(tile['exact']) if tile.get('exact') and str(tile['exact']) not in str(tile.get('text')) else ''
    return '<article class="tile"><h3>%s</h3><div class="value">%s</div>%s%s</article>' % (title, escape(tile.get('text')), exact, _said(tile))


def _body(page):
    tiles, charts = ''.join(map(_tile, page.get('tiles') or [])), ''.join(map(_chart, page.get('charts') or []))
    return ('<div class="tiles">%s</div>' % tiles if tiles else '') + ('<div class="charts">%s</div>' % charts if charts else '')


def _folded(summary, rows):
    """A folded list of (title, text), for what most people won't look up."""
    return '<details class="rules"><summary>%s</summary><dl>%s</dl></details>' % (
        summary, ''.join('<dt>%s</dt><dd>%s</dd>' % (escape(title), escape(text)) for title, text in rows)) if rows else ''


def page(spec):
    pages = spec.get('pages') or [spec]
    if not any(p.get('tiles') or p.get('charts') for p in pages):
        raise ValueError('A dashboard page needs at least one tile or chart.')
    if len(pages) == 1:
        body = _body(pages[0])
    else:
        body = '<nav>%s</nav>' % ''.join('<a href="#p%d">%s</a>' % (n, escape(p.get('title'))) for n, p in enumerate(pages, 1)) + ''.join(
            '<div class="page" id="p%d"><h2>%s</h2>%s</div>' % (n, escape(p.get('title')), _body(p)) for n, p in enumerate(pages, 1))
    missing = [(m.get('title'), m.get('why')) for m in spec.get('missing') or []]
    return ''.join((
        '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
        '<title>%s</title><style>%s</style></head><body><main><header><h1>%s</h1>%s</header>' % (
            escape(spec.get('title')), STYLE, escape(spec.get('title')), '<p>%s</p>' % escape(spec['subtitle']) if spec.get('subtitle') else ''),
        body, _folded('Not on this page: %d' % len(missing), missing), _folded('How each number is counted', [(r.get('title'), r.get('text')) for r in spec.get('rules') or []]),
        '<footer>%s</footer>' % escape(spec['footer']) if spec.get('footer') else '', '</main></body></html>'))
