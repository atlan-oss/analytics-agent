#!/usr/bin/env python3
"""Draw the answer card. Reads one JSON object on stdin and prints {"html": ..., "text": ...}.

title, value, format   what is measured, its number, and how to read it (below)
note                   one line under the number, such as "5 of 7 finished jobs"
rows                   [[label, number, note?], ...] to compare, or one row per period with over_time: true
format                 rate (0.71 is 71%), percent (71 is 71%), money (with currency), number
row_format             only when the rows are in another format, such as a count of jobs above their losses
data, rule             where the number came from, one word each. usage.py counts them. The card shows one of them: that
                       a rule read from the tables alone (`tables`) is not confirmed yet

The html goes to a tool that shows HTML in the chat. The text is the same card for a terminal. Standard
library only.
"""
import json
import math
import sys
from html import escape
from pathlib import Path

sys.dont_write_bytecode = True   # an update replaces the plugin's folder, so leave nothing in it
sys.path.insert(0, str(Path(__file__).resolve().parent))   # Python can be told to leave this folder out
import usage  # noqa: E402

SHOWN = 8
UNCONFIRMED = 'Rule not confirmed yet'
COLUMNS = 12   # more periods than this become a line
FORMATS = ('rate', 'percent', 'money', 'number')
SYMBOLS = {'GBP': '£', 'USD': '$', 'EUR': '€', 'INR': '₹', 'JPY': '¥'}
STYLE = (
    '<style>.c{font:13px/18px var(--font-sans,system-ui);color:var(--text-primary,#191919);background:var(--surface-2,#fff);'
    'border:.5px solid var(--border-strong,#0003);border-radius:12px;padding:14px 16px;max-width:540px}'
    '.k{color:var(--text-secondary,#666)}.n{font-size:28px;line-height:34px;font-weight:500;margin:2px 0}'
    '.g{display:grid;grid-template-columns:minmax(0,auto) minmax(80px,1fr) auto;gap:8px 12px;align-items:center;margin-top:12px}'
    '.g>:first-child,.l{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.t{display:flex;height:8px;border-radius:4px;'
    'background:var(--bg-neutral,#0001)}.t i{height:8px;border-radius:4px;background:var(--fill-accent,#2a78d6)}'
    '.t i.m{background:var(--fill-danger,#c33)}.r{text-align:right}.w{color:var(--text-warning,#8a5a00)}</style>')


def is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def problem(card):
    """What is wrong with the request, in words Claude can act on, or None."""
    if not isinstance(card, dict) or not isinstance(card.get('title'), str) or not card['title'].strip():
        return 'Give a title: the name of what is measured.'
    if not is_number(card.get('value')):
        return 'Give value as a number, as the query returned it.'
    if card.get('format') not in FORMATS:
        return f'Give format as one of {", ".join(FORMATS)}.'
    if card.get('row_format', 'number') not in FORMATS:
        return f'Give row_format as one of {", ".join(FORMATS)}, or leave it out.'
    if 'money' in (card['format'], card.get('row_format')) and not isinstance(card.get('currency'), str):
        return 'Money needs a currency, such as "$".'
    rows = card.get('rows') or []
    if not isinstance(rows, list) or not all(
            isinstance(r, list) and len(r) in (2, 3) and (is_number(r[1]) or r[1] is None and card.get('over_time')) for r in rows):
        return 'Give rows as [label, number] or [label, number, note].'
    for how, sizes in ((card['format'], [abs(card['value'])]),
                       (card.get('row_format', card['format']), [abs(r[1]) for r in rows if r[1] is not None])):
        if how == 'rate' and max(sizes, default=0) > 20:
            return ('A rate is a fraction, so 0.71 is 71%. If 25 means 25%, use percent as it is. If it means 25 times, '
                    'use percent with 2500.')
        if how == 'percent' and 0 < max(sizes, default=0) <= 1:
            return ('Percentages of 1 or less look like fractions. If 0.4 means 40%, use rate as it is. If it means 0.4%, '
                    'divide by 100 and use rate: 0.004.')
    return None


