"""DAX worked out by hand over the shop's rows: no SQL, and nothing from the engine. A filter is a set of allowed values for some
columns, a row is a dict, and every formula is built together with the function that computes it. `Writer` makes formulas that ask much of
the filter context, `Everyday` those that people write around their measures."""
import calendar
import math
import random
from collections import namedtuple
from contextlib import contextmanager
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache

from shop import CALENDAR, CUSTOMERS, DAY_ZERO, ORDERS, PRODUCTS, TABLES, WAREHOUSE, Order

# A row of zeros that is alone in its region, two refunds, and a product that isn't listed.
MORE = [Order(17, date(2024, 2, 3), date(2024, 2, 4), 6, 6, 0, 60.0, 0.0, 'Paid'), Order(18, date(2024, 3, 31), None, 1, 3, 1, 9.0, -9.0, 'Refunded'),
        Order(19, date(2025, 3, 3), date(2025, 3, 5), 5, 6, 2, 60.0, -120.0, 'Refunded'), Order(20, date(2023, 12, 31), None, 4, 98, 1, 5.0, 5.0, None)]
ROWS = {'Orders': ORDERS, 'Products': PRODUCTS, 'Customers': CUSTOMERS, 'Date': CALENDAR}
LINK = {'Products': ('Product ID', 'Product ID'), 'Customers': ('Customer ID', 'Customer ID'), 'Date': ('Order Date', 'Date')}
OWN = {t: [(t, c) for c, _ in cols] for t, cols in TABLES.items()}
EXPANDED = {**OWN, 'Orders': [c for t in ('Orders', 'Products', 'Customers', 'Date') for c in OWN[t]]}
KIND = {(t, c): kind for t, cols in TABLES.items() for c, kind in cols}
# rows: the row contexts, outermost first. grouped: the columns that the visual shows. selected: what the page picks among their values.
Env = namedtuple('Env', 'filters rows names selected ship grouped', defaults=((), (), (), (), False, ()))
Node = namedtuple('Node', 'dax value')


class Unsure(Exception):
    """What Power BI does here is not certain, so there is no answer to compare with."""


@contextmanager
def more_orders(con, table):
    """The shop with the orders of `MORE` too: in a database, and in what is worked out here."""
    con.executemany(f'INSERT INTO {table} VALUES ({", ".join("?" * len(TABLES["Orders"]))})',
                    [[str(v) if table == WAREHOUSE['Orders'] and isinstance(v, date) else v for v in row] for row in MORE])
    def use(orders):
        ROWS['Orders'] = orders
        for each in (expanded, has_unlisted, rows_kept):
            each.cache_clear()
    use([*ORDERS, *MORE])
    try:
        yield
    finally:
        use(ORDERS)


def key(value):
    return value.rstrip().upper() if isinstance(value, str) else value


def plain(table):
    return [dict(zip(OWN[table], row)) for row in ROWS[table]]


@lru_cache(None)
def expanded(table, ship):
    if table != 'Orders':
        return plain(table)
    listed = {t: {row[t, k]: row for row in plain(t)} for t, (_, k) in LINK.items()}
    out = []
    for row in plain('Orders'):
        whole = dict(row)
        for t, (column, _) in LINK.items():
            found = listed[t].get(row['Orders', 'Ship Date' if t == 'Date' and ship else column])
            whole.update(found or dict.fromkeys(OWN[t]))
        out.append(whole)
    return out


@lru_cache(None)
def has_unlisted(table):
    if table == 'Orders':
        return False
    column, k = LINK[table]
    names = [column] + (['Ship Date'] if table == 'Date' else [])
    listed = {row[table, k] for row in plain(table)}
    return any(row['Orders', name] not in listed for row in plain('Orders') for name in names)


@lru_cache(4096)
def rows_kept(table, filters, ship, blank):
    rows = expanded(table, ship)
    if blank and has_unlisted(table):
        rows = rows + [dict.fromkeys(OWN[table])]
    for columns, values in filters:
        at = [n for n, c in enumerate(columns) if c in EXPANDED[table]]
        if at:
            values = {tuple(v[n] for n in at) for v in values}
            rows = [row for row in rows if tuple(key(row[columns[n]]) for n in at) in values]
    return rows


def rows_of(table, env, blank=False):
    return list(rows_kept(table, tuple(env.filters), env.ship, blank))


def distinct(rows, columns):
    seen = {}
    for row in rows:
        seen.setdefault(tuple(key(row[c]) for c in columns), {c: row[c] for c in columns})
    return list(seen.values())


def without(filters, columns):
    """These filters, with what they say about `columns` taken out."""
    out = []
    for names, values in filters:
        keep = [n for n, c in enumerate(names) if c not in columns]
        if keep:
            out.append((tuple(names[n] for n in keep), frozenset(tuple(v[n] for n in keep) for v in values)))
    return out


def lineage(row):
    return tuple(c for c in row if c[0])


def as_filter(rows, columns=None):
    columns = columns or (lineage(rows[0]) if rows else ())
    return tuple(columns), frozenset(tuple(key(row[c]) for c in columns) for row in rows)


