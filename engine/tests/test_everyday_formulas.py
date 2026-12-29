"""The formulas of an ordinary sales report, translated as a report's tiles are and run on untidy rows. Each answer is worked out
here in plain Python, for the whole report, for each month, category, region and year, and under a page's or a tile's filter."""
from collections import Counter
from datetime import date, timedelta
import json
from pathlib import Path
import tempfile
import unittest

import plain_pytest  # noqa: F401  the engine's path, or a skip where its packages are missing
from engine_steps import Runner
from shop import CUSTOMERS, DAY_ZERO, LISTED, ORDERS, PRODUCTS, Context, database, write_report

PAGE_2024, BIKES, SINCE = ('Date', 'Year', 'in', [2024]), ('Products', 'Category', 'in', ['Bikes']), ('Date', 'Date', '>=', date(2024, 2, 1))
OVER_50 = ('Orders', 'Revenue', '>', 50)
# The breakdown and the filters that each formula is shown with.
TILES = {'whole': (None, []), 'by month': (('Date', 'Year Month'), []), 'by category in 2024': (('Products', 'Category'), [PAGE_2024]),
         'by region, bikes': (('Customers', 'Region'), [BIKES]), 'by year since February 2024': (('Date', 'Year'), [SINCE]),
         'by category over 50': (('Products', 'Category'), [OVER_50]), 'by month over 50': (('Date', 'Year Month'), [OVER_50])}


def total(rows, value=lambda order: order.amount):
    found = [each for each in map(value, rows) if each is not None]
    return sum(found) if found else None


def revenue(c):
    return total(c.orders())


def zero(value):
    return value or 0


def divide(one, other):
    return None if one is None or not other else one / other


def mean(values):
    found = [value for value in values if value is not None]
    return sum(found) / len(found) if found else None


def count(rows):
    return sum(1 for _ in rows) or None


def highest(values):
    return max((value for value in values if value is not None), default=None)


def percentile(values, share):
    found = sorted(value for value in values if value is not None)
    if not found:
        return None
    place = (len(found) - 1) * share
    low = int(place)
    return found[low] + (found[min(low + 1, len(found) - 1)] - found[low]) * (place - low)


def paid(c):
    return total(order for order in c.orders() if order.status == 'Paid')


def customer_region(order):
    return LISTED['Customers'].get(order.customer, (None,) * 3)[2]


