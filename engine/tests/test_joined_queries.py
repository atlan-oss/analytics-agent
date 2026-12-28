"""A table behind SQL that someone typed into Power Query is a table of the model like any other: it is joined, filtered, dated and
ranked, whichever connector the query runs through and whatever the query calls its columns. What can't be known is refused by name."""
from pathlib import Path
import tempfile
import unittest

import plain_pytest  # noqa: F401  the engine's path, or a skip where its packages are missing
import test_everyday_formulas as everyday
from engine_steps import Runner
from shop import save_report

ORDERS = {'order_id': 'int64', 'order_date': 'dateTime', 'product_id': 'int64', 'amount': 'double'}
PRODUCTS = {'product_id': 'int64', 'product_name': 'string', 'category_id': 'int64'}
CATEGORIES = {'category_id': 'int64', 'category': 'string'}
DATES = {'date': 'dateTime', 'month': 'string', 'year': 'int64'}
LINKS = (('Orders', 'product_id', 'Products', 'product_id'), ('Products', 'category_id', 'Categories', 'category_id'), ('Orders', 'order_date', 'Dates', 'date'))
ROWS = '''
ATTACH ':memory:' AS shop; CREATE SCHEMA shop.sales; USE shop.sales;
CREATE TABLE categories AS SELECT * FROM (VALUES (1, 'Bikes'), (2, 'Gear'), (3, 'Trailers')) t(category_id, category);
CREATE TABLE products AS SELECT * FROM (VALUES (1, 'Road Bike', 1), (2, 'City Bike', 1), (3, 'Helmet', 2), (4, 'Bell', NULL)) t(product_id, product_name, category_id);
CREATE TABLE orders AS SELECT * FROM (VALUES (1, DATE '2024-01-05', 1, 100.0), (2, DATE '2024-01-20', 3, 10.0), (3, DATE '2024-02-03', 2, 60.0), (4, DATE '2024-02-09', 4, 5.0),
  (5, DATE '2025-01-07', 3, 20.0), (6, DATE '2025-02-01', 9, 7.0)) t(order_id, order_date, product_id, amount);
CREATE TABLE dates AS SELECT d::DATE AS "date", strftime(d, '%Y-%m') AS "month", year(d) AS "year" FROM range(DATE '2024-01-01', DATE '2026-01-01', INTERVAL 1 DAY) r(d);
'''


def typed(sql, through='Value.NativeQuery(Snowflake.Databases("example.snowflakecomputing.com", "WH"){[Name="SHOP"]}[Data], "SQL", null, [EnableFolding=true])', steps=''):
    """The Power Query of a table that comes from this SQL."""
    source = through.replace('SQL', sql.replace('"', '""'))
    return f'let Source = {source}, {steps} in Renamed' if steps else f'let Source = {source} in Source'


def picked(name):
    return (f'let Source = Snowflake.Databases("example.snowflakecomputing.com", "WH"), Db = Source{{[Name="SHOP",Kind="Database"]}}[Data], '
            f'Schema = Db{{[Name="SALES",Kind="Schema"]}}[Data], Rows = Schema{{[Name="{name.upper()}",Kind="Table"]}}[Data] in Rows')


def select(name, columns):
    return typed(f'SELECT {", ".join(columns)} FROM shop.sales.{name}')