def calculate(inner, changes, env):
    """`changes`: ('table', node, keep), ('gone', columns), ('selected', columns), ('ship',)."""
    tables = [(node.value(env), node.columns if hasattr(node, 'columns') else None, keep) for kind, *rest in changes if kind == 'table' for node, keep in [rest]]
    tables = [(as_filter(rows, columns), keep) for rows, columns, keep in tables]
    filters, ship = list(env.filters), env.ship
    for row in env.rows:                       # the rows we are in become filters
        columns, values = as_filter([row])
        if columns:
            filters = without(filters, set(columns)) + [(columns, values)]
    for kind, *rest in changes:
        if kind == 'ship':
            ship = True
        elif kind == 'gone':
            filters = without(filters, set(rest[0]))
        elif kind == 'selected':
            columns = set(rest[0])
            if len(rest[0]) == 1 and rest[0][0] not in env.grouped and any(rest[0][0] in names for names, _ in filters):
                raise Unsure('ALLSELECTED of a column that is picked on the page and not shown')
            columns &= set(env.grouped)
            others = {c for names, _ in env.selected for c in names} - columns
            filters = without(filters, columns) + without(env.selected, others)
    for (columns, _), keep in tables:
        if not keep:
            gone = set(columns) | (set(OWN['Date']) if ('Date', 'Date') in columns else set())
            filters = without(filters, gone)
    filters += [each for each, _ in tables]
    return inner(env._replace(filters=tuple(filters), rows=(), ship=ship))


# ── values
def number(value):
    return 0 if value is None or value == '' else value


def plus(a, b, sign=1):
    return None if a is None and b is None else number(a) + sign * number(b)


def times(a, b):
    return None if a is None or b is None else a * b


def divide(a, b, other=None):
    return other if b in (None, 0) else None if a is None else a / b


by_zero = []        # each `/` by zero or by a blank, as it happens: IFERROR looks at it


def over_zero(a, b):
    """`a / b` is Infinity or NaN where b is zero or blank (seen live)."""
    if a is None or b not in (None, 0):
        return None if a is None else a / b
    by_zero.append(a)
    return math.copysign(math.inf, a) if a else math.nan


def rounded(a, digits):
    if a is None or not math.isfinite(a):
        return a
    exact = Decimal(repr(round(a, 11))).scaleb(digits)
    return float(exact.to_integral_value(ROUND_HALF_UP).scaleb(-digits))


def as_text(a):
    """A number joined to a text: up to 15 digits that count, and no zeros behind them."""
    if a is None or isinstance(a, str):
        return a or ''
    if not math.isfinite(a) or a and not 1e-4 < abs(a) < 1e15 or not a and math.copysign(1, a) < 0:
        raise Unsure('a number that is written with an E, or as Infinity, or minus zero')
    return format(Decimal(f'{a:.15g}'), 'f') if a else '0'


def compare(op, a, b):
    if a is None or b is None:
        zero = lambda x: '' if isinstance(x, str) else DAY_ZERO if isinstance(x, date) else 0
        a, b = zero(b) if a is None else a, zero(a) if b is None else b
        a, b = zero(b) if a is None else a, zero(a) if b is None else b
    a, b = key(a), key(b)
    if isinstance(a, float) or isinstance(b, float):
        if math.isnan(a) or math.isnan(b):
            raise Unsure('what NaN is compared as')
        if a != b and abs(a - b) <= 1e-9 * max(abs(a), abs(b)):
            raise Unsure('two numbers that differ in the last digit')
    return {'=': a == b, '<>': a != b, '<': a < b, '>': a > b, '<=': a <= b, '>=': a >= b}[op]


def aggregate(how, values):
    there = [v for v in values if v is not None]
    if how in ('MIN', 'MAX') and any(v != v for v in there):
        raise Unsure('the highest of values with a NaN among them')
    if how == 'COUNT':
        return len(there) or None
    if not there:
        return None
    return {'SUM': sum, 'MIN': min, 'MAX': max, 'AVERAGE': lambda v: sum(v) / len(v), 'MEDIAN': median}[how](there)


def blank_or_negative(values):
    if None in values and any(v is not None and not isinstance(v, date) and v < 0 for v in values):
        raise Unsure('whether a blank comes before a negative number')


def median(values):
    if not values:
        return None
    blank_or_negative(values)
    values = sorted(values, key=lambda v: (v is not None, v))
    half = len(values) // 2
    if len(values) % 2 or values[half] is None:
        return values[half]
    return ((values[half - 1] or 0) + values[half]) / 2


def months(day, n):
    at = day.year * 12 + day.month - 1 + n
    year, month = divmod(at, 12)
    return date(year, month + 1, min(day.day, calendar.monthrange(year, month + 1)[1]))


# ── formulas
def name_of(table):
    return "'Date'" if table == 'Date' else table


def written(column):
    return f'{name_of(column[0])}[{column[1]}]' if column[0] else f'[{column[1]}]'


class Tab:
    """A table expression: its text, its rows, and the columns that it filters by."""

    def __init__(self, dax, value, columns):
        self.dax, self.value, self.columns = dax, value, tuple(columns)


def in_row(env, row):
    return env._replace(rows=(*env.rows, row))


def bare(table):
    return Tab(name_of(table), lambda env: rows_of(table, env), EXPANDED[table])


def values_of(column, word='VALUES'):
    return Tab(f'{word}({written(column)})', lambda env: distinct(rows_of(column[0], env, blank=word == 'VALUES'), [column]), [column])


def all_of(*columns):
    table = columns[0][0]
    return Tab(f'ALL({",".join(map(written, columns))})', lambda env: distinct(rows_of(table, env._replace(filters=()), blank=True), columns), columns)


def all_table(table):
    return Tab(f'ALL({name_of(table)})', lambda env: rows_of(table, env._replace(filters=()), blank=True), EXPANDED[table])


def filtered(table, test):
    return Tab(f'FILTER({table.dax},{test.dax})', lambda env: [row for row in table.value(env) if test.value(in_row(env, row))], table.columns)


def with_column(table, name, inner):
    return Tab(f'ADDCOLUMNS({table.dax},"{name}",{inner.dax})', lambda env: [{**row, ('', name): inner.value(in_row(env, row))} for row in table.value(env)], table.columns)


