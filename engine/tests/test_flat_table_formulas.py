"""Everyday formulas over one flat table, which has no calendar and no products or customers of its own: the table itself, and the same
rows behind a query that someone typed into Power Query. The answers are worked out here in plain Python.

A filter on a table's date leaves the filters on its other columns alone, its month too. So a running total over the date alone starts
again in each month when it is shown by a month column, in Power BI as here."""
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
import tempfile
import unittest

import plain_pytest  # noqa: F401  the engine's path, or a skip where its packages are missing
import test_everyday_formulas as everyday
from test_everyday_formulas import count, days_between, divide, highest, mean, percentile, revenue, total, zero
from engine_steps import Runner
from shop import DAY_ZERO, SALES, Flat, database, write_report

IN_2024, BIKES, SINCE = ('Orders', 'Year', 'in', [2024]), ('Orders', 'Category', 'in', ['Bikes']), ('Orders', 'Order Date', '>=', date(2024, 2, 1))
OVER_50, NOT_PAID = ('Orders', 'Revenue', '>', 50), ('Orders', 'Status', 'in', ['Open', 'Refunded', 'Cancelled'])
TILES = {'whole': (None, []), 'by day': (('Orders', 'Order Date'), []), 'by month': (('Orders', 'Year Month'), []),
         'by month name': (('Orders', 'Month Label'), []), 'by category in 2024': (('Orders', 'Category'), [IN_2024]),
         'by region, bikes': (('Orders', 'Region'), [BIKES]), 'by day since February 2024': (('Orders', 'Order Date'), [SINCE]),
         'by month since February 2024': (('Orders', 'Year Month'), [SINCE]), 'by category over 50': (('Orders', 'Category'), [OVER_50]),
         'by day over 50': (('Orders', 'Order Date'), [OVER_50]), 'by month, not paid': (('Orders', 'Year Month'), [NOT_PAID]),
         'by status since February 2024': (('Orders', 'Status'), [SINCE])}
D = 'Orders[Order Date]'
UPTO = f'{D}<=MAX({D})'
NOTHING = {'Order Date': DAY_ZERO, 'Month Label': ''}


def last(c, column='Order Date'):
    return highest(c.values(column)) or NOTHING.get(column, 0)


def up_to(column='Order Date', selected=False, whole=False, value=revenue):
    """Every value up to the row's last. With `whole`, the filters on the table's other columns are let go too."""
    def answer(c):
        end = last(c, column)
        rest = c.without(selected=selected) if whole else c.without(column, selected=selected)
        return value(rest.where(lambda got: (got or NOTHING.get(column, 0)) <= end, column))
    return answer


def rank(column, selected=False):
    """1 and the number of values that sold more. Which values without sales are ranked too makes no difference."""
    def answer(c):
        rest = c.without(column, selected=selected)
        return 1 + sum(zero(revenue(rest.where(lambda got, one=one: got == one, column))) > zero(revenue(c)) for one in Flat().values(column))
    return answer


def each(column, value=revenue):
    return lambda c: [value(c.where(lambda got, one=one: got == one, column)) for one in c.values(column)]


def of_year(back, to_the_day=False):
    def answer(c):
        year, end = last(c, 'Year') - back, last(c)
        return revenue(c.without().where(lambda sale: zero(sale.year) == year and (not to_the_day or (sale.date or DAY_ZERO) <= end)))
    return answer


def first_orders(c, everything):
    """Customers whose first order is in the row: the first of all orders, or of those that the row's other filters leave."""
    start = min((sale.date for sale in c.orders() if sale.date), default=DAY_ZERO)
    rest, found = c.without() if everything else c.without('Order Date'), 0
    for customer in c.values('Customer ID'):
        found += (min((sale.date for sale in rest.orders() if sale.date and sale.customer == customer), default=DAY_ZERO)) >= start
    return found or None


def top_three(c):
    sold = {name: revenue(c.without('Product Name').where(lambda got, name=name: got == name, 'Product Name')) for name in {sale.name for sale in SALES}}
    edge = sorted(map(zero, sold.values()), reverse=True)[:3][-1]
    return revenue(c.without('Product Name').where(lambda name: zero(sold[name]) >= edge, 'Product Name'))