class JoinedQueries(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        import duckdb
        self.con = duckdb.connect()
        self.con.execute(ROWS)
        self.addCleanup(self.con.close)
        self.tables = {'Orders': (ORDERS, select('orders', ORDERS)), 'Products': (PRODUCTS, select('products', PRODUCTS)),
                       'Categories': (CATEGORIES, select('categories', CATEGORIES)), 'Dates': (DATES, select('dates', DATES))}
        self.links, self.calculated = LINKS, {}

    def translate(self, formulas, tiles, dialect='duckdb'):
        """By title: the SQL, or why there is none. A tile is (title, formula, breakdown, filters)."""
        def table(name, columns, expression):
            return {'name': name, 'columns': [*({'name': each, 'dataType': kind, 'sourceColumn': each} if isinstance(kind, str) else {'name': each, 'dataType': kind[0], 'sourceColumn': kind[1]}
                                                for each, kind in columns.items()),
                                              *({'name': each, 'type': 'calculated', 'dataType': 'string', 'expression': dax} for (home, each), dax in self.calculated.items() if home == name)],
                    'partitions': [{'name': name, 'mode': 'import', 'source': {'type': 'm', 'expression': expression}}],
                    **({'measures': [{'name': key, 'expression': dax} for key, dax in formulas.items()]} if name == 'Orders' else {})}
        model = {'name': 'Shop', 'compatibilityLevel': 1567, 'model': {'culture': 'en-US', 'tables': [table(name, *each) for name, each in self.tables.items()], 'relationships': [
            {'name': f'link{n}', 'fromTable': one, 'fromColumn': key, 'toTable': other, 'toColumn': to, **(more[0] if more else {})} for n, (one, key, other, to, *more) in enumerate(self.links)
            if one in self.tables and other in self.tables]}}
        with tempfile.TemporaryDirectory() as folder:
            run = Runner(Path(folder) / 'run')
            run.stage('s0_inputs.py', '--dialect', dialect, '--bi', str(save_report(Path(folder) / 'report', model, tiles)), '--bi-vendor', 'powerbi')
            for step in ('a1_parse_bi', 'a2_question_units', 'a3_translate'):
                run.stage(step)
            title = {unit['unit_id']: unit['title'] for unit in run.read('question_units.json')['units']}
            found = {title[each['unit_id']]: each['reason'] for each in run.read('a3_compile_report.json')['refused']}
            found.update({title[each['provenance']['bi']['unit_id']]: each['untranslatable'][0]['why'] if each['untranslatable'] else each['sql'] for each in run.read('bi_candidates.json')['candidates']})
            return found

    def rows(self, sql):
        self.assertIn('SELECT', sql)
        return {row[0] if len(row) > 1 else None: row[-1] for row in self.con.execute(sql).fetchall()}

    def show(self, dax, by=None, filters=(), **more):
        return self.rows(self.translate({'Revenue': 'SUM(Orders[amount])', 'Shown': dax, **more}, [('tile', 'Shown', by, list(filters))])['tile'])

    def test_a_chain_from_the_orders_to_the_category(self):
        by = ('Categories', 'category')
        for name, tables in (('every table', self.tables), ('the last one picked', {**self.tables, 'Categories': (CATEGORIES, picked('categories'))}),
                             ('the middle one picked', {**self.tables, 'Products': (PRODUCTS, picked('products'))}),
                             ('only the middle one typed', {**self.tables, 'Orders': (ORDERS, picked('orders')), 'Categories': (CATEGORIES, picked('categories'))})):
            with self.subTest(name):
                self.tables = tables
                self.assertEqual({'Bikes': 160, 'Gear': 30, None: 12}, self.show('[Revenue]', by))
                self.assertEqual({'Gear': 30}, self.show('[Revenue]', by, [('Categories', 'category', 'in', ['Gear'])]))
                self.assertEqual({'2024-01': 10, '2025-01': 20}, self.show('[Revenue]', ('Dates', 'month'), [('Categories', 'category', 'in', ['Gear'])]))
                self.assertEqual({'Bikes': 1, 'Gear': 2, None: 3, 'Trailers': 4}, self.show('RANKX(ALL(Categories[category]), [Revenue])', by))
                self.assertEqual({'Bikes': 160 / 202, 'Gear': 30 / 202, None: 12 / 202}, self.show('DIVIDE([Revenue], CALCULATE([Revenue], ALL(Categories)))', by))
                self.assertEqual({'Bikes': 160, 'Gear': 30, None: 12, 'Trailers': 0}, self.show('[Revenue] + 0', by))

    def test_a_calendar_that_is_a_query(self):
        by = ('Dates', 'year')
        self.assertEqual({2025: 175}, self.show('CALCULATE([Revenue], SAMEPERIODLASTYEAR(Dates[date]))', by))
        self.assertEqual({2024: 175, 2025: 202}, self.show('CALCULATE([Revenue], FILTER(ALLSELECTED(Dates[date]), Dates[date] <= MAX(Dates[date])))', by))
        self.assertEqual({'2025-02': 27}, self.show('TOTALYTD([Revenue], Dates[date])', ('Dates', 'month'), [('Dates', 'month', 'in', ['2025-02'])]))

    def test_a_running_total_without_a_calendar_shown_by_another_table(self):
        """The total over the date alone stays in its category. One over the whole table takes the category off too, and a category that
        never sold then shows the orders without a date, which come before all others."""
        del self.tables['Dates']
        by, upto = ('Categories', 'category'), 'Orders[order_date] <= MAX(Orders[order_date])'
        self.assertEqual({'Bikes': 160, 'Gear': 30, None: 12}, self.show(f'CALCULATE([Revenue], FILTER(ALLSELECTED(Orders[order_date]), {upto}))', by))
        self.assertEqual({'Bikes': 170, 'Gear': 195, None: 202}, self.show(f'CALCULATE([Revenue], FILTER(ALL(Orders), {upto}))', by))
        self.assertEqual({'Bikes': 160}, self.show(f'CALCULATE([Bikes], FILTER(ALLSELECTED(Orders[order_date]), {upto}))', by,
                         Bikes='CALCULATE([Revenue], KEEPFILTERS(Categories[category] = "Bikes"))'))
        self.con.execute('INSERT INTO orders VALUES (7, NULL, 1, 1.0)')
        self.assertEqual({'Bikes': 171, 'Gear': 196, None: 203, 'Trailers': 1}, self.show(f'CALCULATE([Revenue], FILTER(ALL(Orders), {upto}))', by))
        self.assertEqual({'Bikes': 171, 'Gear': 196}, self.show(f'CALCULATE([Revenue], FILTER(ALL(Orders), {upto}))', by, [
            ('Categories', 'category', 'in', ['Bikes', 'Gear'])]))

    def test_every_way_to_run_a_query(self):
        for through in ('Value.NativeQuery(Odbc.DataSource("driver={Some Driver};database=shop"), "SQL")', 'Odbc.Query("dsn=shop", "SQL")',
                        'Sql.Database("server", "shop", [Query="SQL"])', 'PostgreSQL.Database("server", "shop", [Query="SQL"])',
                        'Value.NativeQuery(Sql.Database("server", "shop"), "SQL", null, [EnableFolding=true])', 'AmazonRedshift.Database("server", "shop", [Query="SQL"])',
                        'Oracle.Database("server", [Query="SQL"])', 'MySQL.Database("server", "shop", [Query="SQL"])', 'Snowflake.Databases("example.snowflakecomputing.com", "WH", [Query="SQL"])',
                        'Value.NativeQuery(Databricks.Catalogs("example.net", "/sql"){[Name="shop",Kind="Database"]}[Data], "SQL")'):
            with self.subTest(through):
                self.tables = {'Orders': (ORDERS, typed(f'SELECT {", ".join(ORDERS)} FROM shop.sales.orders', through)),
                               'Products': (PRODUCTS, typed(f'SELECT {", ".join(PRODUCTS)} FROM shop.sales.products', through))}
                self.assertEqual({'Road Bike': 100, 'City Bike': 60, 'Helmet': 30, 'Bell': 5, None: 7}, self.show('[Revenue]', ('Products', 'product_name')))

    def test_a_query_that_sql_server_cannot_read_inside_another(self):
        """It takes no WITH there, and no ORDER BY without a TOP. A table without a schema is the login's own, `shop..orders`."""
        import sqlglot
        through = 'Sql.Database("server", "shop", [Query="SQL"])'
        self.tables['Orders'] = (ORDERS, typed('WITH large AS (SELECT * FROM sales.orders WHERE amount > 6), kept AS (SELECT * FROM large WHERE amount < 90) '
                                               'SELECT k.order_id, k.order_date, k.product_id, k.amount FROM kept k ORDER BY k.order_date', through))
        self.tables['Products'] = (PRODUCTS, typed('SELECT TOP 100 * FROM products ORDER BY product_id', through))
        found = self.translate({'Shown': 'SUM(Orders[amount])'}, [('tile', 'Shown', ('Products', 'product_name'), [])], 'tsql')['tile']
        self.assertNotIn('WITH', found.upper())
        self.assertEqual(1, found.upper().count('ORDER BY'), found)
        self.assertIn('shop..products', found)
        self.con.execute('CREATE SCHEMA shop.dbo; CREATE VIEW shop.dbo.products AS SELECT * FROM shop.sales.products')
        self.assertEqual({'City Bike': 60, 'Helmet': 30, None: 7}, self.rows(sqlglot.transpile(found.replace('shop..', 'shop.dbo.'), read='tsql', write='duckdb')[0]))
        self.tables['Orders'] = (ORDERS, typed('WITH n AS (SELECT 1 AS i UNION ALL SELECT i + 1 FROM n WHERE i < 3) SELECT i AS order_id, NULL AS order_date, i AS product_id, i AS amount FROM n', through))
        self.assertIn('recursive WITH', self.translate({'Shown': 'SUM(Orders[amount])'}, [('tile', 'Shown', None, [])], 'tsql')['tile'])

    def test_two_queries_over_one_table_and_a_name_that_another_table_reads(self):
        """`Orders` is this model's table of that name, not the summary that happens to read the warehouse's orders."""
        self.tables = {'Orders': (ORDERS, typed(f'SELECT {", ".join(ORDERS)} FROM shop.sales.orders WHERE amount > 6')),
                       'Best': ({'product_id': 'int64', 'best': 'double'}, typed('SELECT product_id, MAX(amount) AS best FROM shop.sales.orders GROUP BY product_id'))}
        self.links = [('Orders', 'product_id', 'Best', 'product_id')]
        self.assertEqual({100: 100, 60: 60, 20: 30, 5: 0, 7: 7}, self.show('[Revenue] + 0', ('Best', 'best')))
        self.assertEqual({1: 100, 2: 60, 3: 30, 9: 7}, self.show('[Revenue]', ('Orders', 'product_id')))
        self.assertEqual({None: 192}, self.show('SUMX(Best, Best[best])'))

    def test_columns_that_the_query_or_only_the_warehouse_names(self):
        self.con.execute('CREATE TABLE spelled AS SELECT order_id AS "Order Id", product_id AS "Product Id", amount AS "Net Amount" FROM orders')
        self.tables['Orders'] = ({'Order Id': 'int64', 'Product Id': 'int64', 'Net Amount': 'double'}, typed('SELECT * FROM shop.sales.spelled'))
        self.links = [('Orders', 'Product Id', 'Products', 'product_id')]
        self.assertEqual({'Road Bike': 100, 'City Bike': 60, 'Helmet': 30, 'Bell': 5, None: 7}, self.show('SUM(Orders[Net Amount])', ('Products', 'product_name')))
        found = self.translate({'Shown': 'SUM(Orders[Net Amount])'}, [('tile', 'Shown', ('Products', 'product_name'), [])], 'snowflake')['tile']
        self.assertIn('"Net Amount"', found)                 # Snowflake knows it by no other spelling
        self.assertNotIn('"product_name"', found)            # and this one it holds in capitals

    def test_a_label_that_several_queries_use_for_different_columns(self):
        """A dashboard calls a column `Area` in two tables, and each query calls it something else."""
        self.tables = {
            'Orders': ({'product_id': ('int64', 'Product Id'), 'amount': ('double', 'Net Amount'), 'Area': ('string', 'Sales Area')}, typed(
                'SELECT product_id AS "Product Id", amount AS "Net Amount", CASE WHEN amount > 50 THEN \'North\' ELSE \'South\' END AS "Sales Area" FROM shop.sales.orders')),
            'Products': ({'product_id': 'int64', 'Area': ('string', 'Made In')}, typed(
                'SELECT product_id, CASE WHEN category_id = 1 THEN \'Italy\' ELSE \'Spain\' END AS "Made In" FROM shop.sales.products')),
            'Targets': ({'Area': ('string', 'Target Area'), 'target': 'double'}, typed('SELECT \'North\' AS "Target Area", 100.0 AS target'))}
        self.assertEqual({'North': 160, 'South': 42}, self.show('[Revenue]', ('Orders', 'Area')))
        self.assertEqual({'Italy': 160, 'Spain': 35, None: 7}, self.show('[Revenue]', ('Products', 'Area')))
        self.assertEqual({'Spain': 35, None: 7}, self.show('[Revenue]', ('Products', 'Area'), [('Orders', 'Area', 'in', ['South'])]))
        self.assertEqual({'South': 35}, self.show('[Revenue]', ('Orders', 'Area'), [('Products', 'Area', 'in', ['Spain'])]))
        found = self.translate({'Revenue': 'SUM(Orders[amount])'}, [('tile', 'Revenue', [('Orders', 'Area'), ('Products', 'Area')], [])])['tile']
        self.assertEqual({('North', 'Italy', 160), ('South', 'Spain', 35), ('South', None, 7)}, {tuple(row) for row in self.con.execute(found).fetchall()})

    def test_a_plan_by_month_shown_by_fiscal_year(self):
        """Many days have the plan's month, so the two are linked many to many, by a column whose name has a space. Each month of the plan counts once."""
        self.con.execute("""CREATE TABLE calendar AS SELECT "date", "month" AS "Year Month", CASE WHEN "month" < '2024-07' THEN 'FY 24' ELSE 'FY 25' END AS "Fiscal Year" FROM dates;
                            CREATE TABLE plan AS SELECT * FROM (VALUES ('2024-05', 10.0), ('2024-06', 20.0), ('2024-07', 5.0)) t("Year Month", planned)""")
        calendar = {'date': 'dateTime', 'Year Month': 'string', 'Fiscal Year': 'string'}
        self.tables = {'Orders': ({'Year Month': 'string', 'planned': 'double'}, picked('plan')), 'Dates': (calendar, picked('calendar'))}
        self.links = [('Orders', 'Year Month', 'Dates', 'Year Month', {'fromCardinality': 'many', 'toCardinality': 'many', 'crossFilteringBehavior': 'oneDirection'})]
        found = self.translate({'Planned': 'SUM(Orders[planned])'}, [('tile', 'Planned', ('Dates', 'Fiscal Year'), []), ('month', 'Planned', ('Dates', 'Year Month'), [])])
        self.assertEqual({'FY 24': 30, 'FY 25': 5}, self.rows(found['tile']))
        self.assertEqual({'2024-05': 10, '2024-06': 20, '2024-07': 5}, self.rows(found['month']))

    def test_a_strict_comparison_of_text(self):
        """== tells an empty value from a blank, and capitals still make no difference."""
        self.assertEqual({None: 1}, self.show('COUNTROWS(FILTER(Products, Products[product_name] == "HELMET"))'))
        self.assertEqual({None: 30}, self.show('CALCULATE([Revenue], Products[product_name] == "HELMET")'))

    def test_a_column_called_by_a_word_of_sql(self):
        self.con.execute('CREATE TABLE teams AS SELECT product_id, amount, CASE WHEN amount > 50 THEN 1 ELSE 2 END AS "group" FROM orders')
        for sql in ('SELECT product_id, amount, "group" FROM shop.sales.teams', 'SELECT * FROM shop.sales.teams'):
            with self.subTest(sql):
                self.tables['Orders'] = ({'product_id': 'int64', 'amount': 'double', 'group': 'int64'}, typed(sql))
                self.assertEqual({1: 160, 2: 42}, self.show('[Revenue]', ('Orders', 'group')))

    def test_a_query_that_reads_no_table(self):
        self.tables['Products'] = (PRODUCTS, typed("SELECT 1 AS product_id, 'One' AS product_name, 1 AS category_id UNION ALL SELECT 3, 'Three', 2"))
        self.assertEqual({'One': 100, 'Three': 30, None: 72}, self.show('[Revenue]', ('Products', 'product_name')))
        self.tables['Orders'] = (ORDERS, typed("SELECT r AS order_id, DATE '2024-01-01' AS order_date, r AS product_id, 10.0 AS amount FROM range(1, 4) t(r)"))
        self.assertEqual({None: 30}, self.show('[Revenue]'))

    def test_a_comment_or_a_semicolon_at_the_end(self):
        self.tables['Orders'] = (ORDERS, typed(f'SELECT {", ".join(ORDERS)} FROM shop.sales.orders; '))
        self.tables['Products'] = (PRODUCTS, typed(f'SELECT {", ".join(PRODUCTS)} FROM shop.sales.products -- all of them'))
        self.assertEqual({'Road Bike': 100, 'City Bike': 60, 'Helmet': 30, 'Bell': 5, None: 7}, self.show('[Revenue]', ('Products', 'product_name')))

    def test_a_column_that_the_model_adds(self):
        self.calculated = {('Orders', 'size'): 'IF(Orders[amount] >= 50, "Large", "Small")', ('Orders', 'kind'): 'RELATED(Products[product_name])'}
        for source in (self.tables['Orders'][1], picked('orders')):
            with self.subTest(source):
                self.tables['Orders'] = (ORDERS, source)
                self.assertEqual({'Large': 160, 'Small': 42}, self.show('[Revenue]', ('Orders', 'size')))
                self.assertEqual({None: 160}, self.show('CALCULATE([Revenue], Orders[size] = "large")'))
                self.assertEqual({2024: 160}, self.show('CALCULATE([Revenue], Orders[size] = "Large")', ('Dates', 'year')))
                self.assertEqual({2024: 15, 2025: 27}, self.show('CALCULATE([Revenue], Orders[size] <> "Large")', ('Dates', 'year')))
                self.assertEqual({'Large': 160, 'Small': 160}, self.show('CALCULATE([Revenue], Orders[size] = "Large")', ('Orders', 'size')))
                self.assertEqual({'Large': 160}, self.show('CALCULATE([Revenue], KEEPFILTERS(Orders[size] = "Large"))', ('Orders', 'size')))
                self.assertEqual({'Large': 160 / 202, 'Small': 42 / 202}, self.show('DIVIDE([Revenue], CALCULATE([Revenue], ALL(Orders[size])))', ('Orders', 'size')))
                self.assertEqual({None: 160}, self.show('CALCULATE([Revenue], Orders[size] = "Large")', None, [('Orders', 'size', 'in', ['Small'])]))
                self.assertEqual({'Large': 1, 'Small': 2}, self.show('RANKX(ALL(Orders[size]), [Revenue])', ('Orders', 'size')))
                self.assertEqual({'Large': 160, 'Small': 42}, self.show(
                    'CALCULATE([Revenue], FILTER(ALL(Orders[order_date]), Orders[order_date] <= MAX(Orders[order_date])))', ('Orders', 'size')))
                self.assertEqual({'Large': 170, 'Small': 202}, self.show(
                    'CALCULATE([Revenue], FILTER(ALL(Orders), Orders[order_date] <= MAX(Orders[order_date])))', ('Orders', 'size')))
        self.assertEqual({'Road Bike': 100, 'City Bike': 60, 'Helmet': 30, 'Bell': 5, None: 7}, self.show('[Revenue]', ('Orders', 'kind')))

    def test_what_cannot_be_known_is_refused_with_the_reason(self):
        orders = 'SELECT order_id, order_date, product_id, amount FROM shop.sales.orders WHERE order_date >= '
        for name, query, why in (
                ('a parameter that has no value', f'let Source = Value.NativeQuery(Odbc.DataSource("dsn=shop"), "{orders}\'" & StartDate & "\'") in Source', 'StartDate'),
                ('text that is made when the report is refreshed', f'let Source = Value.NativeQuery(Snowflake.Databases("example.snowflakecomputing.com", "WH"){{[Name="SHOP"]}}[Data], "{orders}\'"'
                 ' & Date.ToText(DateTime.Date(DateTime.LocalNow())) & "\'") in Source', 'native SQL is built from an expression')):
            with self.subTest(name):
                self.tables['Orders'] = (ORDERS, query)
                self.assertIn(why, self.translate({'Shown': 'SUM(Orders[amount])'}, [('tile', 'Shown', ('Products', 'product_name'), [])])['tile'])


class SomeTablesBehindQueries(everyday.Answers, unittest.TestCase):
    """The everyday formulas where only some of the tables are queries, in both directions."""
    formulas = {name: group[name] for group, names in (
        (everyday.RUNNING_TOTALS, ('over the table', 'as Power BI writes it', 'by month', 'as a share')), (everyday.PERIODS, ('year to date', 'last year', 'growth by hand', 'by ship date')),
        (everyday.PEOPLE, ('new customers', 'average for a customer', 'large customers', 'top three of all products')),
        (everyday.FILTERS, ('dear products', 'outside the north')), (everyday.VALUES, ('margin', 'nothing is zero'))) for name in names}

    def test_only_the_orders(self):
        self.kind = 'Orders'
        self.check(self.formulas)

    def test_only_the_tables_around_them(self):
        self.kind = 'Products Customers Date'
        self.check(self.formulas)


if __name__ == '__main__':
    unittest.main()