def summarize(*columns):
    return Tab(f'SUMMARIZE(Orders,{",".join(map(written, columns))})', lambda env: distinct(rows_of('Orders', env), columns), columns)


def top(n, table, inner, order='DESC'):
    def rows(env):
        scored = [(inner.value(in_row(env, row)), row) for row in table.value(env)]
        blank_or_negative([s for s, _ in scored])
        scored = [(number(s), row) for s, row in scored]
        cut = sorted((s for s, _ in scored), reverse=order == 'DESC')[:n]
        return [row for s, row in scored if cut and (s >= cut[-1] if order == 'DESC' else s <= cut[-1])]
    return Tab(f'TOPN({n},{table.dax},{inner.dax},{order})', rows, table.columns)


def calculated_table(table, changes):
    return Tab(f'CALCULATETABLE({table.dax},{",".join(c[-1] for c in changes)})', lambda env: calculate(table.value, [c[:-1] for c in changes], env), table.columns)


def together(word, one, other):
    def rows(env):
        a, b = (each.value(env) for each in (one, other))
        there = {tuple(key(row[c]) for c in other.columns) for row in b}
        return a + b if word == 'UNION' else [row for row in a if (tuple(key(row[c]) for c in one.columns) in there) == (word == 'INTERSECT')]
    return Tab(f'{word}({one.dax},{other.dax})', rows, one.columns)


def date_rows(dax, days):
    def rows(env):
        there = days(env)
        return [{('Date', 'Date'): row[0]} for row in CALENDAR if row[0] in there]
    return Tab(dax, rows, [('Date', 'Date')])


def seen_days(env):
    return sorted(row['Date', 'Date'] for row in rows_of('Date', env))


def last_period(n):
    def days(env):
        there = seen_days(env)
        if not there:
            return set()
        last, first = there[-1], months(there[-1], -n) + timedelta(1)
        if last.day == calendar.monthrange(last.year, last.month)[1]:   # from a month's last day it goes to a month's first
            first = months(last.replace(day=1), -n + 1)
        return {first + timedelta(i) for i in range((last - first).days + 1)}
    return date_rows(f"DATESINPERIOD('Date'[Date],MAX('Date'[Date]),-{n},MONTH)", days)


def year_so_far():
    def days(env):
        there = seen_days(env)
        return {date(there[-1].year, 1, 1) + timedelta(i) for i in range((there[-1] - date(there[-1].year, 1, 1)).days + 1)} if there else set()
    # The column stands for CALCULATETABLE(DISTINCT(column)), so the rows we are in count here.
    return date_rows("DATESYTD('Date'[Date])", lambda env: calculate(days, [], env))


# ── the changes of a CALCULATE, each with its text last
def change_table(table, keep=False):
    return 'table', table, keep, f'KEEPFILTERS({table.dax})' if keep else table.dax


def change_test(column, op, value, keep=False):
    shown = f'"{value}"' if isinstance(value, str) else f'DATE({value.year},{value.month},{value.day})' if isinstance(value, date) else str(value)
    table = Tab('', lambda env: [row for row in all_of(column).value(env) if compare(op, row[column], value)], [column])
    text = f'{written(column)}{op}{shown}'
    return 'table', table, keep, f'KEEPFILTERS({text})' if keep else text


def change_gone(*what, word='ALL'):
    columns = [c for each in what for c in (EXPANDED[each] if isinstance(each, str) else [each])]
    return 'gone', columns, f'{word}({",".join(name_of(each) if isinstance(each, str) else written(each) for each in what)})'


def change_except(table, *kept):
    return 'gone', [c for c in EXPANDED[table] if c not in kept], f'ALLEXCEPT({name_of(table)},{",".join(map(written, kept))})'


def change_selected(what=None):
    columns = [c for t in OWN for c in OWN[t]] if what is None else EXPANDED[what] if isinstance(what, str) else [what]
    return 'selected', columns, f'ALLSELECTED({"" if what is None else name_of(what) if isinstance(what, str) else written(what)})'


SHIP = ('ship', "USERELATIONSHIP(Orders[Ship Date],'Date'[Date])")


def calc(inner, *changes):
    return Node(f'CALCULATE({",".join([inner.dax, *(c[-1] for c in changes)])})', lambda env: calculate(inner.value, [c[:-1] for c in changes], env))


def measure(name, inner):
    """A measure by its name: its formula inside a CALCULATE."""
    return Node(f'[{name}]', lambda env: calculate(lambda at: inner.value(at._replace(names=())), [], env))


def of_column(how, column):
    return Node(f'{how}({written(column)})', lambda env: aggregate(how, [row[column] for row in rows_of(column[0], env)]))


def distinct_count(column):
    return Node(f'DISTINCTCOUNT({written(column)})', lambda env: len(distinct(rows_of(column[0], env), [column])) or None)


def count_rows(table):
    return Node(f'COUNTROWS({table.dax})', lambda env: len(table.value(env)) or None)


def over(how, table, inner):
    def value(env):
        values = [inner.value(in_row(env, row)) for row in table.value(env)]
        return median(values) if how == 'MEDIAN' else aggregate(how, values)
    return Node(f'{how}X({table.dax},{inner.dax})', value)


def rank(column, inner, order='DESC', ties='SKIP', selected=False):
    def value(env):
        table = env._replace(filters=(), rows=())
        if selected:
            if column not in env.grouped and any(column in names for names, _ in env.filters):
                raise Unsure('ALLSELECTED of a column that is picked on the page and not shown')
            table = table._replace(filters=tuple(without(env.selected, {c for names, _ in env.selected for c in names} - {column})))
        others = [number(inner.value(in_row(env, row))) for row in distinct(rows_of(column[0], table, blank=True), [column])]
        mine = number(inner.value(env))
        ahead = [v for v in others if (v > mine + 1e-9 if order == 'DESC' else v < mine - 1e-9)]
        return 1 + (len(ahead) if ties == 'SKIP' else len({round(v, 9) for v in ahead}))
    return Node(f'RANKX({"ALLSELECTED" if selected else "ALL"}({written(column)}),{inner.dax},,{order},{ties})', value)