def orders_where(test, value=count):
    return lambda c: value(sale for sale in c.orders() if test(sale))


def before(c, rest, value=revenue):
    """The rows of another context that are not after the last date of this one."""
    end = last(c)
    return value(rest.where(lambda day: (day or DAY_ZERO) <= end, 'Order Date'))


def with_status(*statuses, beside=False):
    """CALCULATE with a filter on the status: it replaces the one there is, or holds beside it."""
    return lambda c: revenue((c if beside else c.without('Status')).where(statuses.__contains__, 'Status'))


paid = with_status('Paid')


def north(c):
    return revenue(c.without('Region').where(lambda region: region == 'North', 'Region'))


HELPERS = {'Revenue': ('SUM(Orders[Amount])', revenue), 'Order Count': ('COUNTROWS(Orders)', lambda c: count(c.orders())),
           'Paid': ('CALCULATE([Revenue],Orders[Status]="Paid")', paid),
           'Running': (f'CALCULATE([Revenue],FILTER(ALLSELECTED({D}),{UPTO}))', up_to(selected=True))}
RUNNING_TOTALS = {
    'over the date': (f'CALCULATE([Revenue],FILTER(ALL({D}),{UPTO}))', up_to()),
    'over the selected dates': (f'CALCULATE([Revenue],FILTER(ALLSELECTED({D}),{UPTO}))', up_to(selected=True)),
    'as Power BI writes it': (f'CALCULATE([Revenue],FILTER(ALLSELECTED({D}),ISONORAFTER({D},MAX({D}),DESC)))', up_to(selected=True)),
    'of the amounts': (f'CALCULATE(SUM(Orders[Amount]),FILTER(ALLSELECTED({D}),{UPTO}))', up_to(selected=True)),
    'of the amounts, as Power BI writes it': (f'CALCULATE(SUM(Orders[Amount]),FILTER(ALLSELECTED({D}),ISONORAFTER({D},MAX({D}),DESC)))',
                                              up_to(selected=True)),
    'the other way round': (f'CALCULATE([Revenue],FILTER(ALL({D}),MAX({D})>={D}))', up_to()),
    'in short': (f'CALCULATE([Revenue],{UPTO})', up_to()),
    'with a variable': (f'VAR d=MAX({D}) RETURN CALCULATE([Revenue],FILTER(ALLSELECTED({D}),{D}<=d))', up_to(selected=True)),
    'over the table': (f'CALCULATE([Revenue],FILTER(ALL(Orders),{UPTO}))', up_to(whole=True)),
    'over the selected table': (f'CALCULATE([Revenue],FILTER(ALLSELECTED(Orders),{UPTO}))', up_to(selected=True, whole=True)),
    'with a variable, over the table': (f'VAR d=MAX({D}) RETURN CALCULATE([Revenue],FILTER(ALLSELECTED(Orders),{D}<=d))', up_to(selected=True, whole=True)),
    'of orders': (f'CALCULATE(COUNTROWS(Orders),FILTER(ALL({D}),{UPTO}))', up_to(value=lambda c: count(c.orders()))),
    'of customers': (f'CALCULATE(DISTINCTCOUNT(Orders[Customer ID]),FILTER(ALLSELECTED({D}),{UPTO}))',
                     up_to(selected=True, value=lambda c: len(c.values('Customer ID')) or None)),
    'for each region': (f'CALCULATE([Revenue],FILTER(ALLEXCEPT(Orders,Orders[Region]),{UPTO}))', lambda c: before(c, c.only('Region'))),
    'for each region, beside': (f'CALCULATE([Revenue],ALLEXCEPT(Orders,Orders[Region]),{UPTO})', lambda c: before(c, c.only('Region'))),
    'of what is paid': (f'CALCULATE([Revenue],FILTER(ALL({D}),{UPTO}),Orders[Status]="Paid")', up_to(value=paid)),
    'of what is paid, over the table': (f'CALCULATE([Revenue],FILTER(ALLSELECTED(Orders),{UPTO}),Orders[Status]="Paid")', up_to(
        selected=True, whole=True, value=with_status('Paid', beside=True))),
    'of a measure with a filter': (f'CALCULATE([Paid],FILTER(ALLSELECTED(Orders),{UPTO}))', up_to(selected=True, whole=True, value=paid)),
    'of the north': (f'CALCULATE(CALCULATE([Revenue],Orders[Region]="North"),FILTER(ALL({D}),{UPTO}))', up_to(value=north)),
    'an average customer so far': (f'CALCULATE(AVERAGEX(VALUES(Orders[Customer ID]),[Revenue]),FILTER(ALL(Orders),{UPTO}))', up_to(
        whole=True, value=lambda c: mean(each('Customer ID')(c)))),
    'never blank': (f'CALCULATE([Revenue]+0,FILTER(ALL(Orders),{UPTO}))', up_to(whole=True, value=lambda c: zero(revenue(c)))),
    'average so far': (f'CALCULATE(AVERAGE(Orders[Amount]),FILTER(ALLSELECTED({D}),{UPTO}))', up_to(
        selected=True, value=lambda c: mean(sale.amount for sale in c.orders()))),
    'of the margin': (f'CALCULATE(SUMX(Orders,Orders[Quantity]*(Orders[Unit Price]-Orders[Unit Cost])),FILTER(ALL(Orders),{UPTO}))', up_to(
        whole=True, value=lambda c: total(c.orders(), lambda sale: sale.quantity * (sale.price - sale.cost)))),
    'as a sum of rows': (f'SUMX(FILTER(ALLSELECTED(Orders),{UPTO}),Orders[Amount])', up_to(selected=True, whole=True)),
    'as a sum of days': (f'SUMX(FILTER(ALLSELECTED({D}),{UPTO}),[Revenue])', up_to(selected=True)),
    'as a count of rows': (f'COUNTROWS(FILTER(ALL(Orders),{UPTO}))', up_to(whole=True, value=lambda c: count(c.orders()))),
    'with a table in a variable': (f'VAR d=MAX({D}) VAR before=FILTER(ALL(Orders),{D}<=d) RETURN CALCULATE([Revenue],before)', up_to(whole=True)),
    'as a sum of rows, with a variable': (f'VAR d=MAX({D}) RETURN SUMX(FILTER(ALL(Orders),{D}<=d),Orders[Quantity]*Orders[Unit Price])', up_to(
        whole=True, value=lambda c: total(c.orders(), lambda sale: sale.quantity * sale.price))),
    'whether it passed a hundred': (f'IF(CALCULATE([Revenue],FILTER(ALL({D}),{UPTO}))>100,1,0)', lambda c: int(zero(up_to()(c)) > 100)),
    'what the row adds': ('DIVIDE([Revenue],[Running])', lambda c: divide(revenue(c), up_to(selected=True)(c))),
    'before the row': (f'CALCULATE([Revenue],FILTER(ALL(Orders),{D}<MIN({D})))', lambda c: (lambda start: revenue(
        c.without().where(lambda day: (day or DAY_ZERO) < start, 'Order Date')))(min((day for day in c.values('Order Date') if day), default=DAY_ZERO))),
    'as a share': (f'DIVIDE(CALCULATE([Revenue],FILTER(ALLSELECTED(Orders),{UPTO})),CALCULATE([Revenue],ALLSELECTED(Orders)))',
                   lambda c: divide(up_to(selected=True, whole=True)(c), revenue(c.without(selected=True)))),
    'over the month': ('CALCULATE([Revenue],FILTER(ALLSELECTED(Orders[Year Month]),Orders[Year Month]<=MAX(Orders[Year Month])))', up_to('Year Month', True)),
    'over the month name': ('CALCULATE([Revenue],FILTER(ALLSELECTED(Orders[Month Label]),Orders[Month Label]<=MAX(Orders[Month Label])))',
                            up_to('Month Label', True)),
    'over the month name, as Power BI writes it': (
        'CALCULATE([Revenue],FILTER(ALLSELECTED(Orders[Month Label]),ISONORAFTER(Orders[Month Label],MAX(Orders[Month Label]),DESC)))',
        up_to('Month Label', True)),
}
RANKS_AND_SHARES = {
    'rank of all categories': ('RANKX(ALL(Orders[Category]),[Revenue])', rank('Category')),
    'rank of the selected categories': ('RANKX(ALLSELECTED(Orders[Category]),[Revenue])', rank('Category', True)),
    'rank of all regions': ('RANKX(ALL(Orders[Region]),[Revenue],,DESC)', rank('Region')),
    'share of all categories': ('DIVIDE([Revenue],CALCULATE([Revenue],ALL(Orders[Category])))', lambda c: divide(revenue(c), revenue(c.without('Category')))),
    'share of all': ('DIVIDE([Revenue],CALCULATE([Revenue],ALL(Orders)))', lambda c: divide(revenue(c), revenue(Flat()))),
    'share of the selection': ('DIVIDE([Revenue],CALCULATE([Revenue],ALLSELECTED(Orders)))', lambda c: divide(revenue(c), revenue(c.without(selected=True)))),
    'paid share of all orders': ('DIVIDE(CALCULATE([Revenue],Orders[Status]="Paid"),CALCULATE([Revenue],ALL(Orders)))', lambda c: divide(paid(c), revenue(Flat()))),
}
PERIODS = {
    'year to date by hand': (f'CALCULATE([Revenue],FILTER(ALL(Orders),Orders[Year]=MAX(Orders[Year]) && {UPTO}))', of_year(0, True)),
    'year before by hand': ('CALCULATE([Revenue],FILTER(ALL(Orders),Orders[Year]=MAX(Orders[Year])-1))', of_year(1)),
    'last days of all orders': (f'VAR d=CALCULATE(MAX({D}),ALL(Orders)) RETURN CALCULATE([Revenue],FILTER(ALL(Orders),{D}>d-500))', lambda c: revenue(
        Flat().where(lambda day: (day or DAY_ZERO) > max(sale.date for sale in SALES if sale.date) - timedelta(500), 'Order Date'))),
    'year before the one picked': ('CALCULATE([Revenue],FILTER(ALL(Orders),Orders[Year]=SELECTEDVALUE(Orders[Year])-1))', lambda c: revenue(
        Flat().where(lambda year: zero(year) == (zero(c.values('Year').copy().pop()) if len(c.values('Year')) == 1 else 0) - 1, 'Year'))),
    'growth by hand': ('VAR p=CALCULATE([Revenue],FILTER(ALL(Orders),Orders[Year]=MAX(Orders[Year])-1)) RETURN DIVIDE([Revenue]-p,p)',
                       lambda c: divide(zero(revenue(c)) - zero(of_year(1)(c)), of_year(1)(c))),
    'only 2024': ('CALCULATE([Revenue],FILTER(ALL(Orders),Orders[Year]=2024))', lambda c: revenue(Flat().where(lambda year: year == 2024, 'Year'))),
    'last thirty days': (f'CALCULATE([Revenue],FILTER(ALL(Orders),{D}>MAX({D})-30 && {UPTO}))', lambda c: revenue(
        Flat().where(lambda day: last(c) - timedelta(30) < (day or DAY_ZERO) <= last(c), 'Order Date'))),
}
PEOPLE = {
    'average for a customer': ('AVERAGEX(VALUES(Orders[Customer ID]),[Revenue])', lambda c: mean(each('Customer ID')(c))),
    'average by SUMMARIZE': ('AVERAGEX(SUMMARIZE(Orders,Orders[Customer ID]),[Revenue])', lambda c: mean(each('Customer ID')(c))),
    'large customers': ('COUNTROWS(FILTER(VALUES(Orders[Customer ID]),[Revenue]>70))', lambda c: count(one for one in each('Customer ID')(c) if zero(one) > 70)),
    'repeat customers': ('COUNTROWS(FILTER(VALUES(Orders[Customer ID]),CALCULATE(COUNTROWS(Orders))>1))',
                         lambda c: count(times for times in Counter(sale.customer for sale in c.orders()).values() if times > 1)),
    'customers and products': ('COUNTROWS(SUMMARIZE(Orders,Orders[Customer ID],Orders[Product ID]))',
                               lambda c: count({(sale.customer, sale.product) for sale in c.orders()})),
    'new customers': (f'COUNTROWS(FILTER(VALUES(Orders[Customer ID]),CALCULATE(MIN({D}),ALLEXCEPT(Orders,Orders[Customer ID]))>=MIN({D})))',
                      lambda c: first_orders(c, True)),
    'new customers of the row': (f'COUNTROWS(FILTER(VALUES(Orders[Customer ID]),CALCULATE(MIN({D}),ALL({D}))>=MIN({D})))', lambda c: first_orders(c, False)),
    'best month': ('MAXX(ADDCOLUMNS(VALUES(Orders[Year Month]),"r",[Revenue]),[r])', lambda c: highest(each('Year Month')(c))),
    'average month': ('AVERAGEX(VALUES(Orders[Month Label]),[Revenue])', lambda c: mean(each('Month Label')(c))),
    'top three products': ('CALCULATE([Revenue],TOPN(3,ALL(Orders[Product Name]),[Revenue]))', top_three),
}
DAYS = {
    'late': (f'COUNTROWS(FILTER(Orders,Orders[Ship Date]-{D}>7))', orders_where(lambda sale: zero(days_between(sale.ship, sale.date)) > 7)),
    'late inside CALCULATE': (f'CALCULATE(COUNTROWS(Orders),FILTER(Orders,Orders[Ship Date]-{D}>7))',
                              orders_where(lambda sale: zero(days_between(sale.ship, sale.date)) > 7)),
    'late with DATEDIFF': (f'COUNTROWS(FILTER(Orders,DATEDIFF({D},Orders[Ship Date],DAY)>7))',
                           orders_where(lambda sale: sale.ship and sale.date and (sale.ship - sale.date).days > 7)),
    'days to ship': (f'AVERAGEX(Orders,INT(Orders[Ship Date]-{D}))', lambda c: mean(days_between(sale.ship, sale.date) for sale in c.orders())),
    'days covered': (f'MAX({D})-MIN({D})', lambda c: (lambda days: (max(days) - min(days)).days if days else None)([sale.date for sale in c.orders() if sale.date])),
    'not shipped': ('CALCULATE([Order Count],Orders[Ship Date]=BLANK())', orders_where(lambda sale: not sale.ship)),
}
FILTERS = {
    'large orders': ('CALCULATE([Order Count],FILTER(Orders,Orders[Quantity]>1))', orders_where(lambda sale: sale.quantity > 1)),
    'dear products': ('CALCULATE([Revenue],FILTER(Orders,Orders[Unit Cost]>4))', orders_where(lambda sale: sale.cost > 4, total)),
    'outside the north': ('CALCULATE([Revenue],Orders[Region]<>"North")', lambda c: revenue(c.without('Region').where(lambda region: region != 'North', 'Region'))),
    'the north': ('CALCULATE([Revenue],Orders[Region]="North")', lambda c: revenue(c.without('Region').where(lambda region: region == 'North', 'Region'))),
    'paid or open': ('CALCULATE([Revenue],Orders[Status]="Paid" || Orders[Status]="Open")', with_status('Paid', 'Open')),
    'neither cancelled nor refunded': ('CALCULATE([Revenue],NOT Orders[Status] IN {"Cancelled","Refunded"})',
                                       lambda c: revenue(c.without('Status').where(lambda status: status not in ('Cancelled', 'Refunded'), 'Status'))),
    'above the average': ('VAR a=AVERAGE(Orders[Amount]) RETURN COUNTROWS(FILTER(Orders,Orders[Amount]>a))', lambda c: count(
        sale for sale in c.orders() if zero(sale.amount) > zero(mean(sale.amount for sale in c.orders())))),
}
VALUES = {
    'revenue': HELPERS['Revenue'], 'orders': HELPERS['Order Count'],
    'customers': ('DISTINCTCOUNT(Orders[Customer ID])', lambda c: len(c.values('Customer ID')) or None),
    'margin': ('SUMX(Orders,Orders[Quantity]*(Orders[Unit Price]-Orders[Unit Cost]))', lambda c: total(c.orders(), lambda sale: sale.quantity * (sale.price - sale.cost))),
    'paid share, or none': ('DIVIDE(CALCULATE([Revenue],Orders[Status]="Paid"),[Revenue],0)', lambda c: divide(paid(c), revenue(c)) if revenue(c) else 0),
    'blank is zero': ('IF(ISBLANK([Revenue]),0,[Revenue])', lambda c: zero(revenue(c))),
    'band': ('SWITCH(TRUE(),[Revenue]>200,"High",[Revenue]>50,"Mid","Low")',
             lambda c: 'High' if zero(revenue(c)) > 200 else 'Mid' if zero(revenue(c)) > 50 else 'Low'),
    'median': ('MEDIAN(Orders[Amount])', lambda c: percentile((sale.amount for sale in c.orders()), 0.5)),
    'ninetieth percentile': ('PERCENTILE.INC(Orders[Amount],0.9)', lambda c: percentile((sale.amount for sale in c.orders()), 0.9)),
    'for each day with orders': (f'DIVIDE([Revenue],DISTINCTCOUNT({D}))', lambda c: divide(revenue(c), len(c.values('Order Date')))),
}
ALL = {**RUNNING_TOTALS, **RANKS_AND_SHARES, **PERIODS, **PEOPLE, **DAYS, **FILTERS, **VALUES}


