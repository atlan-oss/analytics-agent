"""Answers from filter context and the current row, on the shop's tables and typed queries."""
import unittest
from contextlib import nullcontext
from unittest.mock import patch

import test_everyday_formulas as shop
import test_flat_table_formulas as flat
import shop as data
import dax_shop_oracle as hand
from metrics_agent.plugs.readers.bicompile.reader_hooks import FormulaCompiler


def in_context(self, unit, rules, dialect, *, model=None, **kwargs):
    from metrics_agent.plugs.readers.bicompile.context import compile_in_context
    return compile_in_context(unit, model, rules, dialect)


class FilterContext(unittest.TestCase):
    def test_period_end_and_first_nonblank_date(self):
        forms = {'last': ("CLOSINGBALANCEYEAR([Revenue],'Date'[Date])", None),
                 'first': ("FIRSTNONBLANK('Date'[Date],[Revenue])", None)}
        with patch.object(FormulaCompiler, 'compile_unit', in_context):
            rows = shop.Answers().answers(forms, {'picked': (None, [shop.PAGE_2024])})
        orders = [o for o in shop.ORDERS if o.date and o.date.year == 2024 and o.amount is not None]
        self.assertEqual(rows['last|picked'], [(shop.total(o for o in orders if (o.date.month,o.date.day) == (12,31)),)])
        self.assertEqual(rows['first|picked'], [(min(o.date for o in orders),)])

    def test_iterator_percentiles_include_blank_and_duplicate_rows(self):
        vals = [None] + sorted(o.amount for o in shop.ORDERS if o.amount is not None)
        forms = {'constant': ('PERCENTILEX.INC(Orders,9,0.75)', 9),
                 'first': ('PERCENTILEX.INC(Orders,Orders[Amount],0)', None),
                 'half': ('MEDIANX(Orders,Orders[Amount])', (vals[7] + vals[8]) / 2),
                 'lower': ('PERCENTILEX.INC(Orders,Orders[Amount],0.02)', vals[1] * 0.3),
                 'upper': ('PERCENTILEX.EXC(Orders,Orders[Amount],0.75)', vals[11] + 0.75 * (vals[12]-vals[11]))}
        with patch.object(FormulaCompiler, 'compile_unit', in_context):
            got = shop.Answers().answers(forms, {'card': (None, [])})
        for name, (_, wanted) in forms.items():
            with self.subTest(name):
                self.assertIsInstance(got[name+'|card'], list, got[name+'|card'])
                self.assertEqual(got[name+'|card'][0][0], wanted)

    def test_currency_is_rounded_on_each_row(self):
        from decimal import Decimal, ROUND_HALF_UP

        make = data._model
        def model(formulas, kind):
            info = make(formulas, kind)
            orders = next(t for t in info['model']['tables'] if t['name'] == 'Orders')
            next(c for c in orders['columns'] if c['name'] == 'Amount')['dataType'] = 'decimal'
            return info
        with patch.object(data, '_model', model), patch.object(FormulaCompiler, 'compile_unit', in_context):
            got = shop.Answers().answers({'part': ('SUMX(Orders,Orders[Amount] / 3)',None)}, {'card': (None, [])})
        wanted = sum((Decimal(str(o.amount))/3).quantize(Decimal('0.0001'), rounding=ROUND_HALF_UP) for o in shop.ORDERS if o.amount is not None)
        self.assertEqual(Decimal(str(got['part|card'][0][0])), wanted)

    def test_statistics_over_each_order(self):
        import statistics
        from math import prod

        values = [o.quantity + 1 for o in shop.ORDERS]
        expected = {'STDEVX.S': statistics.stdev(values), 'STDEVX.P': statistics.pstdev(values),
                    'VARX.S': statistics.variance(values), 'VARX.P': statistics.pvariance(values),
                    'PRODUCTX': prod(values), 'GEOMEANX': statistics.geometric_mean(values)}
        forms = {str(i): (f'{name}(Orders,Orders[Quantity] + 1)', value) for i, (name, value) in enumerate(expected.items())}
        with patch.object(FormulaCompiler, 'compile_unit', in_context):
            got = shop.Answers().answers(forms, {'card': (None, [])})
        for key, (_, value) in forms.items():
            with self.subTest(formula=forms[key][0]):
                self.assertIsInstance(got[key+'|card'], list, got[key+'|card'])
                self.assertAlmostEqual(got[key+'|card'][0][0], value)

    def test_by_hand_iterator_median_keeps_empty_members(self):
        column = hand.MONTH
        measure = hand.measure('Revenue', hand.MEASURES['Revenue'])
        result = hand.over('MEDIAN', hand.values_of(column), measure)
        self.assertIsNone(result.value(hand.Env()))

    def test_order_statistics_and_products(self):
        amounts = sorted(o.amount for o in shop.ORDERS if o.amount is not None)
        from math import prod
        forms = {'median': ('PERCENTILE.INC(Orders[Amount],0.5)', amounts[len(amounts)//2]),
                 'middle': ('PERCENTILE.EXC(Orders[Amount],0.5)', amounts[len(amounts)//2]),
                 'product': ('PRODUCT(Orders[Quantity])', prod(o.quantity for o in shop.ORDERS)),
                 'mean': ('GEOMEAN(Orders[Quantity])', prod(o.quantity for o in shop.ORDERS) ** (1/len(shop.ORDERS))),
                 'flags': ('(TRUE() + FALSE()) * TRUE()', 1)}
        with patch.object(FormulaCompiler, 'compile_unit', in_context):
            rows = shop.Answers().answers(forms, {'card': (None, [])})
        for name, (_, value) in forms.items():
            with self.subTest(name):
                self.assertIsInstance(rows[name+'|card'], list)
                self.assertAlmostEqual(rows[name+'|card'][0][0], value)

    def test_distinct_union_of_members_with_different_lineage(self):
        forms = {'members': ('COUNTROWS(DISTINCT(UNION(VALUES(Orders[Customer ID]), VALUES(Customers[Customer ID]))))', None),
                 'copies': ('COUNTROWS(UNION({1,1}, {1,2}))', None)}
        with patch.object(FormulaCompiler, 'compile_unit', in_context):
            got = shop.Answers().answers(forms, {'card': (None, [])})
        ids = {o.customer for o in shop.ORDERS} | {c[0] for c in shop.CUSTOMERS}
        self.assertEqual(got, {'members|card': [(len(ids),)], 'copies|card': [(4,)]})

    def test_lineage_and_membership_of_generated_tables(self):
        forms = {
            'selected': 'CALCULATE([Revenue],TREATAS({1,3,1},Products[Product ID]))',
            'positions': 'SUMX(GENERATESERIES(2,8,3),[Value])',
            'kept': 'COUNTROWS(FILTER(Orders, Orders[Status] IN {"open","paid"}))',
            'projected': 'SUMX(SELECTCOLUMNS(Orders,"each",Orders[Quantity]),[each])',
            'union': 'COUNTROWS(UNION(VALUES(Customers[Region]), VALUES(Customers[Region])))',
            'related': 'SUMX(Customers,COUNTROWS(RELATEDTABLE(Orders)))',
            'contains': 'CONTAINS(VALUES(Customers[Region]), Customers[Region], "north")',
            'labels': 'CONCATENATEX(DISTINCT(Products[Category]),Products[Category],",",Products[Category],ASC)',
        }
        regions = {c[2] for c in shop.CUSTOMERS} | {None}
        listed = {c[0] for c in shop.CUSTOMERS}
        expected = [shop.total(o for o in shop.ORDERS if o.product in {1,3}), sum(range(2,9,3)),
                    sum((o.status or '').lower() in ('open','paid') for o in shop.ORDERS),
                    sum(o.quantity for o in shop.ORDERS), 2 * len(regions),
                    sum(o.customer in listed for o in shop.ORDERS), True,
                    ','.join(sorted({p[2] for p in shop.PRODUCTS}))]
        with patch.object(FormulaCompiler, 'compile_unit', in_context):
            rows = shop.Answers().answers({k: (v,None) for k,v in forms.items()}, {'card': (None,[])})
        for name, value in zip(forms, expected):
            with self.subTest(name):
                self.assertEqual(rows[name + '|card'], [(value,)])

    def test_crossfilter_flag_uses_the_active_direction(self):
        flag = 'ISCROSSFILTERED(Customers[Region])'
        reverse = 'CROSSFILTER(Orders[Customer ID],Customers[Customer ID],BOTH)'
        forms = {'one': (flag, None), 'both': (f'CALCULATE({flag},{reverse})', None)}
        with patch.object(FormulaCompiler, 'compile_unit', in_context):
            got = shop.Answers().answers(forms, {'paid': (None, [('Orders','Status','in',['Paid'])])})
        self.assertEqual(got, {'one|paid': [(False,)], 'both|paid': [(True,)]})

    def test_reverse_relationship_keeps_customers_with_a_matching_order(self):
        formula = ('CALCULATE(COUNTROWS(VALUES(Customers[Customer ID])),'
                   'CROSSFILTER(Orders[Customer ID], Customers[Customer ID], BOTH))')
        listed = {c[0] for c in shop.CUSTOMERS}
        wanted = {o.customer if o.customer in listed else None for o in shop.ORDERS if o.status == 'Paid'}
        with patch.object(FormulaCompiler, 'compile_unit', in_context):
            rows = shop.Answers().answers({'buyers': (formula, None)}, {'paid': (None, [('Orders', 'Status', 'in', ['Paid'])])})
        self.assertEqual(rows['buyers|paid'], [(len(wanted),)])

    def test_known_filter_flag_eliminates_an_unused_source(self):
        import sqlglot

        formula = 'IF(ISFILTERED(Customers[Region]) || ISFILTERED(Orders[Status]), SUM(Orders[Quantity]), COUNTROWS(Products))'
        sources = set()
        def compile_unit(*args, **kwargs):
            result = in_context(*args, **kwargs)
            if result.sql:
                tables = sqlglot.parse_one(result.sql, read='duckdb').find_all(sqlglot.exp.Table)
                sources.update(t.name.lower() for t in tables if t.db)
            return result
        with patch.object(FormulaCompiler, 'compile_unit', compile_unit):
            got = shop.Answers().answers({'count': (formula,None)}, {'card': (None, [])})
        self.assertEqual(got['count|card'], [(len(shop.PRODUCTS),)])
        self.assertEqual(sources, {'products'})

    def test_constant_date_predicates_do_not_build_member_frames(self):
        formula = """COUNTROWS(CALCULATETABLE(VALUES(Orders[Customer ID]),
                     Orders[Order Date] >= DATE(2024,1,1), Orders[Order Date] < DATE(2025,1,1),
                     KEEPFILTERS(NOT ISBLANK(Orders[Customer ID]))))"""
        import sqlglot

        statements = []
        def compile_unit(*args, **kwargs):
            result = in_context(*args, **kwargs)
            if result.sql:
                statements.append(result.sql)
            return result
        with patch.object(FormulaCompiler, 'compile_unit', compile_unit):
            got = shop.Answers().answers({'count': (formula,None)}, {'card': (None,[])})
        wanted = {o.customer for o in shop.ORDERS if o.customer and o.date and o.date.year == 2024}
        self.assertEqual(got['count|card'], [(len(wanted),)])
        for sql in statements:
            self.assertLess(len(sql.encode()), 3000)
            tables = sqlglot.parse_one(sql, read="duckdb").find_all(sqlglot.exp.Table)
            self.assertEqual(sum(t.name.lower() == "orders" for t in tables), 1)

    def test_complex_measures_of_one_visual_share_one_answer(self):
        import tempfile
        from pathlib import Path

        import duckdb
        from engine_steps import Runner

        forms = {f'amount{i}': f'VAR q = MAX(Orders[Quantity]) - {i} RETURN CALCULATE(SUM(Orders[Amount]), Orders[Quantity] = q)'
                 for i in range(6)}
        with tempfile.TemporaryDirectory() as tmp, data.database(duckdb) as con, patch.object(FormulaCompiler, 'compile_unit', in_context):
            root = Path(tmp)
            report = data.write_report(root/'report', forms, [('amounts', list(forms), ('Products','Category'), [])])
            run = Runner(root/'run')
            run.stage('s0_inputs.py', '--dialect','duckdb','--bi',str(report),'--bi-vendor','powerbi')
            for step in ('a1_parse_bi', 'a2_question_units', 'a3_translate'):
                run.stage(step)
            candidates = run.read('bi_candidates.json')['candidates']
            self.assertEqual(len(candidates), 1)
            query = con.execute(candidates[0]['sql'])
            names = [d[0] for d in query.description]
            actual = {r[0]: [r[names.index(name)] for name in forms] for r in query.fetchall()}
        for _, _, category, _ in shop.PRODUCTS:
            orders = [o for o in shop.ORDERS if data.LISTED['Products'][o.product][2] == category]
            q = max(o.quantity for o in orders)
            self.assertEqual(actual[category], [shop.total(o for o in orders if o.quantity == q-i) for i in range(6)])

    def test_mixed_routes_keep_groups_present_on_either_side(self):
        import tempfile
        from pathlib import Path

        import duckdb
        from engine_steps import Runner

        forms = {'Revenue': 'SUM(Orders[Amount])',
                 'selected': 'SUMX(VALUES(Products[Category]), CALCULATE([Revenue], ALLSELECTED(Products[Category])))',
                 'empty': 'IF(ISBLANK([Revenue]),SUMX(GENERATESERIES(1,2),[Value]))'}
        picked = ['Bikes', 'Gear']
        tile = ('sales', ['selected', 'empty'], ('Customers','Region'), [('Products','Category','in',picked)])
        with tempfile.TemporaryDirectory() as tmp, data.database(duckdb) as con:
            root = Path(tmp)
            report = data.write_report(root/'report', forms, [tile])
            run = Runner(root/'run')
            run.stage('s0_inputs.py', '--dialect','duckdb','--bi',str(report),'--bi-vendor','powerbi')
            for step in ('a1_parse_bi', 'a2_question_units', 'a3_translate'):
                run.stage(step)
            candidates = run.read('bi_candidates.json')['candidates']
            self.assertEqual(len(candidates), 1)
            query = con.execute(candidates[0]['sql'])
            names = [d[0] for d in query.description]
            actual = {r[0]: (r[names.index('selected')],r[names.index('empty')]) for r in query.fetchall()}
        regions = {c[0]:c[2] for c in shop.CUSTOMERS}
        for region in set(regions.values()):
            value = shop.total(o for o in shop.ORDERS if regions.get(o.customer) == region and data.LISTED['Products'][o.product][2] in picked)
            self.assertEqual(actual[region], (len(picked)*value,None) if value is not None else (None,3))

    def test_independent_variables_share_the_definition_frame(self):
        fixture = shop.Answers()
        fixture.helpers = {f'step{i}': (f'VAR q = MAX(Orders[Quantity]) - {i} RETURN CALCULATE(SUM(Orders[Amount]), Orders[Quantity] = q)', None) for i in range(14)}
        vars_ = ' '.join(f'VAR p{i} = [step{i}]' for i in range(14))
        f = vars_ + ' RETURN ' + ' + '.join(f'p{i}' for i in range(14))
        with patch.object(FormulaCompiler, 'compile_unit', in_context):
            got = fixture.answers({'sum': (f,None)}, {'card': (None,[])})
        self.assertEqual(got['sum|card'], [(shop.total(shop.ORDERS),)])

    def test_repeated_measure_shares_its_frame(self):
        fixture = shop.Answers()
        fixture.helpers = {'Last sale': ("VAR d = MAX(Orders[Order Date]) RETURN CALCULATE(SUM(Orders[Amount]), Orders[Order Date] = d)", None)}
        formulas = {'repeated': (' + '.join(['[Last sale]'] * 8), None)}
        with patch.object(FormulaCompiler, 'compile_unit', in_context):
            got = fixture.answers(formulas, {'card': (None, [])})
        last = max(o.date for o in shop.ORDERS if o.date)
        self.assertEqual(got['repeated|card'], [(8 * shop.total(o for o in shop.ORDERS if o.date == last),)])

    def test_calculation_items_keep_the_existing_translation(self):
        make = data._model
        def model(formulas, kind):
            info = make(formulas, kind)
            info['model']['tables'].append(dict(name='Presentation',
                columns=[dict(name='View', dataType='string', sourceColumn='Name')],
                calculationGroup=dict(calculationItems=[dict(name='Twice', expression='SELECTEDMEASURE() * 2', ordinal=0)]),
                partitions=[dict(name='Presentation', mode='import', source=dict(type='calculationGroup'))]))
            return info
        f = "COALESCE([Revenue],0)"
        with patch.object(data, '_model', model):
            fixture = shop.Answers()
            tiles = {'category': ([('Presentation','View'),('Products','Category')], [])}
            got = fixture.answers({'shown': (f,None)}, tiles)
            with patch.object(FormulaCompiler, 'compile_unit', in_context):
                forced = fixture.answers({'shown': (f,None)}, tiles)
            self.assertIn('Calculation group', forced['shown|category'])
        expected = {(c, 'Twice', 2 * shop.total(o for o in shop.ORDERS if data.LISTED['Products'][o.product][2] == c))
                    for _, _, c, _ in shop.PRODUCTS}
        self.assertIsInstance(got['shown|category'], list, got['shown|category'])
        self.assertEqual(set(got['shown|category']), expected)

    def test_selected_column_in_an_iterator_preserves_the_selected_total(self):
        categories = ['Bikes', 'Gear']
        formula = 'SUMX(VALUES(Products[Category]), CALCULATE([Revenue], ALLSELECTED(Products[Category])))'
        got = shop.Answers().answers({'sales': (formula,None)}, {'picked': (None, [('Products','Category','in',categories)])})
        wanted = shop.total(o for o in shop.ORDERS if data.LISTED['Products'][o.product][2] in categories)
        self.assertEqual(got['sales|picked'], [(len(categories) * wanted,)])

    def test_rank_transition_projects_the_other_product_slicer(self):
        picked = [('Products', 'Category', 'in', ['Bikes','Gear']),
                  ('Products', 'Product Name', 'in', ['Road Bike','Helmet','Pump'])]
        formula = 'RANKX(ALL(Products[Category]),[Revenue],,ASC,DENSE)'
        rows = shop.Answers().answers({'rank': (formula, None)}, {'region': (('Customers', 'Region'), picked)})
        products = {pid: category for pid, name, category, _ in shop.PRODUCTS
                    if category in picked[0][3] and name in picked[1][3]}
        regions = {c[0]: c[2] for c in shop.CUSTOMERS}
        expected = {}
        for region in set(regions.values()):
            orders = [o for o in shop.ORDERS if regions.get(o.customer) == region and o.product in products]
            amounts = {sum(o.amount or 0 for o in orders if products[o.product] == category)
                       for _, _, category, _ in shop.PRODUCTS}
            expected[region] = 1 + sum(v < sum(o.amount or 0 for o in orders) for v in amounts)
        self.assertEqual(dict(rows['rank|region']), expected)

    def test_direct_aggregate_in_an_iterator(self):
        formula = "CALCULATE(MINX(Orders,COUNTROWS(Orders)),'Date'[Year]>=2024)"
        got = shop.Answers().answers({'count': (formula, None)}, {'card': (None, [])})
        dates = {d for d, year, *_ in data.CALENDAR if year >= 2024}
        self.assertEqual(got['count|card'], [(sum(o.date in dates for o in shop.ORDERS),)])

    def test_nonblank_measure_keeps_the_blank_member_across_dimensions(self):
        forms = {'count': ("COALESCE(COUNTROWS(DISTINCT('Date'[Year])), 0)", None)}
        got = shop.Answers().answers(forms, {'by': ([('Products', 'Category'), ('Date', 'Year')], [])})
        years = {d.year for d, *_ in data.CALENDAR}
        self.assertEqual(set(got['count|by']), {(c, y, int(y is not None)) for _,_,c,_ in shop.PRODUCTS for y in years | {None}})

    def test_column_iterator_population_and_blank_member(self):
        forms = {'average': ("AVERAGEX(DISTINCT('Date'[Year Month]),[Revenue])", None),
                 'buyers': ('COUNTROWS(FILTER(VALUES(Orders[Customer ID]), [Revenue] <> -1))', None)}
        fixture = shop.Answers()
        got = fixture.answers(forms, {'category': (('Products', 'Category'), [])})
        for category, value in got['average|category']:
            products = {p[0] for p in shop.PRODUCTS if p[2] == category}
            orders = [o for o in shop.ORDERS if o.product in products]
            months = {}
            for order in orders:
                if order.date in data.LISTED['Date'] and order.amount is not None:
                    month = (order.date.year, order.date.month)
                    months[month] = months.get(month, 0) + order.amount
            self.assertAlmostEqual(value, sum(months.values()) / len(months))
            self.assertEqual(dict(got['buyers|category'])[category], len({o.customer for o in orders}))

    def test_rank_branch_compares_a_missing_subtotal_as_zero(self):
        cond = 'MAX(Orders[Amount]) + COUNTROWS(Orders) > CALCULATE(SUMX(Orders, Orders[Quantity] * Orders[Unit Price]), Orders[Amount] <= 8)'
        formula = f'IF({cond}, RANKX(ALLSELECTED(Products[Category]), [Revenue], , ASC, SKIP), 0)'
        got = shop.Answers().answers({'rank': (formula, None)}, {'category': (('Products','Category'), [])})
        by = {c: [o for o in shop.ORDERS if data.LISTED['Products'][o.product][2] == c] for _,_,c,_ in shop.PRODUCTS}
        values = {k: shop.total(orders) for k, orders in by.items()}
        wanted = {}
        for k, orders in by.items():
            threshold = sum(o.quantity * o.price for o in orders if (o.amount or 0) <= 8)
            high = max(o.amount for o in orders if o.amount is not None) + len(orders)
            wanted[k] = 1 + sum(v < values[k] for v in values.values()) if high > threshold else 0
        self.assertEqual(dict(got['rank|category']), wanted)

    def test_nonblank_conditional_keeps_groups_without_sales(self):
        forms = {'conditional': ('IF(COUNTROWS(Orders) > 25,COUNTROWS(Orders),0)', None)}
        got = shop.Answers().answers(forms, {'status': (('Orders','Status'), [('Customers','Region','in',['North'])])})
        self.assertEqual(dict(got['conditional|status']), dict.fromkeys({o.status for o in shop.ORDERS}, 0))

    def test_replaced_status_with_a_date_bound_keeps_each_status_or_refuses(self):
        dax = ("VAR lastDay = MAX('Date'[Date]) RETURN CALCULATE([Revenue],"
               "FILTER(ALL('Date'),'Date'[Date] <= lastDay),Orders[Status]=\"Paid\")")
        regions = ['North', 'West']
        tile = (('Orders', 'Status'), [('Customers', 'Region', 'in', regions)])
        got = shop.Answers().answers({'sales': (dax, None)}, {'status': tile})['sales|status']
        if isinstance(got, str):
            self.assertIn('filter', got.lower())
            self.assertFalse(got.startswith('FAILS:'), got)
            return
        customers = {row[0] for row in shop.CUSTOMERS if row[2] in regions}
        wanted = shop.total(o for o in shop.ORDERS if o.customer in customers and o.status == 'Paid')
        self.assertEqual(dict(got), {o.status: wanted for o in shop.ORDERS})

    def test_replacing_the_group_filter_keeps_empty_groups(self):
        page = [('Customers', 'Region', 'in', ['North', 'West'])]
        picked = {c[0] for c in shop.CUSTOMERS if c[2] in page[0][3]}
        answer = len({o.customer for o in shop.ORDERS if o.customer in picked and o.status != 'Paid'})
        rows = shop.Answers().answers({'buyers': ('CALCULATE(DISTINCTCOUNT(Orders[Customer ID]), Orders[Status] <> "Paid")', None)},
                                      {'status': (('Orders', 'Status'), page)})
        self.assertEqual(dict(rows['buyers|status']), dict.fromkeys({o.status for o in shop.ORDERS}, answer))

    def test_two_relationship_roles_in_one_product(self):
        formula = "VAR ordered = COUNTROWS(Orders) RETURN ordered * CALCULATE(COUNTROWS(Orders), USERELATIONSHIP(Orders[Ship Date], 'Date'[Date]))"
        got = shop.Answers().answers({'product': (formula, None)}, {'year': (('Date','Year'), [])})
        known = data.LISTED['Date']
        years = lambda dates: [d.year if d in known else None for d in dates]
        ordered, shipped = years(o.date for o in shop.ORDERS), years(o.ship for o in shop.ORDERS)
        self.assertEqual(dict(got['product|year']), {y: ordered.count(y)*shipped.count(y) for y in set(ordered) & set(shipped)})

    def test_relationship_change_reads_a_scalar_variable_at_definition(self):
        formula = "VAR n = COUNTROWS(Orders) RETURN CALCULATE(n, USERELATIONSHIP(Orders[Ship Date], 'Date'[Date]))"
        rows = shop.Answers().answers({'orders': (formula, None)}, {'year': (('Date', 'Year'), [])})
        known = {r[0] for r in data.CALENDAR}
        years = [o.date.year if o.date in known else None for o in shop.ORDERS]
        self.assertEqual(dict(rows['orders|year']), {y: years.count(y) for y in set(years)})

    def test_lookup_reads_the_search_value_in_the_outer_context(self):
        forms = {'name': ('LOOKUPVALUE(Products[Product Name], Products[Product ID], 1)', None),
                 'several': ('LOOKUPVALUE(Products[Unit Cost], Products[Category], "Bikes", -1)', None)}
        with patch.object(FormulaCompiler, 'compile_unit', in_context):
            rows = shop.Answers().answers(forms, {'category': (('Products', 'Category'), [])})
        categories = {p[2] for p in shop.PRODUCTS}
        name = next(p[1] for p in shop.PRODUCTS if p[0] == 1)
        costs = {p[3] for p in shop.PRODUCTS if p[2] == 'Bikes'}
        self.assertIsInstance(rows['name|category'], list, rows['name|category'])
        self.assertEqual(dict(rows['name|category']), dict.fromkeys(categories, name))
        self.assertEqual(dict(rows['several|category']), dict.fromkeys(categories, costs.pop() if len(costs) == 1 else -1))

    def test_selected_boolean_separates_false_and_blank(self):
        make = data._model
        def model(formulas, kind):
            info = make(formulas, kind)
            orders = next(t for t in info['model']['tables'] if t['name'] == 'Orders')
            orders['columns'].append(dict(name='Many', type='calculated', dataType='boolean', expression='Orders[Quantity] > 1'))
            return info
        forms = {'choice': ('SELECTEDVALUE(Orders[Many],TRUE())', None)}
        with patch.object(data, '_model', model), patch.object(FormulaCompiler, 'compile_unit', in_context):
            got = shop.Answers().answers(forms, {'quantity': (('Orders','Quantity'), [])})
        self.assertIsInstance(got['choice|quantity'], list, got['choice|quantity'])
        self.assertEqual(dict(got['choice|quantity']), {o.quantity: o.quantity > 1 for o in shop.ORDERS})

    def test_boolean_slicer_reads_a_boolean_column(self):
        import duckdb
        import test_dax_compiler_gaps as setup

        setup.DaxCompilerGapsTest.setUpClass()
        unit = dict(unit_id='card', warehouse_tables=['items'], group_by=[], join_graph=[],
                    measures=[setup.measure('COUNTROWS(Items)')],
                    filters=[dict(table='items', column='listed', stage='dimension', op='in', value='true')])
        result = setup.bicompile.compile_unit(unit, setup.RULES, 'duckdb', columns={'items': {'listed'}},
                                               table_of={'items': 'items'}, text_key=True,
                                               types={('items', 'listed'): 'boolean'})
        with duckdb.connect() as db:
            db.execute('CREATE TABLE items AS SELECT unnest([TRUE, FALSE, NULL, TRUE]) AS listed')
            self.assertEqual(db.execute(result.sql).fetchall(), [(2,)])

    def test_native_query_keeps_quoted_column_case(self):
        import sqlglot
        import test_dax_compiler_gaps as setup
        from metrics_agent.plugs.readers.bicompile.context import compile_in_context

        setup.DaxCompilerGapsTest.setUpClass()
        column = dict(name='Price', source_column='ListedPrice', data_type='double')
        measure = dict(name='total', formula='SUM(Items[Price])', formula_language='dax')
        query = 'SELECT 1 AS "ListedPrice"'
        facts = dict(tables=[dict(name='items', columns=[column], logical_name='Items',
                                  source_lineage=dict(native_sql=query, native_columns=[dict(name='Price',column='ListedPrice')]))],
                     measures=[measure], relationships=[])
        unit = dict(unit_id='card', warehouse_tables=['items'], measures=[measure], group_by=[])
        for dialect in ('snowflake', 'postgres', 'duckdb', 'bigquery', 'databricks'):
            with self.subTest(dialect=dialect):
                facts["tables"][0]["source_lineage"]["native_sql"] = query.replace('"', "`") if dialect in ("bigquery", "databricks") else query
                model = FormulaCompiler().prepare(facts)
                result = compile_in_context(unit, model, setup.RULES, dialect)
                self.assertEqual(result.coverage, 'translated', result.reason)
                statement = sqlglot.parse_one(result.sql, read=dialect)
                price = next(c for c in statement.find_all(sqlglot.exp.Column) if c.name == 'ListedPrice')
                self.assertTrue(price.this.args['quoted'])

    def test_cumulative_count_over_renamed_query_columns(self):
        fixture = shop.Answers()
        fixture.kind = 'flat queries labelled'
        formula = """VAR picked = ADDCOLUMNS(ALLSELECTED(Orders[Customer ID]), "v", [Net])
            VAR overall = SUMX(picked, [v]) RETURN COALESCE(COUNTROWS(FILTER(picked,
            VAR cutoff = [v] VAR through = SUMX(FILTER(picked, [v] >= cutoff), [v])
            RETURN through * 10 <= overall * 8)), 0)"""
        fixture.helpers = {'Net': ('SUM(Orders[Amount])', None)}
        rows = fixture.answers({'share': (formula, None)}, {'card': (None, [])})
        values = [sum(s.amount or 0 for s in flat.SALES if s.customer == c) for c in {s.customer for s in flat.SALES}]
        wanted = sum(sum(v for v in values if v >= x) * 10 <= sum(values) * 8 for x in values)
        self.assertEqual(rows['share|card'], [(wanted,)])

    def test_seeded_formulas_against_the_shop_rows(self):
        writer = hand.Writer(11)
        nodes = {f'value{i}': writer.pattern() if i % 2 else writer.number(2) for i in range(60)}
        formulas = {k: (v.dax, None) for k, v in nodes.items()}
        fixture = shop.Answers()
        fixture.helpers = {k: (v.dax, None) for k, v in hand.MEASURES.items()}
        page = [(hand.REGION, 'in', ['North', 'West'])]
        for route in (nullcontext(), patch.object(FormulaCompiler, 'compile_unit', in_context)):
            with route:
                rows = fixture.answers(formulas, {'region': (hand.CATEGORY, [(t, c, op, v) for (t, c), op, v in page])})
            for name, node in nodes.items():
                with self.subTest(formula=node.dax):
                    got = rows[name + '|region']
                    if isinstance(got, str):
                        self.assertFalse(got.startswith('FAILS:'), got)
                        continue
                    try:
                        wanted = hand.visual(node, [hand.CATEGORY], page)
                    except hand.Unsure:
                        continue
                    have = {(hand.key(k),): v for k, v in got if v is not None}
                    self.assertEqual(have.keys(), wanted.keys())
                    for key in have:
                        self.assertAlmostEqual(float(have[key]), float(wanted[key]), places=6)

    def test_allselected_restores_only_a_directly_selected_group_column(self):
        forms = {'names': ('COUNTROWS(ALLSELECTED(Products[Product Name]))', None)}
        tile = ([('Products','Category'), ('Products','Product Name')], [('Products','Category','in',['Gear'])])
        with patch.object(FormulaCompiler, 'compile_unit', in_context):
            got = shop.Answers().answers(forms, {'products': tile})
        names = {p[1] for p in shop.PRODUCTS}
        self.assertEqual(set(got['names|products']), {(c,n,len(names)) for _, n,c,_ in shop.PRODUCTS if c == 'Gear'})

    def test_allselected_with_a_selection_across_a_two_way_relationship(self):
        for target in ("Customers", "Customers[Customer ID]"):
            f = f'CALCULATE(COUNTROWS(ALLSELECTED({target})),CROSSFILTER(Orders[Customer ID],Customers[Customer ID],BOTH))'
            with patch.object(FormulaCompiler, 'compile_unit', in_context):
                got = shop.Answers().answers({'size': (f, None)}, {'paid': (None, [('Orders','Status','in',['Paid'])])})
            self.assertIn("filters in both directions", got['size|paid'])

    def test_selected_table_and_table_variable_keep_page_filters(self):
        forms = {'selected': ('COUNTROWS(ALLSELECTED(Products))', None),
                 'variable': ('VAR picked = Products RETURN CALCULATE(COUNTROWS(picked), REMOVEFILTERS(Products))', None),
                 'empty': ('ISEMPTY(Products)', None)}
        with patch.object(FormulaCompiler, 'compile_unit', in_context):
            answers = shop.Answers().answers(forms, {'tools': (None, [('Products', 'Category', 'in', ['Tools'])])})
        members = [p for p in shop.PRODUCTS if p[2] == 'Tools']
        self.assertEqual(answers, {'selected|tools': [(len(members),)], 'variable|tools': [(len(members),)],
                                   'empty|tools': [(not members,)]})

    def test_date_offsets_keep_the_integer_type_of_a_variable(self):
        formula = "VAR days = DATEDIFF(DATE(2024,2,1),DATE(2024,2,3),DAY) + 1 RETURN DAY(DATE(2024,2,10) - days)"
        with patch.object(FormulaCompiler, 'compile_unit', in_context):
            got = shop.Answers().answers({'day': (formula,None)}, {'card': (None,[])})
        self.assertEqual(got['day|card'], [(7,)])

    def test_unreadable_measure_is_a_refusal(self):
        fixture = shop.Answers()
        forms = {'broken': ('SUM(Orders[Amount]) + $', None)}
        for route in (nullcontext(), patch.object(FormulaCompiler, 'compile_unit', in_context)):
            with route:
                found = fixture.answers(forms, {'card': (None, [])})
            self.assertIn('unreadable', found['broken|card'])

    def test_date_constructor_in_a_table_expression(self):
        f = """COUNTROWS(DATESBETWEEN('Date'[Date], dt"2024-02-28", dt"2024-03-01"))"""
        with patch.object(FormulaCompiler, 'compile_unit', in_context):
            got = shop.Answers().answers({'days': (f, None)}, {'card': (None, [])})
        self.assertEqual(got['days|card'], [(3,)])

    def test_date_transition_and_keepfilters(self):
        forms = {'every day': ("SUMX(ALL('Date'[Date]),[Revenue])", None),
                 'intersection': ("CALCULATE([Revenue], KEEPFILTERS('Date'[Date] >= DATE(2024,1,1)))", None)}
        with patch.object(FormulaCompiler, 'compile_unit', in_context):
            got = shop.Answers().answers(forms, {'year': (None, [shop.PAGE_2024])})
        self.assertEqual(got['every day|year'], [(shop.total(shop.ORDERS),)])
        self.assertEqual(got['intersection|year'], [(shop.total(o for o in shop.ORDERS if o.date and o.date.year == 2024),)])

    def test_scalar_rules_inside_a_context_expression(self):
        from decimal import Decimal

        forms = {'log': ('LOG10(100)', 2), 'natural': ('LN(1)', 0), 'base': ('LOG(8,2)', 3),
                 'digits': ('TRUNC(-7.89,1)', Decimal('-7.8')), 'found': ('CONTAINSSTRING("Road bike","BIKE")', True),
                 'fallback': ('IFERROR(1/0,7)', 7), 'error': ('ISERROR(1/0)', True)}
        with patch.object(FormulaCompiler, 'compile_unit', in_context):
            rows = shop.Answers().answers(forms, {'card': (None, [])})
        for name, (_, value) in forms.items():
            with self.subTest(name):
                self.assertEqual(rows[name+'|card'], [(value,)])

    def test_number_text_and_time_functions(self):
        forms = {'ceil': ('CEILING(17,5)', 20), 'floor': ('FLOOR(17,5)', 15),
                 'spaces': ('TRIM("  tall   green  ")', 'tall green'),
                 'case': ('SUBSTITUTE("aAa","a","xy")', 'xyAxy'),
                 'minutes': ('MINUTE(TIME(1,70,20))', 10), 'hours': ('HOUR(TIME(25,70,20))', 2)}
        with patch.object(FormulaCompiler, 'compile_unit', in_context):
            rows = shop.Answers().answers(forms, {'card': (None, [])})
        self.assertEqual(rows, {name+'|card': [(v,)] for name, (_, v) in forms.items()})

    def test_boolean_operands_of_numeric_functions(self):
        forms = {'signed': ('-TRUE()', -1), 'absolute': ('ABS(FALSE())', 0),
                 'ratio': ('DIVIDE(TRUE(),TRUE())', 1), 'root': ('SQRT(TRUE())', 1)}
        for route in (nullcontext(), patch.object(FormulaCompiler, 'compile_unit', in_context)):
            with route:
                rows = shop.Answers().answers(forms, {'card': (None, [])})
            for name, (_, value) in forms.items():
                with self.subTest(name):
                    self.assertEqual(rows[name+'|card'], [(value,)])

    def test_numeric_filter_flag(self):
        rows = shop.Answers().answers({'flag': ('INT(ISFILTERED(Customers[Region]))', None)},
                                      {'card': (None, []), 'page': (None, [('Customers', 'Region', 'in', ['North'])])})
        self.assertEqual(rows, {'flag|card': [(0,)], 'flag|page': [(1,)]})

    def test_iterator_reads_only_its_expression_columns(self):
        make = data._model

        def model(formulas, kind):
            info = make(formulas, kind)
            orders = next(t for t in info['model']['tables'] if t['name'] == 'Orders')
            orders['columns'].append(dict(name='Area', type='calculated', dataType='string',
                                          expression='RELATED(Customers[Region])'))
            return info

        formulas = {'total': ('CONVERT(SUMX(Orders, Orders[Quantity] * Orders[Amount]), DOUBLE)', None)}
        with patch.object(data, '_model', model), patch.object(FormulaCompiler, 'compile_unit', in_context):
            rows = shop.Answers().answers(formulas, {'card': (None, [])})
        self.assertEqual(rows['total|card'], [(shop.total(shop.ORDERS, lambda o: o.amount and o.amount * o.quantity),)])

    def test_unused_many_to_many_relationship(self):
        make = data._model

        def model(formulas, kind):
            info = make(formulas, kind)
            info['model']['relationships'].append(dict(name='regions', fromTable='Products', fromColumn='Category',
                                                       toTable='Customers', toColumn='Region', toCardinality='many'))
            return info

        with patch.object(data, '_model', model), patch.object(FormulaCompiler, 'compile_unit', in_context):
            rows = shop.Answers().answers({'gross': ('Orders[Revenue]', None)}, {'card': (None, [])})
        self.assertEqual(rows['gross|card'], [(shop.total(shop.ORDERS),)])

    def test_text_calculation_on_a_source_column(self):
        make = data._model
        def model(formulas, kind):
            info = make(formulas, kind)
            table = next(t for t in info['model']['tables'] if t['name'] == 'Orders')
            table['columns'].append(dict(name='Initial', type='calculated', dataType='string',
                                         expression='UPPER(LEFT(Orders[Status],1))'))
            return info
        with patch.object(data, '_model', model), patch.object(FormulaCompiler, 'compile_unit', in_context):
            rows = shop.Answers().answers({'count': ('DISTINCTCOUNT(Orders[Initial])', None)}, {'card': (None, [])})
        self.assertEqual(rows['count|card'], [(len({o.status[:1].upper() if o.status else None for o in shop.ORDERS}),)])

    def test_plain_calculated_column(self):
        make = data._model

        def model(formulas, kind):
            info = make(formulas, kind)
            orders = next(t for t in info['model']['tables'] if t['name'] == 'Orders')
            orders['columns'].append(dict(name='Doubled', type='calculated', dataType='double',
                                          expression='Orders[Amount] * 2'))
            orders['columns'].append(dict(name='Listed cost', type='calculated', dataType='double',
                                          expression='Orders[Quantity] * RELATED(Products[Unit Cost])'))
            return info

        with patch.object(data, '_model', model), patch.object(FormulaCompiler, 'compile_unit', in_context):
            fixture = shop.Answers()
            fixture.kind = 'labelled queries'
            cost = fixture.answers({'cost': ('SUM(Orders[Listed cost])', None)}, {'card': (None, [])})
            rows = shop.Answers().answers({'gross': ('SUM(Orders[Doubled])', None)}, {'card': (None, [])})
        self.assertEqual(cost['cost|card'], [(sum(o.quantity * data.LISTED['Products'][o.product][3] for o in shop.ORDERS),)])
        self.assertEqual(rows['gross|card'], [(shop.total(shop.ORDERS) * 2,)])

    def test_removing_a_slicer_projects_the_existing_combinations(self):
        categories = ['Bikes', 'Gear']
        names = ['Road Bike', 'Pump']
        page = [('Products', 'Category', 'in', categories), ('Products', 'Product Name', 'in', names)]
        kept = {category for _, name, category, _ in shop.PRODUCTS if name in names and category in categories}
        products = {pid for pid, _, category, _ in shop.PRODUCTS if category in kept}
        formula = 'CALCULATE([Revenue], REMOVEFILTERS(Products[Product Name]))'
        with patch.object(FormulaCompiler, 'compile_unit', in_context):
            rows = shop.Answers().answers({'picked': (formula, None)}, {'card': (None, page)})
        self.assertEqual(rows['picked|card'], [(shop.total(o for o in shop.ORDERS if o.product in products),)])

    def test_calculate_in_an_iterator_keeps_the_expanded_row(self):
        forms = {'largest': ('MAXX(Orders, CALCULATE([Revenue], Products[Category] = "Gear"))', None)}
        got = shop.Answers().answers(forms, {'category': (('Products','Category'), [])})
        picked = [o.amount for o in shop.ORDERS if data.LISTED['Products'][o.product][2] == 'Gear' and o.amount is not None]
        self.assertEqual({k: v for k, v in got['largest|category'] if v is not None}, {'Gear': max(picked)})

    def test_iterator_and_context_transition(self):
        formulas = {'direct': ('SUMX(VALUES(Orders[Status]), SUM(Orders[Amount]))', None),
                    'transition': ('SUMX(VALUES(Orders[Status]), [Revenue])', None)}
        expected = shop.revenue(shop.Context())
        for kind in ('tables', 'queries'):
            fixture = shop.Answers()
            fixture.kind = kind
            with self.subTest(kind), patch.object(FormulaCompiler, 'compile_unit', in_context):
                rows = fixture.answers(formulas, {'card': (None, [])})
                self.assertEqual(rows['direct|card'], [(len({o.status for o in shop.ORDERS}) * expected,)])
                self.assertEqual(rows['transition|card'], [(expected,)])

    def test_table_variables_keep_their_definition_context(self):
        f = "VAR chosen = FILTER(VALUES(Orders[Status]), NOT ISBLANK(Orders[Status])) RETURN COUNTROWS(chosen)"
        with patch.object(FormulaCompiler, 'compile_unit', in_context):
            rows = shop.Answers().answers({'states': (f, None)}, {'card': (None, [])})
        self.assertEqual(rows['states|card'], [(len({o.status for o in shop.ORDERS if o.status is not None}),)])

    def test_topn_counts_duplicate_rows_at_the_cutoff(self):
        source = 'UNION(VALUES(Orders[Quantity]), VALUES(Orders[Quantity]))'
        forms = {'ties': (f'COUNTROWS(TOPN(3,{source},Orders[Quantity],ASC))', None)}
        values = sorted([o for o in {r.quantity for r in shop.ORDERS} for _ in range(2)])
        with patch.object(FormulaCompiler, 'compile_unit', in_context):
            got = shop.Answers().answers(forms, {'card': (None, [])})
        self.assertEqual(got['ties|card'], [(sum(v <= values[2] for v in values),)])

    def test_topn_keeps_every_tie(self):
        formula = "COUNTROWS(TOPN(2,VALUES(Orders[Status]),1,DESC))"
        with patch.object(FormulaCompiler, 'compile_unit', in_context):
            rows = shop.Answers().answers({'ties': (formula, None)}, {'card': (None, [])})
        self.assertEqual(rows['ties|card'], [(len({o.status for o in shop.ORDERS}),)])

    def test_intersection_uses_the_first_tables_lineage(self):
        measure = ('COUNTROWS(INTERSECT(VALUES(Orders[Customer ID]),VALUES(Customers[Customer ID])))', None)
        orders = {o.customer for o in shop.ORDERS}
        customers = {c[0] for c in shop.CUSTOMERS} | {None}
        with patch.object(FormulaCompiler, 'compile_unit', in_context):
            rows = shop.Answers().answers({'common': measure}, {'card': (None, [])})
        self.assertEqual(rows['common|card'], [(len(orders & customers),)])

    def test_inactive_relationship(self):
        formula = "CALCULATE([Revenue],USERELATIONSHIP(Orders[Ship Date],'Date'[Date]))"
        with patch.object(FormulaCompiler, 'compile_unit', in_context):
            rows = shop.Answers().answers({'shipped': (formula, None)}, {'year': (None, [shop.PAGE_2024])})
        self.assertEqual(rows['shipped|year'], [(shop.total(o for o in shop.ORDERS if o.ship and o.ship.year == 2024),)])

    def test_disconnected_slicer_is_visible_to_each_reader(self):
        fixture = shop.Answers()
        fixture.kind = 'queries labelled'
        selected = [s for s in flat.SALES if s.status == 'Open']
        expected = {'selected': 'Open', 'one': True, 'filtered': True, 'cross': True,
                    'rows': len(selected), 'members': len({s.customer for s in selected}),
                    'largest': max(s.customer for s in selected), 'fact': shop.revenue(shop.Context())}
        formulas = {'selected': "SELECTEDVALUE('Last Plan'[Status])", 'one': "HASONEVALUE('Last Plan'[Status])",
                    'filtered': "ISFILTERED('Last Plan'[Status])", 'cross': "ISCROSSFILTERED('Last Plan'[Customer ID])",
                    'rows': "COUNTROWS('Last Plan')", 'members': "COUNTROWS(VALUES('Last Plan'[Customer ID]))",
                    'largest': "MAX('Last Plan'[Customer ID])", 'fact': '[Revenue]'}
        with patch.object(FormulaCompiler, 'compile_unit', in_context):
            rows = fixture.answers({k: (v, None) for k, v in formulas.items()},
                                   {'pick': (None, [('Last Plan', 'Status', 'in', ['Open'])])})
        for name, answer in expected.items():
            with self.subTest(name):
                self.assertEqual(rows[name+'|pick'], [(answer,)])

    def test_translated_formulas_match_the_written_filter_context(self):
        ordinary = {**shop.RUNNING_TOTALS, **shop.PERIODS, **shop.PEOPLE, **shop.DAYS, **shop.FILTERS, **shop.VALUES}
        with patch.object(FormulaCompiler, 'compile_unit', in_context):
            for fixture, formulas in ((shop.Answers(), ordinary), (flat.FlatTable(), flat.ALL)):
                answers = fixture.answers(formulas)
                for name, (_, answer) in formulas.items():
                    for tile in fixture.tiles:
                        with self.subTest(name=name, tile=tile, kind=fixture.kind):
                            result = answers[f'{name}|{tile}']
                            if isinstance(result, str):
                                self.assertFalse(result.startswith('FAILS:'), result)
                                continue
                            expected = fixture.expected(answer, tile)
                            got = {r[0] if len(r) > 1 else None: r[-1] for r in result if r[-1] is not None}
                            self.assertEqual(got.keys(), {k for k, v in expected.items() if v is not None})
                            for key, value in got.items():
                                self.assertAlmostEqual(value, expected[key], places=6)
