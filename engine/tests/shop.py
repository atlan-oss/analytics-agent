"""A small shop for the formula tests: its rows, a Power BI report written over them, and DAX's filter context in plain Python, so
that every answer is worked out without SQL.

The rows are untidy on purpose: an order without a date and one dated outside the calendar, an order without a customer and one
whose customer is not listed, an order without an amount, and a customer and a product that never sold. The model's names have
spaces where the warehouse has underscores, as most reports do.

The same report comes in four kinds: over plain tables, with every table behind a query that someone typed into Power Query, and over
one flat table, plain or behind such a query. Each can be `labelled`: then only the model gives the columns their names, every query
calls them something else, and one more table, which nothing links to the orders, uses the same labels for columns of its own."""
from collections import namedtuple
from datetime import date, timedelta
import json
from pathlib import Path

DAY_ZERO = date(1899, 12, 30)       # what a blank date is compared as
PRODUCTS = [(1, 'Road Bike', 'Bikes', 40.0), (2, 'City Bike', 'Bikes', 25.0), (3, 'Helmet', 'Gear', 5.0), (4, 'Lock', 'Gear', 3.0),
            (5, 'Pump', 'Tools', 2.0), (6, 'Trailer', 'Tools', 60.0)]
CUSTOMERS = [(1, 'Ann', 'North'), (2, 'Bo', 'North'), (3, 'Cy', 'South'), (4, 'Di', 'South'), (5, 'Ed', None), (6, 'Flo', 'West')]
Order = namedtuple('Order', 'id date ship customer product quantity price amount status')
ORDERS = [Order(*row) for row in (
    (1, date(2023, 11, 5), date(2023, 11, 20), 1, 1, 1, 70.0, 70.0, 'Paid'),
    (2, date(2024, 1, 3), date(2024, 1, 5), 1, 1, 2, 70.0, 140.0, 'Paid'),
    (3, date(2024, 1, 20), date(2024, 2, 2), 2, 3, 1, 9.0, 9.0, 'Open'),
    (4, date(2024, 2, 1), date(2024, 2, 8), 3, 2, 1, 45.0, 45.0, 'Paid'),
    (5, date(2024, 2, 1), date(2024, 2, 9), 3, 4, 3, 5.0, 15.0, 'Paid'),
    (6, date(2024, 3, 31), None, 1, 5, 2, 4.0, 8.0, 'Cancelled'),
    (7, date(2024, 5, 9), date(2024, 5, 10), 4, 3, 2, 9.0, 18.0, None),
    (8, date(2024, 5, 30), date(2024, 6, 30), None, 1, 1, 80.0, 80.0, 'Paid'),
    (9, date(2024, 12, 31), date(2025, 1, 4), 5, 2, 2, 45.0, 90.0, 'Paid'),
    (10, date(2025, 1, 1), date(2025, 1, 9), 5, 4, 1, 5.0, None, 'Open'),
    (11, date(2025, 2, 14), date(2025, 2, 14), 2, 1, 1, 75.0, 75.0, 'Paid'),
    (12, date(2025, 2, 28), date(2025, 3, 20), 99, 5, 5, 4.0, 20.0, 'Paid'),
    (13, date(2025, 3, 3), date(2025, 3, 4), 3, 1, 1, 70.0, 70.0, 'Refunded'),
    (14, None, date(2025, 3, 9), 4, 3, 1, 9.0, 9.0, 'Paid'),
    (15, date(2025, 3, 15), date(2025, 3, 30), 1, 4, 2, 5.0, 10.0, 'Paid'),
    (16, date(2026, 6, 1), date(2026, 6, 2), 2, 2, 1, 50.0, 50.0, 'Paid'))]
CALENDAR = [(day, day.year, day.month, day.strftime('%b'), day.year * 100 + day.month)
            for day in (date(2023, 1, 1) + timedelta(n) for n in range(1096))]
MEMBERS = {'Date': CALENDAR, 'Products': PRODUCTS, 'Customers': CUSTOMERS}
LISTED = {table: {row[0]: row for row in rows} for table, rows in MEMBERS.items()}
KEY = {'Date': 'date', 'Products': 'product', 'Customers': 'customer'}
COLUMN = {('Date', 'Date'): 0, ('Date', 'Year'): 1, ('Date', 'Month No'): 2, ('Date', 'Year Month'): 4, ('Products', 'Product Name'): 1,
          ('Products', 'Category'): 2, ('Customers', 'Customer ID'): 0, ('Customers', 'Region'): 2}