def cell(column):
    """A column of the row we are in: the innermost that has it."""
    return Node(written(column) if column[0] else f'[{column[1]}]', lambda env: next(row[column] for row in reversed(env.rows) if column in row))


def related(column):
    return Node(f'RELATED({written(column)})', lambda env: next(row[column] for row in reversed(env.rows) if column in row))


def square(a):
    return Node(f'{a.dax} ^ 2', lambda env: None if a.value(env) is None else a.value(env) ** 2)


def ranked(table, inner, column):
    """RANKX over all members of a column, for the member of the row we are in."""
    return rank(column, inner)


def fixed(value):
    shown = f'"{value}"' if isinstance(value, str) else f'DATE({value.year},{value.month},{value.day})' if isinstance(value, date) else str(value)
    return Node(shown, lambda env: value)


def selected_value(column, other=None):
    def value(env):
        rows = distinct(rows_of(column[0], env, blank=True), [column])
        return rows[0][column] if len(rows) == 1 else other
    return Node(f'SELECTEDVALUE({written(column)}{"" if other is None else f",{fixed(other).dax}"})', value)


def has_one(column):
    return Node(f'HASONEVALUE({written(column)})', lambda env: len(distinct(rows_of(column[0], env, blank=True), [column])) == 1)


def two(op, a, b):
    if op == '/':
        return Node(f'DIVIDE({a.dax},{b.dax})', lambda env: divide(a.value(env), b.value(env)))
    work = {'+': plus, '-': lambda x, y: plus(x, y, -1), '*': times}[op]
    return Node(f'({a.dax} {op} {b.dax})', lambda env: work(a.value(env), b.value(env)))


def test(op, a, b):
    return Node(f'{a.dax} {op} {b.dax}', lambda env: compare(op, a.value(env), b.value(env)))


def both(word, a, b):
    return Node(f'({a.dax} {word} {b.dax})', lambda env: (a.value(env) and b.value(env)) if word == '&&' else (a.value(env) or b.value(env)))


def when(condition, a, b=None):
    return Node(f'IF({condition.dax},{a.dax}{"" if b is None else "," + b.dax})', lambda env: a.value(env) if condition.value(env) else None if b is None else b.value(env))


def coalesce(a, b):
    return Node(f'COALESCE({a.dax},{b.dax})', lambda env: b.value(env) if a.value(env) is None else a.value(env))


def blank_test(a):
    return Node(f'ISBLANK({a.dax})', lambda env: a.value(env) is None)


def let(name, first, body, brackets=False):
    """VAR name = first RETURN body(name): worked out once, here."""
    inner = body(Node(name, lambda env: dict(env.names)[name]))
    return Node(('(%s)' if brackets else '%s') % f'VAR {name} = {first.dax} RETURN {inner.dax}', lambda env: inner.value(env._replace(names=(*env.names, (name, first.value(env))))))


def let_table(name, first, body):
    inner = body(Tab(name, lambda env: dict(env.names)[name], first.columns))
    return Node(f'VAR {name} = {first.dax} RETURN {inner.dax}', lambda env: inner.value(env._replace(names=(*env.names, (name, first.value(env))))))


# ── formulas at random, each one that a person could write
AMOUNT, QUANTITY, PRICE = (('Orders', c) for c in ('Amount', 'Quantity', 'Unit Price'))
CATEGORY, PRODUCT, COST = (('Products', c) for c in ('Category', 'Product Name', 'Unit Cost'))
REGION, CUSTOMER = ('Customers', 'Region'), ('Customers', 'Customer ID')
YEAR, MONTH, DAY = ('Date', 'Year'), ('Date', 'Year Month'), ('Date', 'Date')
STATUS, ORDER_CUSTOMER = ('Orders', 'Status'), ('Orders', 'Customer ID')
ORDER_DATE, SHIP_DATE = ('Orders', 'Order Date'), ('Orders', 'Ship Date')
MEASURES = {'Revenue': of_column('SUM', AMOUNT), 'Order Count': count_rows(bare('Orders')), 'Units': of_column('SUM', QUANTITY),
            'Buyers': distinct_count(ORDER_CUSTOMER), 'Average Order': two('/', of_column('SUM', AMOUNT), count_rows(bare('Orders')))}
GROUPS = [CATEGORY, PRODUCT, REGION, CUSTOMER, YEAR, MONTH, STATUS, ORDER_CUSTOMER]


