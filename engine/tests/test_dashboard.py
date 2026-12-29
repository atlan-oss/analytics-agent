"""A whole dashboard, read as the engine reads it, offline: every tile becomes a query, and each query gives the number
worked out here without SQL."""
from collections import defaultdict
from contextlib import closing
import csv
from datetime import date
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import zipfile

import duckdb
import plain_pytest  # noqa: F401  this copy's engine, or a skip where its packages are missing
from packages import environment
from power_bi_project import compares, is_in, limit, measure, project, table_of, there, top, visual

FIXTURES = Path(__file__).resolve().parent / 'fixtures'


def template(target):
    """A .pbit is a zip. The fixture holds its parts, so that a change to it can be read."""
    parts = FIXTURES / 'powerbi/site-performance.pbit.parts'
    with zipfile.ZipFile(target, 'w') as archive:
        for part in sorted(parts.rglob('*')):
            if part.is_file():
                archive.write(part, part.relative_to(parts).as_posix())
    return target


def rows(name):
    with (FIXTURES / f'powerbi/{name}.csv').open(encoding='utf-8', newline='') as handle:
        return [{key: float(value) if value.replace('.', '', 1).isdigit() else value or None for key, value in row.items()}
                for row in csv.DictReader(handle)]


def database(schema, tables):
    con = sqlite3.connect(':memory:')
    con.execute(f"ATTACH ':memory:' AS {schema}")
    for name, found in tables.items():
        columns = list(found[0])
        con.execute(f'CREATE TABLE {schema}.{name} ({", ".join(columns)})')
        con.executemany(f'INSERT INTO {schema}.{name} VALUES ({", ".join("?" * len(columns))})',
                        [tuple(row[column] for column in columns) for row in found])
    return con


def drill_visual(measure, title):
    table, name = measure
    field = {'Measure': {'Expression': {'SourceRef': {'Entity': table}}, 'Property': name}}
    return {'name': title.replace(' ', '-'), 'visual': {
        'visualType': 'card', 'query': {'queryState': {'Values': {'projections': [{'field': field, 'queryRef': f'{table}.{name}'}]}}},
        'visualContainerObjects': {'title': [{'properties': {'text': {'expr': {'Literal': {'Value': f"'{title}'"}}}}}]}}}


def drill_report(target):
    """A page with a number, and a page that Power BI opens for one crew member at a time, with the same number."""
    crew = {'Column': {'Expression': {'SourceRef': {'Entity': 'WORK_COST'}}, 'Property': 'crew_name'}}
    pages = {'overview': {'name': 'overview', 'displayName': 'Overview'}, 'member': {
        'name': 'member', 'displayName': 'One crew member',
        'filterConfig': {'filters': [{'name': 'picked', 'field': crew, 'type': 'Categorical', 'howCreated': 'Drillthrough'}]},
        'pageBinding': {'name': 'pod', 'type': 'Drillthrough', 'parameters': [{'name': 'who', 'boundFilter': 'picked', 'fieldExpr': crew}]}}}
    shows = {'overview': drill_visual(('WORK_COST', 'Rework Cost'), 'Rework cost'), 'member': drill_visual(('WORK_COST', 'Rework Cost'), 'Their rework cost')}
    with zipfile.ZipFile(target, 'w') as archive:
        archive.write(FIXTURES / 'powerbi/site-performance.pbit.parts/DataModelSchema', 'DataModelSchema')
        archive.writestr('Report/definition/report.json', '{}')
        archive.writestr('Report/definition/pages/pages.json', json.dumps({'pageOrder': list(pages)}))
        for name, page in pages.items():
            archive.writestr(f'Report/definition/pages/{name}/page.json', json.dumps(page))
            archive.writestr(f'Report/definition/pages/{name}/visuals/v1/visual.json', json.dumps(shows[name]))
    return target