class Context:
    """The filters on a number: those of the page (`filters`), and the row of the visual it is in (`row`). Each is a table, a
    column of it or None for the whole member, and a test. A member that no order has a match for is None: DAX's blank member."""

    def __init__(self, filters=(), row=()):
        self.filters, self.row = tuple(filters), tuple(row)

    def without(self, *gone, selected=False):
        """ALL of these tables, or (table, column) pairs. With `selected`, ALLSELECTED: only the visual's own row is let go."""
        kept = [each for each in self.filters if each[0] not in gone and each[:2] not in gone]
        return Context(self.filters if selected else kept, [each for each in self.row if each[0] not in gone and each[:2] not in gone])

    def where(self, table, test, column=None):
        return Context([*self.filters, (table, column, test)], self.row)

    def _holds(self, table, member):
        return all(test(member if column is None or member is None else member[COLUMN[table, column]])
                   for name, column, test in self.filters + self.row if name == table)

    def members(self, table):
        unlisted = any(getattr(order, KEY[table]) not in LISTED[table] for order in ORDERS)
        return [member for member in [*MEMBERS[table], *([None] if unlisted else [])] if self._holds(table, member)]

    def orders(self, by='date'):
        """The orders that the filters leave, their date read off the order date or, by='ship', the ship date."""
        return [order for order in ORDERS if all(
            self._holds(table, LISTED[table].get(getattr(order, by if table == 'Date' else key))) for table, key in KEY.items())]

    def days(self):
        return sorted(member[0] for member in self.members('Date') if member)


# ── the same orders as one flat table
Sale = namedtuple('Sale', (*Order._fields, 'name', 'category', 'cost', 'region', 'year', 'month', 'label'))
SALES = [Sale(*order, *LISTED['Products'][order.product][1:], LISTED['Customers'].get(order.customer, (None,) * 3)[2],
              *((order.date.year, order.date.year * 100 + order.date.month, order.date.strftime('%Y-%m')) if order.date else (None,) * 3))
         for order in ORDERS]


class Flat:
    """The filters on a number over the flat table: each is a column, or None for the whole row, and a test. A column's blank is
    one of its values like any other: a table on its own has no blank member."""

    def __init__(self, filters=(), row=()):
        self.filters, self.row = tuple(filters), tuple(row)

    def without(self, *columns, selected=False):
        """ALL of these columns, or of the whole table. With `selected`, ALLSELECTED: only the visual's own row is let go."""
        kept = [each for each in self.filters if columns and each[0] not in columns]
        return Flat(self.filters if selected else kept, [each for each in self.row if columns and each[0] not in columns])

    def only(self, *columns):
        """ALLEXCEPT: the filters on every other column are let go."""
        return Flat([each for each in self.filters if each[0] in columns], [each for each in self.row if each[0] in columns])

    def where(self, test, column=None):
        return Flat([*self.filters, (column, test)], self.row)

    def orders(self):
        return [sale for sale in SALES if all(test(sale if column is None else getattr(sale, FLAT[column])) for column, test in self.filters + self.row)]

    def values(self, column):
        return {getattr(sale, FLAT[column]) for sale in self.orders()}


# ── the report
# What the warehouse calls the columns that it does not call by the model's own name in capitals.
SOURCE = {'Month': 'MONTH_NAME', 'Amount': 'NET_AMT', 'Order Date': 'ORDERED_ON', 'Region': 'SALES_AREA', 'Category': 'PROD_GROUP',
          'Year Month': 'YM', 'Customer ID': 'CUST_NO'}
TABLES = {'Orders': (('Order ID', 'int64'), ('Order Date', 'dateTime'), ('Ship Date', 'dateTime'), ('Customer ID', 'int64'),
                     ('Product ID', 'int64'), ('Quantity', 'int64'), ('Unit Price', 'double'), ('Amount', 'double'), ('Status', 'string')),
          'Products': (('Product ID', 'int64'), ('Product Name', 'string'), ('Category', 'string'), ('Unit Cost', 'double')),
          'Customers': (('Customer ID', 'int64'), ('Customer Name', 'string'), ('Region', 'string')),
          'Date': (('Date', 'dateTime'), ('Year', 'int64'), ('Month No', 'int64'), ('Month', 'string'), ('Year Month', 'int64'))}
FLAT = {'Order ID': 'id', 'Order Date': 'date', 'Ship Date': 'ship', 'Customer ID': 'customer', 'Product ID': 'product', 'Quantity': 'quantity',
        'Unit Price': 'price', 'Amount': 'amount', 'Status': 'status', 'Product Name': 'name', 'Category': 'category', 'Unit Cost': 'cost',
        'Region': 'region', 'Year': 'year', 'Year Month': 'month', 'Month Label': 'label'}
FLAT_TABLE = {'Orders': (*TABLES['Orders'], ('Product Name', 'string'), ('Category', 'string'), ('Unit Cost', 'double'), ('Region', 'string'),
                         ('Year', 'int64'), ('Year Month', 'int64'), ('Month Label', 'string'))}