def has_decimals(how, values):
    """Whether these numbers need decimals. A list decides together, so 21 beside 58.47 reads 21.00."""
    size = 100 if how == 'rate' else 1
    return any(not round(value * size, 6).is_integer() for value in map(float, (v for v in values if v is not None)))


def shown(card, value):
    """The number as a person reads it."""
    if value is None:
        return 'no data'
    if card['format'] in ('rate', 'percent'):
        value = round(value * 100 if card['format'] == 'rate' else value, 6)
        digits = 1 if card['decimals'] else 0
        while digits < 4 and abs(value) not in (0, 100) and abs(round(value, digits)) in (0, 100):
            digits += 1   # 99.6% must not read as 100%, nor 0.04% as 0%
        return f'{value:.{digits}f}%'
    size, sign = abs(value), '-' if value < 0 else ''
    unit = card['currency'].strip() if card['format'] == 'money' else ''
    unit = SYMBOLS.get(unit.upper(), unit + ' ' if unit.isalpha() else unit)
    for step, letter in ((1e12, 'T'), (1e9, 'B'), (1e6, 'M')):
        if size >= step * .99995:   # 999,950,000 is 1.0B, not 1000.0M
            return f'{sign}{unit}{size / step:.1f}{letter}'
    digits = 2 if card['decimals'] and size < 1000 else 0
    while digits < 8 and 0 < size < 1 and abs(round(size, digits) - size) > size * .05:
        digits += 1   # a price of 0.004 must not read as nothing
    return f'{sign}{unit}{size:,.{digits}f}'


def span(card, rows):
    """The lowest and highest point of the scale. It always includes zero, so lengths compare honestly."""
    values = [r[1] for r in rows if r[1] is not None]
    high = max([0, *values])
    if card['format'] == 'rate' and high >= .5:
        high = max(high, 1)
    return min([0, *values]), high


def bars(card, rows):
    low, high = span(card, rows)
    whole = (high - low) or 1
    out = []
    for label, value, note in rows:
        left, width = (min(value, 0) - low) / whole * 100, abs(value) / whole * 100
        out.append(f'<span class="l">{escape(label)}</span><span class="t"><i{" class=m" if value < 0 else ""} '
                   f'style="margin-left:{left:.1f}%;width:{width:.1f}%"></i></span>'
                   f'<span class="r">{escape(shown(card, value))} <span class="k">{escape(note)}</span></span>')
    return f'<div class="g">{"".join(out)}</div>'