class Dashboards(unittest.TestCase):
    maxDiff = None

    def tiles(self, dashboard, vendor):
        """Read one dashboard: each tile's title and its SQL."""
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder).resolve()
            got = self.read(folder / 'run', dashboard(folder), vendor)
            report = json.loads((folder / 'run/a3_compile_report.json').read_text(encoding='utf-8'))
            self.assertEqual((report['partial'], report['gaps']), (0, []))
            # The numbers are also asked without their breakdown. Those are number::1 and so on, and are not tiles.
            self.assertEqual({tile['grade'] for tile in report['quality']['widgets'] if '::number::' not in tile['unit_id']}, {'exact'})
            self.assertEqual([tile['title'] for tile in got['tiles'] if 'sql' not in tile], [])
            return {tile['title']: tile['sql'] for tile in got['tiles']}

    def read(self, folder, source, vendor='powerbi', dialect='sqlite'):
        from metrics_agent.dashboard import translate

        return translate({'path': str(source), 'tool': vendor, 'dialect': dialect, 'folder': str(folder)})

    def test_cli_returns_the_read_reply(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            request = folder / 'request.json'
            request.write_text(json.dumps({'path': str(FIXTURES / 'powerbi/Sales.rdl'), 'tool': 'powerbi',
                                           'dialect': 'sqlite', 'folder': str(folder / 'run')}), encoding='utf-8')
            done = subprocess.run([sys.executable, '-m', 'metrics_agent.dashboard', str(request)],
                                  capture_output=True, text=True, check=True, env=environment())
            self.assertEqual('', done.stderr)
            read = json.loads(done.stdout)['read']
            sale, = read['numbers']
            self.assertIn("status = 'Paid'", sale['sql'])

    def test_drillthrough_without_a_member_is_held(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            got = self.read(folder / 'run', drill_report(folder / 'crew.pbit'))
        self.assertEqual([[], [{'column': 'crew_name', 'table': 'WORK_COST', 'op': 'one'}]],
                         [n['filters'] for n in got['numbers'][:2]])
        for tile in got['tiles'][:2]:
            if tile['page'] == 'One crew member':
                self.assertEqual('Its SQL leaves out a filter its tile always applies, on crew_name', tile['why'])
            else:
                self.assertIn('sql', tile)

    def test_qualified_dax_measure_and_quoted_text(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = project(folder / 'shop', [visual('Per order'), visual('Said')],
                             {'region': 'string', 'amount': 'double'},
                             {'Revenue': 'SUM(Orders[amount])', 'Orders': 'COUNTROWS(Orders)',
                              'Per order': "DIVIDE('Orders'[Revenue], Orders[Orders])", 'Said': '"Orders[Revenue]"'})
            got = {n['name']: n for n in self.read(folder / 'run', source)['numbers']}
        self.assertEqual('"Orders[Revenue]"', got['Said']['formula'])
        self.assertEqual('DIVIDE([Revenue], [Orders])', got['Per order']['formula'])
        self.assertRegex(got['Per order']['sql'], r'(?is)sum\(t\.amount\).*/.*count\(\*\)')

    def test_disconnected_filter_is_not_part_of_the_number(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            choice = limit('month', is_in('month', "'May'"), table='Dates')
            source = project(folder / 'shop', [visual('Revenue', filters=[choice]), visual('Revenue', 'region')],
                             {'region': 'string', 'amount': 'double', 'order_date': 'dateTime'},
                             {'Revenue': 'SUM(Orders[amount])'}, dates={'date': 'dateTime', 'month': 'string'},
                             typed=False, linked=False)
            got = self.read(folder / 'run', source)
        number, = got['numbers']
        self.assertEqual([], number['filters'])
        self.assertEqual([[number['id']], [number['id']]], [t['numbers'] for t in got['tiles']])

    def test_top_n_and_sql_comments_do_not_change_the_total(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            typed = """-- order totals; don't edit
SELECT o.region AS "Region", -- shipping region
       o.amount AS amount /* amount paid */
FROM site.orders o"""
            source = project(folder / 'shop', [visual('Revenue', 'Region', [top(2, 'Region', 'Revenue')])],
                             {'Region': 'string', 'amount': 'double'}, {'Revenue': 'SUM(Orders[amount])'}, typed=typed)
            got = self.read(folder / 'run', source)
        number, = got['numbers']
        tile, = got['tiles']
        self.assertTrue(tile['some_parts'])
        self.assertEqual([], number['filters'])
        self.assertNotIn('--', number['sql'])
        with closing(database('site', {'orders': [
                {'region': 'N', 'amount': 5}, {'region': 'S', 'amount': 3},
                {'region': 'W', 'amount': 1}, {'region': 'W', 'amount': 1}]})) as con:
            self.assertEqual((10,), con.execute(number['sql']).fetchone())

    def test_tableau_keeps_off_sheet_numbers_and_date_choices(self):
        with tempfile.TemporaryDirectory() as directory:
            got = self.read(Path(directory), FIXTURES / 'tableau/box-office-pulse.twb', 'tableau')
        on_tiles = {ident for tile in got['tiles'] for ident in tile['numbers']}
        self.assertEqual({'Total Fees', 'Avg Ticket Price', 'Tickets per Order'},
                         {n['name'] for n in got['numbers'] if n['id'] not in on_tiles})
        self.assertEqual(['Tickets per Order'], [n['name'] for n in got['numbers'] if 'why' in n])
        sales = next(n for n in got['numbers'] if n['name'] == 'Gross Sales')
        self.assertEqual(['t.event_date', 't.order_date', 't.order_ts'], sales['dates'])

    def test_chart_calculations_keep_their_breakdown_and_own_total(self):
        running = 'CALCULATE([Revenue], FILTER(ALLSELECTED(Dates[date]), Dates[date] <= MAX(Dates[date])))'
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = project(folder / 'shop', [
                visual(['Revenue', 'Running'], 'month', table='Dates'), visual('Rank', 'month', table='Dates'),
                visual('Paid', 'region'), visual('Revenue', 'region'), visual('To date'),
                visual('To date', 'month', table='Dates')],
                {'region': 'string', 'status': 'string', 'amount': 'double', 'order_date': 'dateTime'},
                {'Revenue': 'SUM(Orders[amount])', 'Running': running, 'To date': running,
                 'Rank': 'RANKX(ALL(Dates[month]), [Revenue])',
                 'Paid': 'CALCULATE([Revenue], ALL(Orders[status]), Orders[status] = "paid")'},
                dates={'date': 'dateTime', 'month': 'string'}, typed=False)
            got = self.read(folder / 'run', source, dialect='snowflake')
        numbers = {n['name']: n for n in got['numbers']}
        self.assertEqual({'Running', 'Rank', 'Paid', 'To date'}, {n for n, v in numbers.items() if v.get('looks_around')})
        self.assertTrue(all('sql' in n for n in numbers.values()))
        for name in ('Running', 'Rank', 'To date'):
            self.assertTrue(any(t['by'] == ['month'] and numbers[name]['id'] in t['values'] for t in got['tiles']))
        self.assertTrue(any(not t['by'] and numbers['To date']['id'] in t['values'] for t in got['tiles']))

    def test_filter_variants_keep_their_meaning_and_refusals(self):
        month = {'And': {'Left': compares('order_date', 2, "datetime'2026-01-01T00:00:00'"),
                         'Right': compares('order_date', 3, "datetime'2026-04-01T00:00:00'")}}
        begins = {'Or': {'Left': is_in('region', "'N'"),
                         'Right': {'StartsWith': {'Left': there('region'), 'Right': {'Literal': {'Value': "'S'"}}}}}}
        over = compares('', 1, '100D', {'Measure': {'Expression': {'SourceRef': {'Source': 'o'}}, 'Property': 'Revenue'}})
        columns = {'region': 'string', 'status': 'string', 'amount': 'double', 'year': 'int64',
                   'is_new': 'boolean', 'order_date': 'dateTime'}
        measures = {'Revenue': {'expression': 'SUM(Orders[amount])', 'description': 'All money we took.'},
                    'Orders': 'COUNTROWS(Orders)', 'Target': '1000000', 'Title': '"Sales overview"', 'Nothing': 'BLANK()'}
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = project(folder / 'shop', [
                visual('Revenue'), visual('Revenue', 'region', [limit('region'), limit('status')]),
                visual('Revenue', filters=[limit('status', {'Not': {'Expression': is_in('status', "'cancelled'")}})]),
                *(visual('Orders', filters=[limit('amount', compares('amount', kind, '60D'))]) for kind in (1, 2, 3, 4)),
                visual('Revenue', filters=[limit('order_date', month)]),
                visual('Revenue', filters=[limit('region', begins)]),
                visual('Revenue', filters=[limit('region', is_in('region', 'null'))]),
                visual('Revenue', filters=[limit('year', is_in('year', '2026L'))]),
                visual('Revenue', filters=[limit('is_new', is_in('is_new', 'true'))]),
                visual('Revenue', 'status', [limit('Revenue', over, measure('Revenue'))]), visual('Target'), visual('Title')],
                columns, measures)
            got = self.read(folder / 'run', source)
        fixed = {n['name'] for n in got['numbers'] if n.get('text')}
        self.assertEqual({'Target', 'Title', 'Nothing'}, fixed)
        refused, = [n for n in got['numbers'] if 'why' in n]
        self.assertEqual(('Revenue', 'region'), (refused['name'], refused['filters'][0]['column']))
        plain, *filtered = [n for n in got['numbers'] if n['name'] == 'Revenue']
        self.assertEqual('All money we took.', plain['meaning'])
        self.assertTrue(all('meaning' not in n and n['filters'] for n in filtered))
        self.assertEqual(4, sum(n['name'] == 'Orders' and 'sql' in n for n in got['numbers']))
        self.assertEqual(1, sum(t.get('some_parts', False) for t in got['tiles']))

    def test_a_reread_uses_the_dashboard_formula_that_is_saved_now(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = project(folder / 'shop', [visual('Revenue')], {'amount': 'double'},
                             {'Revenue': 'SUM(Orders[amount])'})
            before, = self.read(folder / 'run', source)['numbers']
            model = source / 'Shop.SemanticModel/model.bim'
            model.write_text(model.read_text(encoding='utf-8').replace('SUM(Orders[amount])', 'MAX(Orders[amount])'),
                             encoding='utf-8')
            after, = self.read(folder / 'second-run', source)['numbers']
        self.assertEqual(before['id'], after['id'])
        self.assertIn('SUM(', before['sql'])
        self.assertIn('MAX(', after['sql'])

    def test_a_read_leaves_an_occupied_folder_untouched(self):
        from metrics_agent.dashboard.stages import Stopped

        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = FIXTURES / 'powerbi/Sales.rdl'
            foreign, finished = folder / 'foreign', folder / 'finished'
            foreign.mkdir()
            (foreign / '.other-run').write_text('another run', encoding='utf-8')
            self.read(finished, source)
            for run in (foreign, finished):
                before = {p.relative_to(run): p.read_bytes() for p in run.rglob('*') if p.is_file()}
                with self.assertRaisesRegex(Stopped, 'empty'):
                    self.read(run, folder / 'missing.rdl')
                self.assertEqual(before, {p.relative_to(run): p.read_bytes() for p in run.rglob('*') if p.is_file()})

    def test_warehouse_inference_asks_when_sources_disagree(self):
        from metrics_agent.dashboard.stages import Stopped

        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder / 'multiple.twb'
            source.write_text("""<workbook><datasources>
  <datasource name="A">
    <connection class='postgres'><relation type="table" table="[A]"/></connection>
    <column name="[Amount]" datatype="real" role="measure" type="quantitative"/>
    <column name="[Sales]" datatype="real" role="measure" type="quantitative">
      <calculation class="tableau" formula="SUM([Amount])"/>
    </column>
  </datasource>
  <datasource name="B">
    <connection class="federated">
      <named-connections><named-connection name="warehouse"><connection class="snowflake"/></named-connection></named-connections>
      <relation type="table" table="[B]" connection="warehouse"/>
    </connection>
  </datasource>
</datasources></workbook>""", encoding='utf-8')
            with self.assertRaisesRegex(Stopped, r'(?=.*dialect)(?=.*postgres)(?=.*snowflake)'):
                self.read(folder / 'inferred', source, 'tableau', None)
            with patch('metrics_agent.dashboard.reading.warehouse_of', side_effect=AssertionError('dialect supplied')):
                self.assertEqual('tableau', self.read(folder / 'explicit', source, 'tableau')['tool'])

    def test_numbers_keep_filters_on_different_tables_separate(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            tiles = [visual('Sales', filters=[limit('region', is_in('region', "'N'"), table=table)])
                     for table in ('Buyers', 'Sellers', 'Buyers')]
            source = project(folder / 'shop', tiles, {'buyer_id': 'int64', 'seller_id': 'int64', 'amount': 'double'},
                             {'Sales': 'SUM(Orders[amount])'})
            path = source / 'Shop.SemanticModel/model.bim'
            model = json.loads(path.read_text(encoding='utf-8'))
            for table in ('Buyers', 'Sellers'):
                model['model']['tables'].append(table_of(table, {'id': 'int64', 'region': 'string'}, {}, True))
                model['model']['relationships'].append({
                    'name': table, 'fromTable': 'Orders', 'fromColumn': f'{table[:-1].lower()}_id',
                    'toTable': table, 'toColumn': 'id'})
            path.write_text(json.dumps(model), encoding='utf-8')
            got = self.read(folder / 'run', source)
            buyers = [{'id': 1, 'region': 'N'}, {'id': 2, 'region': 'S'}]
            sellers = [{'id': 1, 'region': 'S'}, {'id': 2, 'region': 'N'}]
            orders = [{'buyer_id': 1, 'seller_id': 1, 'amount': 7}, {'buyer_id': 2, 'seller_id': 2, 'amount': 14}]
            with closing(database('site', {'buyers': buyers, 'sellers': sellers, 'orders': orders})) as con:
                selected = [(n['id'], n['name'], n['filters'][0]['table'], con.execute(n['sql']).fetchone()[0])
                            for n in got['numbers']]
            self.assertEqual([('n1', 'Sales', 'Buyers', 7),
                              ('n2', 'Sales', 'Sellers', 14)], selected)
            self.assertEqual([[selected[i][0]] for i in (0, 1, 0)], [t['numbers'] for t in got['tiles']])

    def test_a_chart_with_a_part_for_rows_without_a_match_keeps_its_query(self):
        """The engine writes that part as a second query under the first, so the columns have their names one level down."""
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = project(folder / 'shop', [visual('Target', 'season', table='Dates')], {'order_date': 'dateTime', 'amount': 'double'},
                             {'Target': 'LOOKUPVALUE(Dates[goal], Dates[season], "Summer")'},
                             dates={'date': 'dateTime', 'season': 'string', 'goal': 'double'})
            chart, = self.read(folder / 'run', source, dialect='duckdb')['tiles']
        self.assertIn('sql', chart, chart.get('why'))
        self.assertEqual((['target'], 'season'), (list(chart['values'].values()), chart['part'].strip('"')))
        with closing(duckdb.connect()) as con:
            con.execute("ATTACH ':memory:' AS site")
            con.execute("CREATE TABLE site.orders AS SELECT * FROM (VALUES (DATE '2026-07-01', 5), (DATE '2031-01-01', 9)) t(order_date, amount)")
            con.execute("CREATE TABLE site.dates AS SELECT * FROM (VALUES (DATE '2026-07-01', 'Summer', 70), (DATE '2026-12-01', 'Winter', 40)) t(date, season, goal)")
            self.assertEqual({(None, 70), ('Summer', 70), ('Winter', 70)}, set(con.execute(chart['sql']).fetchall()))

    def test_repeated_measure_dependencies_are_followed_once(self):
        program = """
from metrics_agent.dashboard.questions import cannot_reach
measures = [{'name': 'M0', 'formula': 'SUM(Orders[amount])'}]
for i in range(1, 41):
    measures.append({'name': f'M{i}', 'formula': f'[M{i-1}] + [M{i-1}]'})
unit = {'unit_id': 'sales', 'measures': [measures[-1]], 'disconnected_filters': [
    {'table': 'Orders', 'column': 'region'}, {'table': 'Other', 'column': 'region'}]}
assert cannot_reach({'measures': measures}, [unit]) == {('sales', 'M40'): {('Other', 'region')}}
"""
        start = time.monotonic()
        subprocess.run([sys.executable, '-c', program], capture_output=True, check=True,
                       env=environment(), timeout=2)
        self.assertLess(time.monotonic() - start, 1)

    def answers(self, tiles, con):
        """One value for a card, one value per group for a chart."""
        found = {}
        for title, sql in tiles.items():
            got = con.execute(sql).fetchall()
            found[title] = {group: round(value, 6) for group, value in got} if len(got[0]) == 2 else round(got[0][0], 6)
        return found

    def test_a_tile_says_how_the_dashboard_drew_it(self):
        """So that a page can show it the same way again."""
        for source, vendor, expected in (
                (lambda folder: template(folder / 'report.pbit'), 'powerbi',
                 {'Gross margin': 'card', 'Gross margin by job': 'clusteredBarChart', 'Rework cost by crew member': 'clusteredColumnChart'}),
                (lambda folder: FIXTURES / 'tableau/box-office-pulse.twb', 'tableau', {'Gross Sales by Month': 'Line'})):
            with self.subTest(vendor), tempfile.TemporaryDirectory() as folder:
                (Path(folder) / 'in').mkdir()
                read = self.read(Path(folder) / 'run', source(Path(folder) / 'in'), vendor)
                drawn = {tile['title']: tile.get('visual') for tile in read['tiles']}
                self.assertEqual(expected, {title: drawn[title] for title in expected})

    def test_a_power_bi_template(self):
        tables = {name: rows(name) for name in ('crew', 'material_orders', 'projects', 'work_logs')}
        with closing(database('site', tables)) as con:
            got = self.answers(self.tiles(lambda folder: template(folder / 'report.pbit'), 'powerbi'), con)

        crew = {member['crew_id']: member for member in tables['crew']}
        running = {job['project_id']: job for job in tables['projects'] if job['status'] != 'cancelled'}
        margin, rework = defaultdict(float), defaultdict(float)
        for job in running.values():
            margin[job['project_name']] += job['contract_value_gbp']
        for log in tables['work_logs']:
            cost = log['hours'] * crew[log['crew_id']]['hourly_rate_gbp']
            if log['project_id'] in running:
                margin[running[log['project_id']]['project_name']] -= cost
            if log['task_type'] == 'rework':
                rework[crew[log['crew_id']]['crew_name']] += cost
        delivered = [order for order in tables['material_orders'] if order['order_status'] == 'delivered']
        for order in delivered:
            if order['project_id'] in running:
                margin[running[order['project_id']]['project_name']] -= order['quantity'] * order['unit_cost_gbp']
        late = [job for job in running.values() if job['status'] == 'complete' and (
            date.fromisoformat(job['actual_end_date']) - date.fromisoformat(job['planned_end_date'])).days > 7]
        self.assertEqual(got, {
            'Gross margin': round(sum(margin.values()), 6),
            'Gross margin by job': {job: round(value, 6) for job, value in margin.items()},
            'Late jobs': len(late),
            'Material waste': round(sum(order['wasted_quantity'] * order['unit_cost_gbp'] for order in delivered), 6),
            'Rework cost': round(sum(rework.values()), 6),
            'Rework cost by crew member': {member: round(value, 6) for member, value in rework.items()}})
        self.assertEqual([got[card] for card in ('Gross margin', 'Late jobs', 'Material waste', 'Rework cost')],
                         [118681, 2, 7646.5, 33800])

    def test_a_tableau_workbook(self):
        def table(columns, *found):
            return [dict(zip(columns.split(), row)) for row in found]

        tables = {
            'venues': table('venue_id venue_name venue_type', ('V1', 'Hall', 'arena'), ('V99', 'Try-out', 'test')),
            'events': table('event_id event_name event_date status venue_id capacity',
                            ('E1', 'Opening Night', '2026-07-10', 'completed', 'V1', 4),
                            ('E2', 'Late Show', '2026-08-20', 'completed', 'V1', 5),
                            ('E3', 'Next Year', '2027-01-05', 'scheduled', 'V1', 100),
                            ('E9', 'Try-out', '2026-07-11', 'completed', 'V99', 10)),
            'orders': table('order_id event_id order_ts status channel order_processing_fee delivery_fee',
                            ('O1', 'E1', '2026-07-01 10:00:00', 'paid', 'Web', 3, 1),
                            ('O2', 'E1', '2026-07-02 10:00:00', 'chargeback', 'Web', 3, 0),
                            ('O3', 'E2', '2026-08-03 10:00:00', 'paid', 'Box Office', 2, 0),
                            ('O9', 'E9', '2026-07-03 10:00:00', 'paid', 'Web', 5, 5)),
            'tickets': table('ticket_id order_id event_id ticket_type tier is_comp face_value service_fee facility_fee '
                             'demand_fee seller_fee',
                             ('T1', 'O1', 'E1', 'primary', 'A', 0, 100, 10, 5, 0, 0),
                             ('T2', 'O1', 'E1', 'primary', 'A', 0, 100, 10, 5, 20, 0),
                             ('T3', 'O2', 'E1', 'primary', 'A', 0, 50, 5, 5, 0, 0),
                             ('T4', 'O3', 'E2', 'primary', 'B', 0, 80, 8, 4, 0, 0),
                             ('T5', 'O3', 'E2', 'resale', 'B', 0, 90, 9, 0, 0, 7),
                             ('T9', 'O9', 'E9', 'primary', 'A', 0, 1000, 100, 50, 0, 0)),
            'refunds': table('order_id refund_ts service_fee_refunded demand_fee_refunded order_fees_refunded',
                             ('O1', '2026-07-05 09:00:00', 10, 0, 2))}
        workbook = FIXTURES / 'tableau/box-office-pulse.twb'
        with closing(database('tix', tables)) as con:
            got = self.answers(self.tiles(lambda folder: workbook, 'tableau'), con)
        # Sales leave out resale, charged back orders and the test venue: T1 117, T2 137 and T4 93, each with its
        # share of its order's fees. Fee income counts every order at a real venue, less what was refunded.
        self.assertEqual(got, {
            'Gross Sales': 347, 'Gross Sales by Month': {'2026-07-01': 254, '2026-08-01': 93},
            'Fees as % of what fans paid': round(67 / 280, 6),
            'Net Fee Revenue': 66, 'Fee Income by Type': {
                'service': 33, 'resale_buyer': 9, 'demand': 20, 'resale_seller': 7, 'order_processing': 8, 'delivery': 1,
                'refunded': -12},
            'Sell-Through': round(3 / 9, 6), 'Sell-Through by Event': {'Opening Night': 0.5, 'Late Show': 0.2}})


if __name__ == '__main__':
    unittest.main()