WAREHOUSE = {'Orders': 'orders', 'Products': 'products', 'Customers': 'customers', 'Date': 'dates'}
RELATIONSHIPS = (('Product ID', 'Products', 'Product ID', True), ('Customer ID', 'Customers', 'Customer ID', True),
                 ('Order Date', 'Date', 'Date', True), ('Ship Date', 'Date', 'Date', False))


def physical(column):
    return SOURCE.get(column, column.upper().replace(' ', '_'))


def database(duckdb):
    con = duckdb.connect()
    con.execute("ATTACH ':memory:' AS shop")
    con.execute('CREATE SCHEMA shop.sales')
    kinds = {'int64': 'INT', 'dateTime': 'DATE', 'double': 'DOUBLE', 'string': 'VARCHAR'}
    for name, columns, rows in [*((WAREHOUSE[table], TABLES[table], rows) for table, rows in {**MEMBERS, 'Orders': ORDERS}.items()),
                                ('flat', FLAT_TABLE['Orders'], SALES)]:
        con.execute(f'CREATE TABLE shop.sales.{name} (' + ', '.join(f'"{physical(column)}" {kinds[kind]}' for column, kind in columns) + ')')
        con.executemany(f'INSERT INTO shop.sales.{name} VALUES ({", ".join("?" * len(columns))})', [tuple(row) for row in rows])
    return con


def sqlite_file(sqlite3):
    """The same rows in SQLite, where a day is a text. Its tables have no schema: `.replace("shop.sales.", "")` in a statement."""
    con = sqlite3.connect(':memory:')
    kinds = {'int64': 'INTEGER', 'dateTime': 'DATE', 'double': 'REAL', 'string': 'TEXT'}
    for table, rows in {**MEMBERS, 'Orders': ORDERS}.items():
        con.execute(f'CREATE TABLE {WAREHOUSE[table]} (' + ', '.join(f'"{physical(column)}" {kinds[kind]}' for column, kind in TABLES[table]) + ')')
        con.executemany(f'INSERT INTO {WAREHOUSE[table]} VALUES ({", ".join("?" * len(TABLES[table]))})',
                        [[str(value) if isinstance(value, date) else value for value in row] for row in rows])
    return con


def _query(name, columns):
    """The SQL that someone typed for a table, each written another way, and whether its columns are still to be renamed."""
    plain, source = ', '.join(f'"{physical(column)}"' for column in columns), f'SHOP.SALES.{name.upper()}'
    if name == 'products':
        return f'SELECT * FROM {source}', True
    if name == 'customers':
        return f'WITH listed AS (SELECT {plain} FROM {source}) SELECT * FROM listed', True
    if name == 'dates':
        return f'SELECT {plain} FROM {source} WHERE "YEAR" < 2025 UNION ALL SELECT {plain} FROM {source} WHERE "YEAR" >= 2025', True
    return 'SELECT ' + ', '.join(f'"{physical(column)}" AS "{column}"' for column in columns) + f' FROM {source} WHERE 1 = 1', False


def _model(formulas, kind):
    tables, labelled = FLAT_TABLE if 'flat' in kind else TABLES, 'labelled' in kind
    if labelled:
        tables = {**tables, 'Last Plan': FLAT_TABLE['Orders']}

    def table(name):
        columns, warehouse = [column for column, _ in tables[name]], 'flat' if 'flat' in kind or name == 'Last Plan' else WAREHOUSE[name]
        sql, raw = _query(warehouse, columns) if 'queries' in kind or name in kind.split() else (None, True)
        source = {column: column for column in columns}
        if labelled:
            source = {column: f'{name} {physical(column)}' if sql else physical(column) for column in columns}
            sql, raw = sql and 'SELECT ' + ', '.join(f'"{physical(column)}" AS "{source[column]}"' for column in columns) + f' FROM SHOP.SALES.{warehouse.upper()}', False
        renamed = ', '.join(f'{{"{physical(column)}", "{column}"}}' for column in columns if raw and physical(column) != column)
        quoted = (sql or '').replace('"', '""')
        steps = ['let', '    Source = Snowflake.Databases("example.snowflakecomputing.com", "WH"),',
                 '    Db = Source{[Name="SHOP",Kind="Database"]}[Data],', *(
                     [f'    Rows = Value.NativeQuery(Db, "{quoted}", null, [EnableFolding=true]),'] if sql else
                     ['    Schema = Db{[Name="SALES",Kind="Schema"]}[Data],', f'    Rows = Schema{{[Name="{warehouse.upper()}",Kind="Table"]}}[Data],']),
                 f'    Renamed = Table.RenameColumns(Rows, {{{renamed}}})', 'in', '    Renamed']
        return {'name': name, 'columns': [{'name': column, 'dataType': kind, 'sourceColumn': source[column]} for column, kind in tables[name]],
                'partitions': [{'name': name, 'mode': 'import', 'source': {'type': 'm', 'expression': steps}}],
                **({'measures': [{'name': key, 'expression': dax} for key, dax in formulas.items()]} if name == 'Orders' else {}),
                **({'dataCategory': 'Time'} if name == 'Date' else {})}
    links = [{'name': f'link{n}', 'fromTable': 'Orders', 'fromColumn': column, 'toTable': to, 'toColumn': key, 'isActive': active}
             for n, (column, to, key, active) in enumerate(RELATIONSHIPS) if to in tables]
    return {'name': 'Shop', 'compatibilityLevel': 1567,
            'model': {'culture': 'en-US', 'tables': [table(name) for name in tables], 'relationships': links}}