class Writer:
    def __init__(self, seed):
        self.r, self.count = random.Random(seed), 0

    def name(self):
        self.count += 1
        return f'v{self.count}'

    def base(self):
        r = self.r
        return r.choice([lambda: (lambda n: measure(n, MEASURES[n]))(r.choice(list(MEASURES))), lambda: of_column(r.choice(['SUM', 'MIN', 'MAX', 'AVERAGE', 'COUNT']), r.choice([AMOUNT, QUANTITY, PRICE])),
                         lambda: count_rows(bare('Orders')), lambda: distinct_count(r.choice([ORDER_CUSTOMER, STATUS])),
                         lambda: over('SUM', bare('Orders'), two('*', cell(QUANTITY), cell(PRICE)))])()

    def change(self, inside):
        r = self.r
        options = [lambda: change_test(CATEGORY, r.choice(['=', '<>']), r.choice(['Bikes', 'Gear', 'tools']), r.random() < .3),
                   lambda: change_test(REGION, r.choice(['=', '<>']), r.choice(['North', 'South']), r.random() < .3),
                   lambda: change_test(STATUS, r.choice(['=', '<>']), 'Paid', r.random() < .3), lambda: change_test(YEAR, r.choice(['=', '>=', '<']), 2024),
                   lambda: change_test(AMOUNT, r.choice(['>', '<=']), r.choice([10, 50])), lambda: change_test(DAY, r.choice(['>=', '<']), date(2024, 5, 9)),
                   lambda: change_gone(r.choice(GROUPS)), lambda: change_gone(r.choice(['Products', 'Customers', "Date"]), word=r.choice(['ALL', 'REMOVEFILTERS'])),
                   lambda: change_gone('Orders'), lambda: change_except('Customers', REGION), lambda: change_except('Products', CATEGORY),
                   lambda: change_table(filtered(bare('Orders'), test('>', cell(AMOUNT), fixed(r.choice([9, 45]))))), lambda: change_table(values_of(r.choice([CATEGORY, REGION, YEAR]))),
                   lambda: change_table(filtered(values_of(r.choice([CUSTOMER, PRODUCT, CATEGORY])), test('>', measure('Revenue', MEASURES['Revenue']), fixed(r.choice([20, 100]))))),
                   lambda: change_table(last_period(r.choice([1, 3, 12]))), lambda: change_table(year_so_far()), lambda: SHIP]
        if not inside:
            options += [lambda: change_selected(r.choice([CATEGORY, REGION, YEAR, 'Products', 'Customers', None]))] * 2
        return r.choice(options)()

    def table(self, depth, inside=True):
        r = self.r
        single = lambda: values_of(r.choice(GROUPS), r.choice(['VALUES', 'VALUES', 'DISTINCT']))
        options = [single, single, lambda: bare(r.choice(['Products', 'Customers', 'Orders'])), lambda: all_of(r.choice([CATEGORY, REGION, PRODUCT, YEAR])),
                   lambda: summarize(*r.sample([CATEGORY, REGION, YEAR, STATUS, ORDER_CUSTOMER], 2))]
        if depth > 0:
            options += [lambda: filtered(self.table(depth - 1), self.condition(depth - 1, True)), lambda: top(r.choice([1, 2, 3]), single(), self.number(depth - 1, True), r.choice(['DESC', 'DESC', 'ASC'])),
                        lambda: calculated_table(single(), [self.change(True)]),
                        lambda: (lambda c: together(r.choice(['INTERSECT', 'EXCEPT']), calculated_table(values_of(c), [self.change(True)]), values_of(c)))(r.choice([ORDER_CUSTOMER, CATEGORY]))]
        return r.choice(options)()

    def condition(self, depth, inside):
        r = self.r
        options = [lambda: test(r.choice(['>', '<', '>=', '<=', '=', '<>']), self.number(depth, inside), fixed(r.choice([0, 1, 3, 20, 100])))] * 3
        options += [lambda: blank_test(self.number(depth, inside)), lambda: has_one(r.choice([CATEGORY, REGION, YEAR])), lambda: test('=', selected_value(r.choice([CATEGORY, REGION])), fixed('North')),
                    lambda: test('>', self.number(depth, inside), self.number(depth, inside))]
        if depth > 0:
            options.append(lambda: both(r.choice(['&&', '||']), self.condition(depth - 1, inside), self.condition(depth - 1, inside)))
        return r.choice(options)()

    def pattern(self):
        """What people put together from these: a variable or two, a filter over members, a share."""
        r, name = self.r, self.name
        revenue, orders = measure('Revenue', MEASURES['Revenue']), measure('Order Count', MEASURES['Order Count'])
        amount = r.choice([revenue, orders, measure('Units', MEASURES['Units']), measure('Average Order', MEASURES['Average Order'])])
        member, last, first = r.choice([PRODUCT, ORDER_CUSTOMER, CATEGORY, CUSTOMER, MONTH]), of_column('MAX', DAY), of_column('MIN', DAY)
        dates = r.choice([lambda: all_table('Date'), lambda: all_of(DAY)])
        started = lambda: calc(of_column('MIN', ORDER_DATE), change_gone('Date'))
        is_open = lambda day: both('&&', test('<=', cell(ORDER_DATE), day), both('||', blank_test(cell(SHIP_DATE)), test('>', cell(SHIP_DATE), day)))
        return r.choice([
            lambda: let(name(), last, lambda d: calc(amount, change_table(filtered(dates(), test('<=', cell(DAY), d))))),
            lambda: let(name(), last, lambda d: calc(amount, change_table(filtered(dates(), test('<=', cell(DAY), d))), change_test(STATUS, '=', 'Paid'))),
            lambda: let(name(), first, lambda a: let(name(), last, lambda z: count_rows(filtered(values_of(ORDER_CUSTOMER), let(name(), started(), lambda f: both('&&', test('>=', f, a), test('<=', f, z))))))),
            lambda: let(name(), first, lambda a: count_rows(together(r.choice(['INTERSECT', 'EXCEPT']), values_of(ORDER_CUSTOMER), calculated_table(values_of(ORDER_CUSTOMER), [change_table(filtered(dates(), test('<', cell(DAY), a)))])))),
            lambda: let_table(name(), top(r.choice([1, 2]), r.choice([values_of, all_of])(member), revenue), lambda t: two('/', calc(revenue, change_table(t)), revenue)),
            lambda: let_table(name(), top(2, values_of(member), revenue), lambda t: over('SUM', t, amount)),
            lambda: let(name(), last, lambda d: count_rows(filtered(bare('Orders'), is_open(d)))),
            lambda: let(name(), last, lambda d: calc(count_rows(filtered(bare('Orders'), is_open(d))), change_gone('Date'))),
            lambda: let(name(), revenue, lambda whole: over('SUM', values_of(member), square(two('/', revenue, whole)))),
            lambda: let(name(), over('AVERAGE', values_of(member), amount), lambda a: count_rows(filtered(values_of(member), test('>', amount, a)))),
            lambda: over(r.choice(['MEDIAN', 'AVERAGE', 'MAX', 'MIN']), r.choice([values_of(member), filtered(values_of(member), test('>', orders, fixed(1)))]), amount),
            lambda: over('SUM', filtered(values_of(member), test('<=', rank(member, revenue), fixed(2))), amount) if member != MONTH else amount,
            lambda: over('SUM', bare('Orders'), two('*', cell(QUANTITY), related(COST))),
            lambda: over(r.choice(['SUM', 'AVERAGE', 'MAX']), filtered(bare('Orders'), test('=', related(r.choice([CATEGORY, REGION])), fixed(r.choice(['Bikes', 'North'])))), cell(AMOUNT)),
            lambda: calc(amount, change_table(filtered(bare('Orders'), test('>', two('-', cell(PRICE), related(COST)), fixed(3))))),
            lambda: two('/', amount, calc(amount, change_selected(r.choice([None, 'Products', CATEGORY, REGION])))),
            lambda: two('/', amount, calc(amount, change_gone(r.choice([CATEGORY, REGION, 'Products', 'Customers', YEAR])))),
            lambda: let_table(name(), with_column(summarize(*r.sample([CATEGORY, YEAR, ORDER_CUSTOMER, REGION], 2)), 'x', amount), lambda t: over(r.choice(['MAX', 'AVERAGE', 'MEDIAN']), t, cell(('', 'x')))),
            lambda: let_table(name(), with_column(all_of(member), 'x', revenue), lambda t: let(name(), revenue, lambda mine: count_rows(filtered(t, test('>', cell(('', 'x')), mine))))),
            lambda: two('-', amount, let(name(), last, lambda d: calc(amount, change_table(filtered(dates(), both('&&', test('<=', cell(DAY), d), test('>', cell(DAY), Node(f'{d.dax} - 90', lambda env: (d.value(env) or DAY_ZERO) - timedelta(90))))))))),
        ])()

    def number(self, depth, inside=False):
        r = self.r
        if depth <= 0:
            return self.base()
        less = lambda: self.number(depth - 1, inside)
        options = [lambda: calc(less(), *[self.change(inside) for _ in range(r.choice([1, 1, 2]))])] * 4
        options += [lambda: over(r.choice(['SUM', 'AVERAGE', 'MAX', 'MIN', 'COUNT']), self.table(depth - 1), self.number(depth - 1, True))] * 4
        options += [lambda: count_rows(self.table(depth))] * 2
        options += [lambda: two(r.choice('+-*//'), less(), less())] * 2
        options += [lambda: when(self.condition(depth - 1, inside), less(), r.choice([None, fixed(0), less()])), lambda: coalesce(less(), fixed(0))]
        options += [lambda: let(self.name(), less(), lambda v: two(r.choice('/-*'), self.number(depth - 1, inside), v)),
                    lambda: let(self.name(), less(), lambda v: count_rows(filtered(self.table(0), test(r.choice(['>', '>=', '<']), self.number(0, True), v)))),
                    lambda: let(self.name(), less(), lambda v: calc(v, self.change(inside))),
                    lambda: let_table(self.name(), with_column(self.table(0), 'x', self.number(depth - 1, True)), lambda t: over(r.choice(['SUM', 'MAX', 'AVERAGE']), t, cell(('', 'x')))),
                    lambda: let_table(self.name(), self.table(depth - 1), lambda t: two('/', over('SUM', t, self.number(0, True)), count_rows(t)))]
        if not inside:
            options += [lambda: rank(r.choice([CATEGORY, REGION, PRODUCT]), measure('Revenue', MEASURES['Revenue']), r.choice(['DESC', 'ASC']), r.choice(['SKIP', 'DENSE']), r.random() < .4)]
        return r.choice(options)()