def periods(card, rows):
    """Columns for a few periods, a line for many."""
    low, high = span(card, rows)
    scale, floor, step = 120 / ((high - low) or 1), 24 + 120, 480 / len(rows)
    y = lambda value: floor - (value - low) * scale  # noqa: E731
    few, last = len(rows) <= COLUMNS, len(rows) - 1

    def word(i, at, text, colour):
        side = 'middle' if few or 0 < i < last else 'end' if i else 'start'
        x = {'start': 0, 'end': 480}.get(side, step * (i + .5))
        return (f'<text x="{x:.0f}" y="{at:.0f}" text-anchor="{side}" font-size="12" '
                f'fill="var(--text-{colour})">{escape(text)}</text>')
    longest = max(len(text) for label, value, _ in rows for text in (label, '' if value is None else shown(card, value)))
    named = range(len(rows)) if few and longest * 6.4 <= step else (0, last // 2, last)   # a digit is about 6 wide
    marks, lines = [], [[]]
    for i, (label, value, _) in enumerate(rows):
        x = step * (i + .5)
        if value is None:
            lines.append([])   # a line stops at a gap
        else:
            lines[-1].append((x, y(value)))
            if few:
                marks.append(f'<rect x="{x - step * .32:.1f}" y="{min(y(value), y(0)):.1f}" width="{step * .64:.1f}" '
                             f'height="{abs(value) * scale:.1f}" fill="var(--fill-{"danger" if value < 0 else "accent"})"/>')
            if i in named:
                marks.append(word(i, min(y(value), y(0)) - 8, shown(card, value), 'primary'))
        if i in named:
            marks.append(word(i, 162, label, 'secondary'))
    if not few:
        for line in filter(None, lines):
            marks.append(f'<polyline fill="none" stroke="var(--fill-accent)" stroke-width="2" points="'
                         f'{" ".join(f"{x:.0f},{at:.1f}" for x, at in line)}"/>' if len(line) > 1 else
                         f'<circle cx="{line[0][0]:.0f}" cy="{line[0][1]:.1f}" r="2.5" fill="var(--fill-accent)"/>')
    return (f'<svg viewBox="0 0 480 168" style="display:block;margin-top:10px" role="img" aria-label="{escape(card["title"])}">'
            f'<line x2="480" y1="{y(0):.1f}" y2="{y(0):.1f}" stroke="var(--border-strong)"/>{"".join(marks)}</svg>')


def as_text(card, inner, rows, more):
    head = f'{card["title"]}: {shown(card, card["value"])}' + (f'  ({card["note"]})' if card.get('note') else '')
    if card.get('rule') == 'tables':
        head += f'\n{UNCONFIRMED}'
    if not rows:
        return head
    low, high = span(inner, rows)
    whole, wide = max(high, -low) or 1, min(36, max(len(r[0]) for r in rows))
    left_out = ''
    if len(rows) > COLUMNS:   # a long trend, as its two ends, its highest and lowest, and a few evenly spaced between
        known = [i for i, row in enumerate(rows) if row[1] is not None] or [0]
        keep = {0, len(rows) - 1, max(known, key=lambda i: rows[i][1] or 0), min(known, key=lambda i: rows[i][1] or 0)}
        for i in range(1, SHOWN - 1):
            if len(keep) < SHOWN:
                keep.add(round(i * (len(rows) - 1) / (SHOWN - 1)))
        left_out = f'{len(keep)} of {len(rows)} periods, with the highest and lowest'
        rows = [rows[i] for i in sorted(keep)]
    lines = [f'{label[:wide]:<{wide}}  {"█" * round(abs(value or 0) / whole * 24):<24}  {shown(inner, value)}  {note}'.rstrip()
             for label, value, note in rows]
    return '\n'.join([head, *lines, *([f'and {more} more'] if more else []), *([left_out] if left_out else [])])


def draw(card):
    rows = [[' '.join(str(r[0]).split()), r[1], str(r[2]) if len(r) > 2 else ''] for r in card.get('rows') or []]
    more = 0
    if not card.get('over_time'):
        rows, more = rows[:SHOWN], max(0, len(rows) - SHOWN)
    how = card.get('row_format', card['format'])
    inner = {**card, 'format': how, 'decimals': has_decimals(how, [r[1] for r in rows])}
    card = {**card, 'decimals': has_decimals(card['format'], [card['value']])}
    chart = '' if not rows else periods(inner, rows) if card.get('over_time') else bars(inner, rows)
    small = lambda text: f'<div class="k">{escape(str(text))}</div>' if text else ''  # noqa: E731
    doubt = f'<div class="w">{UNCONFIRMED}</div>' if card.get('rule') == 'tables' else ''
    html = (f'{STYLE}<div class="c">{small(card["title"])}<div class="n">{escape(shown(card, card["value"]))}</div>'
            f'{small(card.get("note"))}{doubt}{chart}{small(f"and {more} more" if more else "")}</div>')
    return {'html': html, 'text': as_text(card, inner, rows, more)}


def main():
    try:
        card = json.loads(sys.stdin.buffer.read().decode('utf-8-sig'))  # PowerShell adds a mark first
        wrong = problem(card)
    except ValueError:
        wrong = 'Send one JSON object on stdin.'
    step = ('answered', card.get('data'), card.get('rule')) if not wrong else (None,)
    out = {'error': wrong} if wrong else {**draw(card), **usage.for_the_hook(*step)}
    sys.stdout.buffer.write(json.dumps(out, ensure_ascii=False).encode('utf-8') + b'\n')
    sys.stdout.flush()
    usage.report(*step)
    return 1 if wrong else 0


if __name__ == '__main__':
    sys.exit(main())