def _field(kind, table, name, alias=None):
    return {kind: {'Expression': {'SourceRef': {'Source': alias} if alias else {'Entity': table}}, 'Property': name}}


def _filter(table, name, operator, value):
    """A filter of a page or a visual: `in` a list, `>` a number for a measure, `>=` a date."""
    kind = 'Measure' if operator == '>' else 'Column'
    field = _field(kind, table, name, 'x')

    def literal(each):
        text = f"datetime'{each.isoformat()}T00:00:00'" if isinstance(each, date) else f'{each}L' if isinstance(each, int) else f"'{each}'"
        return {'Literal': {'Value': text}}
    test = ({'In': {'Expressions': [field], 'Values': [[literal(each)] for each in value]}} if operator == 'in' else
            {'Comparison': {'ComparisonKind': {'>': 1, '>=': 2}[operator], 'Left': field, 'Right': literal(value)}})
    return {'name': f'filter on {name}', 'field': _field(kind, table, name), 'type': 'Categorical' if operator == 'in' else 'Advanced',
            'filter': {'Version': 2, 'From': [{'Name': 'x', 'Entity': table, 'Type': 0}], 'Where': [{'Condition': test}]}}


def write_report(folder, formulas, tiles, kind='tables'):
    """A Power BI project over `tables` or `queries`, or one `flat table` or its `flat queries`, or with queries behind the tables that
    `kind` names. Each tile is (title, the name of its formula or of several, its (table, column) breakdown, several or None,
    its filters), and after those the kind of visual where it isn't a card or a bar chart: `tableEx` or `pivotTable`."""
    return save_report(folder, _model(formulas, kind), tiles)


def save_report(folder, model, tiles):
    folder = Path(folder)

    def save(path, content):
        path = folder / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(content), encoding='utf-8')
    save('Shop.pbip', {'version': '1.0', 'artifacts': [{'report': {'path': 'Shop.Report'}}]})
    save('Shop.SemanticModel/definition.pbism', {'version': '4.2'})
    save('Shop.SemanticModel/model.bim', model)
    save('Shop.Report/definition.pbir', {'version': '4.0', 'datasetReference': {'byPath': {'path': '../Shop.SemanticModel'}}})
    save('Shop.Report/definition/pages/pages.json', {'pageOrder': ['all'], 'activePageName': 'all'})
    save('Shop.Report/definition/pages/all/page.json', {'name': 'all', 'displayName': 'All'})
    for number, (title, names, breakdown, filters, *drawn) in enumerate(tiles):
        kind = drawn[0] if drawn else 'barChart' if breakdown else 'card'
        shown = {'Y' if kind == 'barChart' else 'Values': {'projections': [
            {'field': _field('Measure', 'Orders', name), 'queryRef': f'Orders.{name}', 'nativeQueryRef': name}
            for name in ([names] if isinstance(names, str) else names)]}}
        if breakdown:
            shown['Category' if kind == 'barChart' else 'Rows'] = {'projections': [{'field': _field('Column', *by), 'queryRef': '.'.join(by), 'nativeQueryRef': by[1]}
                                                 for by in ([breakdown] if isinstance(breakdown[0], str) else breakdown)]}
        if kind == 'tableEx' and breakdown:
            shown = {'Values': {'projections': shown['Rows']['projections'] + shown['Values']['projections']}}
        save(f'Shop.Report/definition/pages/all/visuals/v{number}/visual.json', {
            'name': f'v{number}', 'position': {'x': 0, 'y': number, 'z': number, 'height': 9, 'width': 9},
            'visual': {'visualType': kind, 'query': {'queryState': shown}, 'visualContainerObjects': {
                'title': [{'properties': {'text': {'expr': {'Literal': {'Value': f"'{title}'"}}}}}]}},
            'filterConfig': {'filters': [_filter(*each) for each in filters]}})
    return folder / 'Shop.pbip'