def signed(a):
    return Node(f'-({a.dax})' if a.dax.startswith('-') else f'-{a.dax}', lambda env: None if a.value(env) is None else -a.value(env))


def by_sign(a, b):
    return Node(f'({a.dax} / {b.dax})', lambda env: over_zero(a.value(env), b.value(env)))


def called(name, a, work, *more):
    def value(env):
        there = a.value(env)
        return None if there is None else work(there)
    return Node(f'{name}({",".join([a.dax, *map(str, more)])})', value)


def if_error(a, b):
    def value(env):
        before = len(by_zero)
        there = a.value(env)
        if len(by_zero) > before:
            del by_zero[before:]        # caught, so nothing around it sees it
            return b.value(env)
        if isinstance(there, float) and not math.isfinite(there):
            raise Unsure('an error in a variable')
        return there
    return Node(f'IFERROR({a.dax},{b.dax})', value)


def switch(pairs, other, on=None):
    """SWITCH(TRUE(), test, value, …) or, with `on`, SWITCH(on, constant, value, …)."""
    def value(env):
        there = on and on.value(env)
        for one, result in pairs:
            if one.value(env) if on is None else there is not None and compare('=', there, one.value(env)):
                return result.value(env)
        return other and other.value(env)
    written_pairs = ",".join(f"{one.dax},{result.dax}" for one, result in pairs)
    return Node(f'SWITCH({"TRUE()" if on is None else on.dax},{written_pairs}{"," + other.dax if other else ""})', value)