# A share of itself, 1 on every row: refused with that reason (`test_a_share_of_itself`).
OF_ITSELF = {('share of all categories', tile) for tile in ('whole', 'by day', 'by month', 'by month name', 'by day since February 2024',
                                                            'by month since February 2024', 'by day over 50', 'by month, not paid',
                                                            'by status since February 2024')} | {
    (name, 'whole') for name in ('share of all', 'share of the selection')}


# Rows of the selection, which a filter on the page took by their status, and a measure that asks for another one.
OTHER_ROWS = {('of a measure with a filter', 'by month, not paid')}


class FlatTable(everyday.Answers, unittest.TestCase):
    kind, tiles, helpers = 'flat table', TILES, HELPERS
    unsure = OF_ITSELF | OTHER_ROWS | {(name, tile) for name in ALL for tile in TILES if 'over 50' in tile and ('ALLSELECTED' in ALL[name][0] or '[Running]' in ALL[name][0])}

    def expected(self, answer, tile):
        breakdown, filters = TILES[tile]
        tests = {'in': lambda value: value.__contains__, '>=': lambda value: lambda got: (got or DAY_ZERO) >= value}
        page = [(column, tests[operator](value)) for _, column, operator, value in filters if operator != '>']
        least = max((value for _, _, operator, value in filters if operator == '>'), default=None)
        if not breakdown:
            return {None: answer(Flat(page))}
        rows = {value: Flat(page, [(breakdown[1], lambda got, value=value: got == value)]) for value in Flat(page).values(breakdown[1])}
        return {value: answer(row) for value, row in rows.items() if least is None or zero(revenue(row)) > least}

    def test_running_totals(self):
        self.check(RUNNING_TOTALS)

    def test_ranks_and_shares(self):
        self.check(RANKS_AND_SHARES)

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

    def test_several_numbers_by_two_columns(self):
        """As most charts and tables show them: the formulas share one query, and each row is a region on a day."""
        import duckdb
        shown = {name: (RUNNING_TOTALS | RANKS_AND_SHARES | PEOPLE | VALUES)[name] for name in (
            'revenue', 'as Power BI writes it', 'over the selected table', 'with a variable, over the table', 'whether it passed a hundred', 'rank of all categories',
            'share of the selection', 'average for a customer', 'customers')}
        with tempfile.TemporaryDirectory() as folder, database(duckdb) as con:
            report = write_report(Path(folder) / 'report', {name: dax for name, (dax, _) in {**HELPERS, **shown}.items()}, [
                ('table', list(shown), [('Orders', 'Region'), ('Orders', 'Order Date')], [IN_2024])], self.kind)
            run = Runner(Path(folder) / 'run')
            run.stage('s0_inputs.py', '--dialect', 'duckdb', '--bi', str(report), '--bi-vendor', 'powerbi')
            for step in ('a1_parse_bi', 'a2_question_units', 'a3_translate'):
                run.stage(step)
            found, = run.read('bi_candidates.json')['candidates']
            self.assertEqual([], found['untranslatable'])
            cursor = con.execute(found['sql'])
            day_first = 'date' in str(cursor.description[0][1]).lower()
            called = [each[0] for each in cursor.description[2:]]
            rows = {row[:2][::-1 if day_first else 1]: dict(zip(called, row[2:])) for row in cursor.fetchall()}
        page = [('Year', [2024].__contains__)]
        places = {(sale.region, sale.date) for sale in Flat(page).orders()}
        self.assertEqual(places, set(rows))
        for (region, day), row in rows.items():
            here = Flat(page, [('Region', lambda got: got == region), ('Order Date', lambda got: got == day)])
            for name, (_dax, answer) in shown.items():
                with self.subTest(name, region=region, day=day):
                    self.assertAlmostEqual(answer(here), row[name.replace(',', '').replace(' ', '_').lower()])

    def test_the_last_twelve_months_by_hand(self):
        def a_year_before(day):
            return day.replace(year=day.year - 1)
        dax = f'CALCULATE([Revenue],FILTER(ALL(Orders),{D}>EDATE(MAX({D}),-12) && {UPTO}))'
        answer = lambda c: revenue(Flat().where(lambda day: a_year_before(last(c)) < (day or DAY_ZERO) <= last(c), 'Order Date'))
        tile = 'by month since February 2024'
        found = self.answers({'twelve months': (dax, answer)}, {tile: TILES[tile]})[f'twelve months|{tile}']
        self.assertIsInstance(found, list, found)
        self.assertEqual({key: value for key, value in self.expected(answer, tile).items() if value}, dict(found))

    def test_the_rows_own_region_again(self):
        """VALUES gives a column back that ALL took off, when the visual shows it."""
        dax, tile = f'CALCULATE([Revenue],FILTER(ALL(Orders),{UPTO}),VALUES(Orders[Region]))', 'by region, bikes'
        found = self.answers({'region': (dax, None)}, {tile: TILES[tile], 'whole': TILES['whole']})
        self.assertEqual({key: value for key, value in self.expected(lambda c: before(c, c.only('Region')), tile).items() if value}, dict(found[f'region|{tile}']))
        self.assertIn('VALUES of a column that the visual does not show', found['region|whole'])

    def test_what_a_running_total_cannot_know_is_refused(self):
        found = self.answers({'selected': (RUNNING_TOTALS['over the selected dates'][0], None), 'two columns': (
            f'CALCULATE([Revenue],FILTER(ALLSELECTED(Orders[Year],{D}),ISONORAFTER(Orders[Year],MAX(Orders[Year]),DESC,{D},MAX({D}),DESC)))', None)},
            {'by day over 50': TILES['by day over 50'], 'by day': TILES['by day']})
        self.assertIn('filter on a measure', found['selected|by day over 50'])
        (name, tile), = OTHER_ROWS
        self.assertIn('already taken by', self.answers({name: RUNNING_TOTALS[name]}, {tile: TILES[tile]})[f'{name}|{tile}'])
        self.assertIsInstance(found['two columns|by day'], str)

    def test_a_share_of_itself(self):
        found = self.answers({name: RANKS_AND_SHARES[name] for name, _tile in OF_ITSELF})
        for name, tile in OF_ITSELF:
            with self.subTest(name, tile=tile):
                self.assertIn('1 on every row', found[f'{name}|{tile}'])


class FlatQuery(FlatTable):
    kind = 'flat queries'


class FlatQueryWithOtherNames(FlatTable):
    kind = 'labelled flat queries'


if __name__ == '__main__':
    unittest.main()