# ── dates
def month_end(year, month):
    return date(year + month // 12, month % 12 + 1, 1) - timedelta(1)


def on(c, days, value=revenue):
    days = set(days)
    return value(c.without('Date').where('Date', lambda member: member is not None and member[0] in days))


def every_day(first, last):
    return [first + timedelta(n) for n in range((last - first).days + 1)]


def months_back(day, months):
    at = day.year * 12 + day.month - 1 - months
    end = month_end(at // 12, at % 12 + 1)
    return end if day == month_end(day.year, day.month) or day.day > end.day else end.replace(day=day.day)


def moved(months):
    """The days of the row, each that many months earlier. A month that is there to its end is moved to the end of the other."""
    def answer(c):
        days = c.days()
        found = [months_back(day, months) if day != month_end(day.year, day.month) or day - timedelta(1) in days else min(
            months_back(day.replace(day=1), months) + timedelta(day.day - 1), months_back(day, months)) for day in days]
        for day in days:
            if day == month_end(day.year, day.month) and day - timedelta(1) in days:
                end = months_back(day, months)
                found += [end.replace(day=n) for n in range(min(day.day, end.day), end.day + 1)]
        return on(c, found)
    return answer


def year_to_date(value=revenue):
    return lambda c: on(c, every_day(date(c.days()[-1].year, 1, 1), c.days()[-1]), value) if c.days() else None


def last_months(months):
    return lambda c: (on(c, every_day(months_back(c.days()[-1], months) + timedelta(1), c.days()[-1])) if c.days() else None)


def month_before(c):
    if not c.days():
        return None
    end = c.days()[0].replace(day=1) - timedelta(1)
    return on(c, every_day(end.replace(day=1), end))


def up_to(selected=False, value=revenue):
    """Every day up to the row's last. An order whose date is not in the calendar counts on every row: DAX reads the blank date
    as the first of all days."""
    def answer(c):
        end = c.days()[-1] if c.days() else DAY_ZERO
        return value(c.without('Date', selected=selected).where('Date', lambda member: (member[0] if member else DAY_ZERO) <= end))
    return answer


def up_to_month(selected):
    def answer(c):
        end = max((member[4] for member in c.members('Date') if member), default=0)
        return revenue(c.without(('Date', 'Year Month'), selected=selected).where('Date', lambda month: zero(month) <= end, 'Year Month'))
    return answer


def in_year(back, to_the_day=False):
    def answer(c):
        year = max((member[1] for member in c.members('Date') if member), default=0) - back
        end = c.days()[-1] if c.days() else DAY_ZERO
        return revenue(c.without('Date').where('Date', lambda member: (member[1] if member else 0) == year and (
            not to_the_day or (member[0] if member else DAY_ZERO) <= end)))
    return answer


def last_days(days):
    def answer(c):
        end = c.days()[-1] if c.days() else DAY_ZERO
        return revenue(c.without('Date').where('Date', lambda member: end - timedelta(days) < (member[0] if member else DAY_ZERO) <= end))
    return answer


def new_customers(c):
    first = {}
    for order in c.without('Date').orders():
        if order.date and order.date < first.get(order.customer, date.max):
            first[order.customer] = order.date
    start = c.days()[0] if c.days() else DAY_ZERO
    return count(customer for customer in {order.customer for order in c.orders()} if first.get(customer, DAY_ZERO) >= start)


def days_between(late, early):
    return ((late or DAY_ZERO) - (early or DAY_ZERO)).days if late or early else None


# ── one value for each member
def each(table, column=None):
    """Revenue for each member of a table (its blank member too), or for each value of one of its columns."""
    def answer(c):
        at = {'Customer ID': 0, 'Year Month': 4, 'Date': 0, 'Category': 2, 'Region': 2, 'Product Name': 1}[column]
        values = {None if member is None else member[at] for member in c.members(table)}
        return {value: revenue(c.where(table, lambda got, value=value: got == value, column)) for value in values}
    return answer


def listed_customers(c):
    return [value for key, value in each('Customers', 'Customer ID')(c).items() if key is not None]


def top_three(everything):
    def answer(c):
        within = c.without(('Products', 'Product Name')) if everything else c
        sold = each('Products', 'Product Name')(within)
        if everything:
            sold = {**{product[1]: revenue(within.where('Products', lambda got, name=product[1]: got == name, 'Product Name'))
                       for product in PRODUCTS}, **sold}
        if not sold:
            return None
        last = sorted(map(zero, sold.values()), reverse=True)[:3][-1]
        return revenue(within.where('Products', lambda name: zero(sold.get(name)) >= last, 'Product Name'))
    return answer


DATES = "'Date'[Date]"
LAST_YEAR = f'CALCULATE([Revenue],SAMEPERIODLASTYEAR({DATES}))'
ALL_YEAR = "FILTER(ALL('Date'),'Date'[Year]=MAX('Date'[Year])-1)"
FORMULAS = {   # what the report calls it: (the formula, the answer)
    'Revenue': ('SUM(Orders[Amount])', revenue),
    'Order Count': ('COUNTROWS(Orders)', lambda c: count(c.orders())),
}
RUNNING_TOTALS = {
    'over the table': (f"CALCULATE([Revenue],FILTER(ALL('Date'),{DATES}<=MAX({DATES})))", up_to()),
    'over the column': (f'CALCULATE([Revenue],FILTER(ALL({DATES}),{DATES}<=MAX({DATES})))', up_to()),
    'over the selection': (f"CALCULATE([Revenue],FILTER(ALLSELECTED('Date'),{DATES}<=MAX({DATES})))", up_to(True)),
    'as Power BI writes it': (f'CALCULATE([Revenue],FILTER(ALLSELECTED({DATES}),ISONORAFTER({DATES},MAX({DATES}),DESC)))', up_to(True)),
    'the other way round': (f"CALCULATE([Revenue],FILTER(ALL('Date'),MAX({DATES})>={DATES}))", up_to()),
    'in short': (f'CALCULATE([Revenue],{DATES}<=MAX({DATES}))', up_to()),
    'with a variable': (f"VAR d=MAX({DATES}) RETURN CALCULATE([Revenue],FILTER(ALLSELECTED('Date'),{DATES}<=d))", up_to(True)),
    'with a variable, in short': (f"VAR d=MAX({DATES}) RETURN CALCULATE([Revenue],{DATES}<=d,REMOVEFILTERS('Date'))", up_to()),
    'of orders': (f"CALCULATE(COUNTROWS(Orders),FILTER(ALL('Date'),{DATES}<=MAX({DATES})))", up_to(value=lambda c: count(c.orders()))),
    'by month': ("CALCULATE([Revenue],FILTER(ALLSELECTED('Date'[Year Month]),'Date'[Year Month]<=MAX('Date'[Year Month])))", up_to_month(True)),
    'by month, of all': ("CALCULATE([Revenue],FILTER(ALL('Date'[Year Month]),'Date'[Year Month]<=MAX('Date'[Year Month])))", up_to_month(False)),
    'as a share': (f"DIVIDE(CALCULATE([Revenue],FILTER(ALL('Date'),{DATES}<=MAX({DATES}))),CALCULATE([Revenue],ALL('Date')))",
                   lambda c: divide(up_to()(c), revenue(c.without('Date')))),
}
PERIODS = {
    'year to date': (f'TOTALYTD([Revenue],{DATES})', year_to_date()),
    'customers this year': (f'CALCULATE(DISTINCTCOUNT(Orders[Customer ID]),DATESYTD({DATES}))',
                            year_to_date(lambda c: count({order.customer for order in c.orders()}))),
    'last year': (LAST_YEAR, moved(12)),
    'month before': (f'CALCULATE([Revenue],DATEADD({DATES},-1,MONTH))', moved(1)),
    'quarter before': (f'CALCULATE([Revenue],DATEADD({DATES},-1,QUARTER))', moved(3)),
    'whole month before': (f'CALCULATE([Revenue],PREVIOUSMONTH({DATES}))', month_before),
    'growth': (f'DIVIDE([Revenue]-{LAST_YEAR},{LAST_YEAR})', lambda c: divide(zero(revenue(c)) - zero(moved(12)(c)), moved(12)(c))),
    'last twelve months': (f'CALCULATE([Revenue],DATESINPERIOD({DATES},MAX({DATES}),-12,MONTH))', last_months(12)),
    'last day': (f'CALCULATE([Revenue],LASTDATE({DATES}))', lambda c: on(c, c.days()[-1:])),
    'first day': (f'CALCULATE([Revenue],FIRSTDATE({DATES}))', lambda c: on(c, c.days()[:1])),
    'year to date by hand': (f"CALCULATE([Revenue],FILTER(ALL('Date'),'Date'[Year]=MAX('Date'[Year]) && {DATES}<=MAX({DATES})))", in_year(0, True)),
    'year before by hand': (f'CALCULATE([Revenue],{ALL_YEAR})', in_year(1)),
    'year before with variables': ("VAR y=MAX('Date'[Year]) VAR p=y-1 RETURN CALCULATE([Revenue],ALL('Date'),'Date'[Year]=p)", in_year(1)),
    'growth by hand': (f'VAR p=CALCULATE([Revenue],{ALL_YEAR}) RETURN DIVIDE([Revenue]-p,p)',
                       lambda c: divide(zero(revenue(c)) - zero(in_year(1)(c)), in_year(1)(c))),
    'last thirty days': (f"CALCULATE([Revenue],FILTER(ALL('Date'),{DATES}>MAX({DATES})-30 && {DATES}<=MAX({DATES})))", last_days(30)),
    'only 2024': ("CALCULATE([Revenue],FILTER(ALL('Date'),'Date'[Year]=2024))",
                  lambda c: revenue(c.without('Date').where('Date', lambda year: year == 2024, 'Year'))),
    'by ship date': (f'CALCULATE([Revenue],USERELATIONSHIP(Orders[Ship Date],{DATES}))', lambda c: total(c.orders(by='ship'))),
}
PEOPLE = {
    'new customers': (f"COUNTROWS(FILTER(VALUES(Orders[Customer ID]),CALCULATE(MIN(Orders[Order Date]),ALL('Date'))>=MIN({DATES})))", new_customers),
    'new customers with a variable': (f"VAR s=MIN({DATES}) RETURN COUNTROWS(FILTER(VALUES(Orders[Customer ID]),"
                                      "CALCULATE(MIN(Orders[Order Date]),REMOVEFILTERS('Date'))>=s))", new_customers),
    'average for a customer': ('AVERAGEX(VALUES(Customers[Customer ID]),[Revenue])', lambda c: mean(each('Customers', 'Customer ID')(c).values())),
    'average of related orders': ('AVERAGEX(Customers,SUMX(RELATEDTABLE(Orders),Orders[Amount]))', lambda c: mean(listed_customers(c))),
    'orders of a customer': ('AVERAGEX(Customers,COUNTROWS(RELATEDTABLE(Orders)))', lambda c: mean(
        Counter(order.customer for order in c.orders()).get(customer[0]) for customer in c.members('Customers') if customer)),
    'large customers': ('COUNTROWS(FILTER(Customers,[Revenue]>70))', lambda c: count(value for value in listed_customers(c) if zero(value) > 70)),
    'silent customers': ('COUNTROWS(FILTER(Customers,ISBLANK([Revenue])))', lambda c: count(value for value in listed_customers(c) if value is None)),
    'repeat customers': ('COUNTROWS(FILTER(VALUES(Orders[Customer ID]),CALCULATE(COUNTROWS(Orders))>1))',
                         lambda c: count(times for times in Counter(order.customer for order in c.orders()).values() if times > 1)),
    'average by SUMMARIZE': ('AVERAGEX(SUMMARIZE(Orders,Orders[Customer ID]),[Revenue])', lambda c: mean(
        total(order for order in c.orders() if order.customer == customer) for customer in {order.customer for order in c.orders()})),
    'customers and products': ('COUNTROWS(SUMMARIZE(Orders,Orders[Customer ID],Orders[Product ID]))',
                               lambda c: count({(order.customer, order.product) for order in c.orders()})),
    'best month': ("MAXX(ADDCOLUMNS(VALUES('Date'[Year Month]),\"r\",[Revenue]),[r])", lambda c: highest(each('Date', 'Year Month')(c).values())),
    'top three of all products': ('CALCULATE([Revenue],TOPN(3,ALL(Products[Product Name]),[Revenue]))', top_three(True)),
    'top three on the row': ('CALCULATE([Revenue],TOPN(3,VALUES(Products[Product Name]),[Revenue]))', top_three(False)),
}
DAYS = {
    'late': ('COUNTROWS(FILTER(Orders,Orders[Ship Date]-Orders[Order Date]>7))',
             lambda c: count(order for order in c.orders() if zero(days_between(order.ship, order.date)) > 7)),
    'late inside CALCULATE': ('CALCULATE(COUNTROWS(Orders),FILTER(Orders,Orders[Ship Date]-Orders[Order Date]>7))',
                              lambda c: count(order for order in c.orders() if zero(days_between(order.ship, order.date)) > 7)),
    'late with DATEDIFF': ('COUNTROWS(FILTER(Orders,DATEDIFF(Orders[Order Date],Orders[Ship Date],DAY)>7))',
                           lambda c: count(order for order in c.orders() if order.ship and order.date and (order.ship - order.date).days > 7)),
    'after the promise': ('COUNTROWS(FILTER(Orders,Orders[Ship Date]>Orders[Order Date]+7))', lambda c: count(
        order for order in c.orders() if (order.ship or DAY_ZERO) > (order.date or DAY_ZERO) + timedelta(7))),
    'days to ship': ('AVERAGEX(Orders,INT(Orders[Ship Date]-Orders[Order Date]))',
                     lambda c: mean(days_between(order.ship, order.date) for order in c.orders())),
    'days covered': ('MAX(Orders[Order Date])-MIN(Orders[Order Date])', lambda c: (lambda days: (max(days) - min(days)).days if days else None)(
        [order.date for order in c.orders() if order.date])),
    'days since the last order': (f'DATEDIFF(MAX(Orders[Order Date]),MAX({DATES}),DAY)', lambda c: (
        c.days()[-1] - highest(order.date for order in c.orders())).days if c.days() and highest(order.date for order in c.orders()) else None),
    'shipped after it was ordered': ('COUNTROWS(FILTER(Orders,Orders[Ship Date]>Orders[Order Date]))', lambda c: count(
        order for order in c.orders() if (order.ship or DAY_ZERO) > (order.date or DAY_ZERO))),
    'not shipped': ('CALCULATE([Order Count],Orders[Ship Date]=BLANK())', lambda c: count(order for order in c.orders() if not order.ship)),
    'shipped': ('CALCULATE([Order Count],Orders[Ship Date]<>BLANK())', lambda c: count(order for order in c.orders() if order.ship)),
}
FILTERS = {
    'large orders': ('CALCULATE([Order Count],FILTER(Orders,Orders[Quantity]>1))', lambda c: count(order for order in c.orders() if order.quantity > 1)),
    'dear products': ('CALCULATE([Revenue],FILTER(Products,Products[Unit Cost]>4))',
                      lambda c: total(order for order in c.orders() if LISTED['Products'][order.product][3] > 4)),
    'customers of dear products': ('CALCULATE(DISTINCTCOUNT(Orders[Customer ID]),FILTER(Products,Products[Unit Cost]>4))',
                                   lambda c: count({order.customer for order in c.orders() if LISTED['Products'][order.product][3] > 4})),
    'dear products of all': ('CALCULATE([Revenue],FILTER(ALL(Products),Products[Unit Cost]>4))',
                             lambda c: total(order for order in c.without('Products').orders() if LISTED['Products'][order.product][3] > 4)),
    'outside the north': ('CALCULATE([Revenue],Customers[Region]<>"North")',
                          lambda c: total(order for order in c.without(('Customers', 'Region')).orders() if customer_region(order) != 'North')),
    'paid or open': ('CALCULATE([Revenue],Orders[Status]="Paid" || Orders[Status]="Open")',
                     lambda c: total(order for order in c.orders() if order.status in ('Paid', 'Open'))),
    'neither cancelled nor refunded': ('CALCULATE([Revenue],NOT Orders[Status] IN {"Cancelled","Refunded"})',
                                       lambda c: total(order for order in c.orders() if order.status not in ('Cancelled', 'Refunded'))),
    'above the average': ('VAR a=AVERAGE(Orders[Amount]) RETURN COUNTROWS(FILTER(Orders,Orders[Amount]>a))', lambda c: count(
        order for order in c.orders() if zero(order.amount) > zero(mean(order.amount for order in c.orders())))),
    'below the list price': ('COUNTROWS(FILTER(Orders,Orders[Amount]<=Orders[Unit Price]))',
                             lambda c: count(order for order in c.orders() if zero(order.amount) <= order.price)),
}
VALUES = {
    'margin': ('SUMX(Orders,Orders[Quantity]*(Orders[Unit Price]-RELATED(Products[Unit Cost])))', lambda c: total(
        c.orders(), lambda order: order.quantity * (order.price - LISTED['Products'][order.product][3]))),
    'paid share, or none': ('DIVIDE(CALCULATE([Revenue],Orders[Status]="Paid"),[Revenue],0)', lambda c: divide(paid(c), revenue(c)) if revenue(c) else 0),
    'nothing is zero': ('[Revenue]+0', lambda c: zero(revenue(c))),
    'blank is zero': ('IF(ISBLANK([Revenue]),0,[Revenue])', lambda c: zero(revenue(c))),
    'repeat customers, or zero': ('COALESCE(COUNTROWS(FILTER(VALUES(Orders[Customer ID]),CALCULATE(COUNTROWS(Orders))>1)),0)', lambda c: count(
        times for times in Counter(order.customer for order in c.orders()).values() if times > 1) or 0),
    'average for a customer, or zero': ('AVERAGEX(VALUES(Customers[Customer ID]),[Revenue])+0', lambda c: zero(mean(each('Customers', 'Customer ID')(c).values()))),
    'whether that average is good': ('IF(AVERAGEX(VALUES(Customers[Customer ID]),[Revenue])>50,1,0)', lambda c: int(
        zero(mean(each('Customers', 'Customer ID')(c).values())) > 50)),
    'last year, or zero': (f'COALESCE({LAST_YEAR},0)', lambda c: zero(moved(12)(c))),
    'whether it passed a hundred': (f"IF(CALCULATE([Revenue],FILTER(ALL('Date'),{DATES}<=MAX({DATES})))>100,1,0)", lambda c: int(zero(up_to()(c)) > 100)),
    'above a hundred': ('MAX(0,[Revenue]-100)', lambda c: max(0, zero(revenue(c)) - 100)),
    'band': ('SWITCH(TRUE(),[Revenue]>200,"High",[Revenue]>50,"Mid","Low")',
             lambda c: 'High' if zero(revenue(c)) > 200 else 'Mid' if zero(revenue(c)) > 50 else 'Low'),
    'paid share of all orders': ('DIVIDE(CALCULATE([Revenue],Orders[Status]="Paid"),CALCULATE([Revenue],ALL(Orders)))',
                                 lambda c: divide(paid(c), revenue(Context()))),
    'median': ('MEDIAN(Orders[Amount])', lambda c: percentile((order.amount for order in c.orders()), 0.5)),
    'ninetieth percentile': ('PERCENTILE.INC(Orders[Amount],0.9)', lambda c: percentile((order.amount for order in c.orders()), 0.9)),
    'for each day with orders': ('DIVIDE([Revenue],DISTINCTCOUNT(Orders[Order Date]))',
                                 lambda c: divide(revenue(c), len({order.date for order in c.orders()}))),
}
# A filter on what a tile measures keeps some of its rows, and those are then the selection: only the engine's own notes say how.
UNSURE = {(name, tile) for name in RUNNING_TOTALS for tile in TILES if 'over 50' in tile and 'ALLSELECTED' in RUNNING_TOTALS[name][0]}


class Answers:
    """Translates formulas as the tiles of a report, runs them, and compares them with the answers worked out here."""
    maxDiff = None
    kind, tiles, helpers, unsure = 'tables', TILES, FORMULAS, UNSURE   # what the model is over, and the tiles of its report

    def answers(self, formulas, shown=None):
        """For each formula and tile: the SQL's rows, or the reason that there is none."""
        import duckdb
        tiles = [(f'{name}|{tile}', name, breakdown, filters) for name in formulas for tile, (breakdown, filters) in (shown or self.tiles).items()]
        with tempfile.TemporaryDirectory() as folder, database(duckdb) as con:
            report = write_report(Path(folder) / 'report', {name: dax for name, (dax, _) in {**self.helpers, **formulas}.items()}, tiles, self.kind)
            run = Runner(Path(folder) / 'run')
            run.stage('s0_inputs.py', '--dialect', 'duckdb', '--bi', str(report), '--bi-vendor', 'powerbi')
            for step in ('a1_parse_bi', 'a2_question_units', 'a3_translate'):
                run.stage(step)
            title = {unit['unit_id']: unit['title'] for unit in run.read('question_units.json')['units']}
            found = {title[each['unit_id']]: each['reason'] for each in run.read('a3_compile_report.json')['refused']}
            for each in run.read('bi_candidates.json')['candidates']:
                name = title[each['provenance']['bi']['unit_id']]
                try:
                    found[name] = con.execute(each['sql']).fetchall() if not each['untranslatable'] else each['untranslatable'][0]['why']
                except duckdb.Error as error:
                    found[name] = f'FAILS: {error}'
            return found

    def expected(self, answer, tile):
        breakdown, filters = TILES[tile]
        tests = {'in': lambda value: value.__contains__, '>=': lambda value: lambda got: (got or DAY_ZERO) >= value}
        page = [(table, column, tests[operator](value)) for table, column, operator, value in filters if operator != '>']
        least = max((value for _, _, operator, value in filters if operator == '>'), default=None)
        if not breakdown:
            return {None: answer(Context(page))}
        table, column = breakdown
        at = {'Year Month': 4, 'Year': 1, 'Category': 2, 'Region': 2}[column]
        rows = {value: Context(page, [(table, column, lambda got, value=value: got == value)])
                for value in {None if member is None else member[at] for member in Context(page).members(table)}}
        return {value: answer(row) for value, row in rows.items() if least is None or zero(revenue(row)) > least}

    def check(self, formulas):
        answers = self.answers(formulas)
        for name, (_, answer) in formulas.items():
            for tile in self.tiles:
                if (name, tile) in self.unsure:
                    continue
                with self.subTest(name, tile=tile):
                    got = answers[f'{name}|{tile}']
                    self.assertIsInstance(got, list, got)
                    rounded = lambda value: round(value, 6) if isinstance(value, float) else value
                    self.assertEqual({row[0] if len(row) > 1 else None: rounded(row[-1]) for row in got if row[-1] is not None},
                                     {key: rounded(value) for key, value in self.expected(answer, tile).items() if value is not None})


class EverydayFormulas(Answers, unittest.TestCase):
    def test_running_totals(self):
        self.check(RUNNING_TOTALS)

    def test_periods(self):
        self.check(PERIODS)

    def test_customers_and_products(self):
        self.check(PEOPLE)

    def test_dates_and_days(self):
        self.check(DAYS)

    def test_filters_inside_a_formula(self):
        self.check(FILTERS)

    def test_blanks_shares_and_percentiles(self):
        self.check(VALUES)


class OtherRules(Answers, unittest.TestCase):
    def test_what_is_refused_has_a_reason(self):
        for name, dax, why in (('list', 'CONCATENATEX(VALUES(Customers[Region]),Customers[Region],", ")', 'CONCATENATEX'),
                               ('share of itself', 'DIVIDE([Revenue],CALCULATE([Revenue],ALL(Customers)))', '1 on every row'),
                               ('half a day', 'MAX(Orders[Order Date])+0.5', 'whole number of days')):
            with self.subTest(name):
                self.assertIn(why, self.answers({name: (dax, None)})[f'{name}|whole'])

    def test_a_picked_region_under_a_range_filter(self):
        found = self.answers({'region': ('IF(SELECTEDVALUE(Customers[Region])="North",[Revenue])', None)}, {
            'numbered': (None, [('Customers', 'Customer ID', '>=', 3)])})
        context = Context([('Customers', 'Customer ID', lambda value: (value or 0) >= 3)])
        regions = {row[2] for row in context.members('Customers')}
        self.assertEqual(found['region|numbered'], [(revenue(context) if regions == {'North'} else None,)])

    def test_a_date_minus_a_date_has_a_form_for_every_warehouse(self):
        import sqlglot
        from metrics_agent.lib import rules
        from metrics_agent.plugs.readers import bicompile
        for dialect in ('snowflake', 'databricks', 'bigquery', 'redshift', 'postgres', 'tsql', 'duckdb', 'sqlite'):
            with self.subTest(dialect):
                got = bicompile.compile_unit(
                    {'unit_id': 'u', 'warehouse_tables': ['orders'], 'group_by': [], 'filters': [], 'join_graph': [], 'measures': [
                        {'name': 'Late', 'formula': 'COUNTROWS(FILTER(Orders,Orders[shipped]-Orders[ordered]>7))', 'formula_language': 'dax'}]},
                    rules.load(bicompile.RULES), dialect, columns={'orders': {'shipped', 'ordered'}}, table_of={'orders': 'orders'},
                    types={('orders', 'shipped'): 'dateTime', ('orders', 'ordered'): 'dateTime'})
                self.assertEqual(got.coverage, 'translated', got.reason)
                self.assertIn('86400' if dialect != 'sqlite' else 'JULIANDAY', sqlglot.parse_one(got.sql, read=dialect).sql(dialect))

    def test_a_condition_has_a_form_that_sql_server_reads(self):
        """It has no TRUE and FALSE to compare or to fall back to, so a condition that may be empty is asked for as 1 or 0."""
        import duckdb
        import sqlglot
        from metrics_agent.lib import rules
        from metrics_agent.plugs.readers import bicompile
        with duckdb.connect() as con:
            con.execute("CREATE TABLE orders AS SELECT * FROM (VALUES (1, 'a', 2), (2, 'b, FALSE)', 5), (3, NULL, NULL), (4, 'c', 9)) t(id, name, amount)")
            for dax, answer in (('COUNTROWS(FILTER(Orders,Orders[amount]>3))', 2), ('COUNTROWS(FILTER(Orders,NOT(Orders[amount]>3)))', 2),
                                ('COUNTROWS(FILTER(Orders,Orders[amount]>3 && Orders[name]<>"c"))', 1),
                                ('CALCULATE(COUNTROWS(Orders),FILTER(Orders,Orders[amount]>3 || Orders[name]="a"))', 3),
                                ('CALCULATE(COUNTROWS(Orders),NOT Orders[name] IN {"a","c"})', 2)):
                with self.subTest(dax):
                    got = bicompile.compile_unit(
                        {'unit_id': 'u', 'warehouse_tables': ['orders'], 'group_by': [], 'filters': [], 'join_graph': [], 'measures': [
                            {'name': 'n', 'formula': dax, 'formula_language': 'dax'}]}, rules.load(bicompile.RULES), 'tsql',
                        columns={'orders': {'id', 'name', 'amount'}}, table_of={'orders': 'orders'}, types={('orders', 'amount'): 'int64', ('orders', 'name'): 'string'},
                        text_key=True)
                    self.assertEqual('translated', got.coverage, got.reason)
                    self.assertNotIn('FALSE', got.sql)
                    self.assertEqual([(answer,)], con.execute(sqlglot.transpile(got.sql, read='tsql', write='duckdb')[0]).fetchall())

    def test_a_percentile_names_the_warehouse_that_has_no_form_for_it(self):
        from metrics_agent.lib import rules
        from metrics_agent.plugs.readers import bicompile
        got = bicompile.compile_unit(
            {'unit_id': 'u', 'warehouse_tables': ['orders'], 'group_by': [], 'filters': [], 'join_graph': [], 'measures': [
                {'name': 'P90', 'formula': 'PERCENTILE.INC(Orders[amount],0.9)', 'formula_language': 'dax'}]},
            rules.load(bicompile.RULES), 'postgres', columns={'orders': {'amount'}}, table_of={'orders': 'orders'})
        self.assertIn('postgres', got.reason)
        self.assertNotIn('DuckDB', got.reason)

    def test_a_number_as_a_workbook_saves_it(self):
        from metrics_agent.plugs.readers.bicompile import tokenize
        self.assertEqual([tokenize(text) for text in ('100000.', '.5', '1e+06', '12')],
                         [[('num', '100000.0')], [('num', '0.5')], [('num', '1000000.0')], [('num', '12')]])


if __name__ == '__main__':
    unittest.main()