def opposite(a):
    return Node(f'NOT({a.dax})', lambda env: not a.value(env))


def beside(text, a):
    return Node(f'"{text}" & {a.dax}', lambda env: text + as_text(a.value(env)))


def shifted(dax, n):
    return date_rows(dax, lambda env: calculate(lambda at: {months(day, n) for day in seen_days(at)}, [], env))


class Everyday(Writer):
    """What people write around their measures. Two numbers that were worked out are compared often, and each can be blank."""

    def measure(self):
        name = self.r.choice(list(MEASURES))
        return self.r.choice([measure(name, MEASURES[name])] * 3 + [of_column('SUM', AMOUNT), of_column('AVERAGE', AMOUNT), count_rows(bare('Orders')), of_column('SUM', QUANTITY), of_column('MAX', AMOUNT)])

    def filters(self):
        r = self.r
        return [r.choice([lambda: change_test(CATEGORY, r.choice(['=', '=', '<>']), r.choice(['Bikes', 'Gear', 'Tools', 'Boats'])), lambda: change_test(STATUS, '=', r.choice(['Paid', 'Open', 'Refunded'])),
                          lambda: change_test(REGION, r.choice(['=', '<>']), r.choice(['North', 'South', 'West'])), lambda: change_test(YEAR, '=', r.choice([2023, 2024, 2025])),
                          lambda: change_test(AMOUNT, r.choice(['>', '<', '<>']), r.choice([0, 20])), lambda: change_gone(r.choice([CATEGORY, REGION, YEAR, 'Products', 'Customers', 'Date'])),
                          lambda: change_table(shifted("SAMEPERIODLASTYEAR('Date'[Date])", -12)), lambda: change_table(shifted("DATEADD('Date'[Date],-1,YEAR)", -12)), lambda: change_table(year_so_far())])()
                for _ in range(r.choice([1, 1, 1, 2]))]

    def row_number(self):
        """What a sum over the orders adds up."""
        r = self.r
        a, b = cell(r.choice([AMOUNT, QUANTITY, PRICE])), cell(r.choice([AMOUNT, QUANTITY, PRICE]))
        return r.choice([lambda: two('*', a, b), lambda: two('/', a, b), lambda: by_sign(a, b), lambda: two('-', a, b), lambda: when(test(r.choice(['>', '<>', '=']), a, b), a, r.choice([None, fixed(0), b])),
                         lambda: when(test('=', cell(STATUS), fixed('Paid')), a, fixed(0)), lambda: called('ROUND', two('/', a, b), lambda x: rounded(x, 1), 1), lambda: coalesce(a, b), lambda: a])()

    def number(self, depth, inside=False):
        r = self.r
        if depth <= 0:
            return self.measure()
        less = lambda: self.number(depth - 1, inside)
        members = lambda: values_of(r.choice([CATEGORY, REGION, PRODUCT, CUSTOMER, STATUS, ORDER_CUSTOMER]))

        def share():
            """A share of a total, a change on the year before, or the year so far: often again inside a CALCULATE that picks something."""
            whole = r.choice([lambda: change_gone(r.choice([CATEGORY, REGION, YEAR, 'Products', 'Customers', 'Date', 'Orders'])), lambda: change_except('Customers', REGION),
                              lambda: change_table(all_of(r.choice([CATEGORY, REGION, YEAR]))), lambda: change_table(shifted("SAMEPERIODLASTYEAR('Date'[Date])", -12)), lambda: change_table(year_so_far())])()
            part = less()
            return r.choice([lambda: two('/', part, calc(part, whole)), lambda: two('/', two('-', part, calc(part, whole)), calc(part, whole)), lambda: calc(part, whole)])()
        return r.choice([share, share, lambda: calc(share(), *self.filters()), lambda: calc(share(), *self.filters())] + [lambda: calc(less(), *self.filters())] * 4 + [lambda: two('/', less(), less())] * 2 + [lambda: by_sign(less(), less())] * 2 + [
            lambda: two(r.choice('+-'), less(), less()), lambda: two('*', less(), fixed(r.choice([2, 100]))), lambda: two('-', fixed(1), two('/', less(), less())), lambda: two('-', fixed(1), by_sign(less(), less())),
            lambda: when(self.condition(depth - 1, inside), less(), r.choice([None, fixed(0), less(), less()])), lambda: when(self.condition(depth - 1, inside), less(), less()),
            lambda: switch([(self.condition(depth - 1, inside), less()) for _ in range(r.choice([1, 2]))], r.choice([None, less(), fixed(0)])),
            lambda: switch([(fixed(n), less()) for n in r.sample([0, 1, 2, 3, 6], 2)], r.choice([None, less()]), on=r.choice([measure('Order Count', MEASURES['Order Count']), of_column('SUM', QUANTITY)])),
            lambda: called('ROUND', less(), lambda a: rounded(a, digits), digits) if (digits := r.choice([0, 1, 2, -1])) is not None else None,
            lambda: if_error(r.choice([by_sign, by_sign, lambda a, b: two('/', a, b)])(less(), less()), r.choice([fixed(0), less()])), lambda: coalesce(less(), r.choice([fixed(0), less()])),
            lambda: called('ABS', less(), abs), lambda: called('INT', less(), lambda a: a if not math.isfinite(a) else math.floor(a + 1e-12 * abs(a))), lambda: signed(less()),
            lambda: let(self.name(), less(), lambda v: r.choice([lambda: when(test(r.choice(['>', '=', '<>', '<']), v, less()), v, r.choice([None, less()])), lambda: two('/', two('-', less(), v), v), lambda: by_sign(less(), v)])(), True),
            lambda: over(r.choice(['SUM', 'SUM', 'AVERAGE', 'MAX', 'MIN']), bare('Orders'), self.row_number()), lambda: over('SUM', filtered(bare('Orders'), test(r.choice(['>', '<']), cell(AMOUNT), fixed(r.choice([0, 20])))), self.row_number()),
            lambda: over(r.choice(['SUM', 'AVERAGE', 'MAX', 'MIN']), members(), self.number(depth - 1, True)),
            lambda: over('SUM', members(), when(self.condition(depth - 1, True), self.number(depth - 1, True), r.choice([None, fixed(0)])))])()

    def condition(self, depth, inside):
        r = self.r
        less = lambda: self.number(depth, inside)
        options = [lambda: test(r.choice(['>', '<', '>=', '<=', '=', '<>']), less(), less())] * 5 + [lambda: test(r.choice(['>', '<', '>=', '<=', '=', '<>']), less(), fixed(r.choice([0, 0, 1, 20])))] * 3
        options += [lambda: blank_test(less()), lambda: has_one(r.choice([CATEGORY, REGION, YEAR])), lambda: test('=', selected_value(r.choice([CATEGORY, REGION])), fixed(r.choice(['Bikes', 'North'])))]
        if depth > 0:
            options += [lambda: both(r.choice(['&&', '||']), self.condition(depth - 1, inside), self.condition(depth - 1, inside)), lambda: opposite(self.condition(depth - 1, inside))]
        return r.choice(options)()

    def formula(self):
        r, depth = self.r, self.r.choice([1, 1, 2, 2, 3])
        return r.choice([lambda: self.number(depth)] * 6 + [lambda: when(self.condition(depth - 1, False), fixed('up'), r.choice([None, fixed('down')])), lambda: beside(r.choice(['n: ', '']), self.number(depth - 1))])()


# ── the visual
class AroundATable(Everyday):
    """A table as the filter of a CALCULATE, around a measure with or without a filter of its own."""

    def table(self):
        r, column, measured = self.r, self.r.choice([STATUS, CATEGORY, PRODUCT, REGION, CUSTOMER, YEAR, ORDER_CUSTOMER]), self.measure()
        return r.choice([lambda: filtered(bare('Orders'), test(r.choice(['>', '<>']), cell(r.choice([AMOUNT, QUANTITY])), fixed(r.choice([1, 20])))),
                         lambda: filtered(all_table('Orders'), test('>', cell(QUANTITY), fixed(1))), lambda: filtered(bare('Products'), test('>', cell(COST), fixed(5))),
                         lambda: filtered(values_of(column), test('>', measured, fixed(r.choice([1, 3, 40])))), lambda: filtered(all_of(column), test('>', measured, fixed(3))),
                         lambda: filtered(values_of(STATUS), test('<>', cell(STATUS), fixed('Cancelled'))), lambda: filtered(values_of(CATEGORY), test('<>', cell(CATEGORY), fixed('Gear'))),
                         lambda: values_of(column)])()

    def formula(self):
        r, measured = self.r, self.measure()
        change = r.choice([lambda: change_test(STATUS, '=', 'Paid', r.random() < .3), lambda: change_test(CATEGORY, '=', 'Bikes'), lambda: change_test(REGION, '=', 'North'), lambda: change_test(YEAR, '=', 2024),
                           lambda: change_gone(r.choice(['Products', 'Customers', 'Orders', STATUS, CATEGORY, PRODUCT, REGION, YEAR]))])()
        inner = r.choice([lambda: measured, lambda: calc(measured, change), lambda: calc(measured, change), lambda: two('/', measured, calc(measured, change)), lambda: two('-', calc(measured, change), measured)])()
        return calc(inner, change_table(self.table()))


def column_values(column, env):
    return [row[column] for row in distinct(rows_of(column[0], env, blank=True), [column])]


def visual(node, by, page, divided=None):
    """What the visual shows: {its group's values: the number}, with the blank ones left out. `page` is (column, operator, value). `divided`
    collects the groups for which something was divided by zero on the way.

    The filters on the columns of one table are one filter: the combinations of those columns, and of the visual's own columns of that
    table, that the table holds under all of them. So a formula that takes one of them away leaves the others the values they have
    together. The value of the row is a filter of its own beside it."""
    picked = {}
    for column, op, value in page:
        rows = [row for row in all_of(column).value(Env()) if (key(row[column]) in {key(v) for v in value} if op == 'in' else compare(op, row[column], value))]
        picked.setdefault(column[0], []).append(as_filter(rows, (column,)))
    whole, selected = {}, []
    for table, filters in picked.items():
        own = [c for c in by if c[0] == table]
        columns = tuple(dict.fromkeys([*(names[0] for names, _ in filters), *own]))
        whole[table] = as_filter(rows_of(table, Env(filters=tuple(filters)), blank=True), columns)
        if any(names[0] in own for names, _ in filters):
            selected.append(as_filter(rows_of(table, Env(filters=tuple(filters)), blank=True), tuple(own)))
    start = Env(filters=tuple(whole.values()), selected=tuple(selected), grouped=tuple(by))
    cells = [()]
    for table in dict.fromkeys(c[0] for c in by):
        mine = [c for c in by if c[0] == table]
        there = Env(filters=(whole[table],) if table in whole else ())
        cells = [(*cell_, *((c, row[c]) for c in mine)) for cell_ in cells for row in distinct(rows_of(table, there, blank=True), mine)]
    out = {}
    for each in cells:
        by_zero.clear()
        value = node.value(start._replace(filters=(*start.filters, *(((c,), frozenset([(key(v),)])) for c, v in each))))
        at = tuple(key(dict(each)[c]) for c in by)
        if by_zero and divided is not None:
            divided.add(at)
        if value is not None:
            out[at] = value
    return out
