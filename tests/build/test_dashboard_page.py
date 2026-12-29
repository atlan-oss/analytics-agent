"""The dashboard is a tool's page, not the model's. Codex final round 5 (the earlier review, 2026-12-03), at the demo's
"Build a dashboard" step: the model wrote `.atlan-analytics/run_<id>/build_dashboard.py` and composed each tile's SQL
from the metric cards itself; every earlier Codex dashboard step did the same in /tmp or `.atlan-analytics/`. Now
`PROJECT dashboard-page` runs each metric's statement, the report's charts and the breakdowns the request names, and writes the page."""
import json
import re
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from analytics_run import SCRIPTS

sys.path.insert(0, str(SCRIPTS))
import dashboard_page  # noqa: E402

# A made-up yard: three jobs, one of which lost money.
METRICS = [
    {'name': 'Margin', 'description': 'Contract value less costs.',
     'definition': {'formula': 'SUM(l.amount)', 'source': {'table': 'ledger l'}, 'output': {'unit': 'GBP'},
                    'dimensions': [{'name': 'Job', 'sql': 'j.name', 'required_join': 'Job'},
                                   {'name': 'Entry', 'sql': 'l.entry'}],
                    'joins': [{'name': 'Job', 'to': 'jobs j', 'sql': 'j.id = l.job_id'}]}},
    {'name': 'On-time rate', 'description': 'Jobs finished on time.',
     'definition': {'formula': 'AVG(CASE WHEN j.late = 0 THEN 1.0 ELSE 0 END)', 'source': {'table': 'jobs j'},
                    'output': {'unit': 'fraction'}, 'mandatory_filters': ['j.done = 1']}},
]


class Run:
    """The parts of a run the page reads."""

    def __init__(self, root, kind='sqlite'):
        self.root, self.context, self.kind = root, root / 'context', kind
        self.context.mkdir(parents=True, exist_ok=True)
        (self.context / 'metrics.json').write_text(json.dumps(METRICS), encoding='utf-8')

    def read(self, path):
        return json.loads(Path(path).read_text(encoding='utf-8'))

    def execution_binding(self):
        return {'kind': self.kind, 'tool': 'sql_tool'}


class DashboardPage(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.executescript(
            "CREATE TABLE jobs(id INT, name TEXT, late INT, done INT);"
            "INSERT INTO jobs VALUES (1,'Shed',0,1),(2,'Porch',1,1),(3,'Gate',0,0);"
            "CREATE TABLE ledger(job_id INT, entry TEXT, amount REAL);"
            "INSERT INTO ledger VALUES (1,'contract',900),(1,'cost',-400),(2,'contract',300),(2,'cost',-350.5),"
            "(3,'contract',200),(3,'cost',-50);")
        self.ran, self.kept = [], []

    def execute(self, sql, parameters, limit):
        self.ran.append(sql)
        cur = self.db.execute(sql, parameters)
        return {'columns': [{'name': d[0]} for d in cur.description], 'rows': [list(r) for r in cur.fetchmany(limit)]}

    def build(self, request, kind='sqlite'):
        run = Run(self.work / '.atlan-analytics' / 'run_test', kind)
        return dashboard_page.build(run, request, self.execute, self.kept.append)

    def test_a_join_that_the_source_already_has_is_not_added_again(self):
        # The demo of 2026-12-29: "Rework cost by job" failed, because the engine writes a metric's joins into source.sql too.
        joined = json.loads(json.dumps(METRICS))
        joined[0]['definition']['source'] = {'entity': 'ledger', 'sql': 'ledger l LEFT JOIN jobs j ON j.id = l.job_id'}
        with mock.patch.dict(globals(), METRICS=joined):
            out = self.build({'title': 'Yard', 'file': 'yard-dashboard.html', 'breakdown': {'metric': 'Margin', 'by': 'Job'}})
        self.assertEqual(out['charts'][0]['rows'][0]['label'], 'Shed')
        self.assertEqual(self.ran[-1].count('jobs j'), 1)

    def test_a_table_joined_for_another_role_is_never_taken_for_this_one(self):
        roles = json.loads(json.dumps(METRICS))
        roles[0]['definition']['source'] = {'sql': 'ledger l LEFT JOIN jobs j ON j.id = l.buyer_id'}
        self.db.execute('ALTER TABLE ledger ADD COLUMN buyer_id INT')
        for source in ('ledger l LEFT JOIN jobs j ON j.id = l.buyer_id', 'ledger l LEFT JOIN jobs j ON j.id = l.job_id + 1',
                       'ledger l LEFT JOIN jobs j ON j.id = l.job_id AND j.done = 1'):
            roles[0]['definition']['source'] = {'sql': source}
            with self.subTest(source), mock.patch.dict(globals(), METRICS=roles), self.assertRaisesRegex(dashboard_page.PageError, 'another way'):
                self.build({'title': 'Yard', 'file': 'yard-dashboard.html', 'breakdown': {'metric': 'Margin', 'by': 'Job'}})

    def test_a_metric_that_is_held_back_shows_no_number(self):
        checks = {'metric:Margin': {'definition_hash': dashboard_page.digest(METRICS[0]['definition']), 'status': 'held',
                                    'errors': ["Differs from the dashboard's own formula: 6 here, 3 there"]}}
        folder = self.work / '.atlan-analytics' / 'run_test' / 'context'
        folder.mkdir(parents=True)
        (folder / 'candidate-checks.json').write_text(json.dumps(checks), encoding='utf-8')
        out = self.build({'title': 'Yard', 'file': 'yard-dashboard.html'})
        self.assertEqual([t['shown'] for t in out['tiles']], ['Not available', '50.0%'])
        self.assertIn('6 here, 3 there', out['failed'][0]['reason'])
        with self.assertRaisesRegex(dashboard_page.PageError, '6 here, 3 there'):
            self.build({'title': 'Yard', 'file': 'yard-dashboard.html', 'breakdown': {'metric': 'Margin', 'by': 'Entry'}})

    def test_a_share_described_in_words_reads_as_a_percentage(self):
        self.assertEqual(dashboard_page.fmt(0.7778, 'ratio of logged hours (0 to 1)'), '77.8%')
        self.assertEqual(dashboard_page.fmt(3.2, 'ratio of hours to days'), '3.20 ratio of hours to days')

    def test_money_without_a_named_currency_gets_none(self):
        self.assertEqual([dashboard_page.fmt(47012.85, 'currency'), dashboard_page.fmt(134.32, 'currency per order')], ['47,012.85', '134.32 per order'])
        self.assertEqual(dashboard_page.fmt('34.75', 'GBP'), '£34.75', 'DuckDB sends exact decimals as text')

    def test_a_filter_with_an_or_stays_one_condition(self):
        either = json.loads(json.dumps(METRICS))
        either[0]['definition']['mandatory_filters'] = ["l.entry = 'cost' OR l.entry = 'contract'", 'l.job_id = 1']
        with mock.patch.dict(globals(), METRICS=either):
            out = self.build({'title': 'Yard', 'file': 'yard-dashboard.html', 'breakdown': {'metric': 'Margin', 'by': 'Job'}})
        self.assertEqual(out['tiles'][0]['shown'], '£500')
        self.assertEqual([(r['label'], r['shown']) for r in out['charts'][0]['rows']], [('Shed', '£500')])

    def test_a_breakdown_adds_up_to_its_metric(self):
        self.db.execute("INSERT INTO ledger VALUES (9,'cost',-10)")
        out = self.build({'title': 'Yard', 'file': 'yard-dashboard.html', 'breakdown': {'metric': 'Margin', 'by': 'Job'}})
        self.assertAlmostEqual(sum(r['value'] for r in out['charts'][0]['rows']), 589.5)

    def test_every_number_on_the_page_is_a_query_result_the_run_keeps(self):
        out = self.build({'title': 'Yard', 'file': 'yard-dashboard.html',
                          'breakdown': {'metric': 'Margin', 'by': 'Job', 'order': 'asc'}})
        self.assertEqual([t['shown'] for t in out['tiles']], ['£599.50', '50.0%'])
        self.assertEqual([(r['label'], r['shown']) for r in out['charts'][0]['rows']],
                         [('Porch', '-£50.50'), ('Gate', '£150'), ('Shed', '£500')])
        # Three statements, each kept with its rows: the tiles' two and the breakdown's, joined as the dimension declares.
        self.assertEqual(len(self.kept), 3)
        self.assertIn('JOIN jobs j ON j.id = l.job_id', self.ran[-1])
        page = (self.work / 'yard-dashboard.html').read_text(encoding='utf-8')
        for shown in ('£599.50', '50.0%', '-£50.50', 'Porch', 'Margin by Job'):
            self.assertIn(shown, page)
        self.assertNotIn('<script', page)   # self-contained: nothing loads or computes in the browser
        self.assertEqual(out['url'], (self.work / 'yard-dashboard.html').as_uri())

    def test_an_amount_never_lies_on_its_bar(self):
        # A loss was printed over its own red bar, in the demo's gross margin by job. Now the page lays them out one after the other.
        self.build({'title': 'Yard', 'file': 'yard-dashboard.html', 'breakdown': {'metric': 'Margin', 'by': 'Job'}})
        page = (self.work / 'yard-dashboard.html').read_text(encoding='utf-8')
        rows = re.findall(r'<b class="bar( neg)?" style="width:calc\(\(100% - 7em\) \* ([\d.]+)\)"></b><span class="num">([^<]+)</span>', page)
        self.assertEqual([(neg, shown) for neg, _, shown in rows], [('', '£500'), ('', '£150'), (' neg', '-£50.50')])
        self.assertNotIn('position:absolute', page)

    def dashboard(self, *queries, metrics=METRICS):
        """A run built from a report: its charts came with it as saved queries."""
        folder = self.work / '.atlan-analytics' / 'run_test' / 'context'
        folder.mkdir(parents=True, exist_ok=True)
        made = [{'name': name.lower().replace(' ', '-'), 'description': 'One row per %s. More.' % (by or 'report'), 'definition': {
            'sql': sql, 'extensions': {'metrics_agent': {'vq_id': 'bi-' + name, 'evidence': {
                'group_by': [by or 'job_id'], 'witness': {'columns': [by, 'value'] if by else ['value']}, 'filters': filters, 'provenance': {'lane': 'bi', 'bi': {'visual': name, 'unit_id': 'bi::Page 1::' + name}}}}}}}
            for name, by, sql, filters in queries]
        (folder / 'queries.json').write_text(json.dumps(made), encoding='utf-8')
        linked = json.loads(json.dumps(metrics))
        linked[0]['definition']['extensions'] = {'metrics_agent': {'derived_from': ['bi-' + q[0] for q in queries]}}
        return mock.patch.dict(globals(), METRICS=linked)

    TOTAL = ('Margin', None, 'SELECT SUM(amount) FROM ledger', [])
    BY_JOB = ('Margin by job', 'name', 'SELECT j.name, SUM(l.amount) FROM ledger l JOIN jobs j ON j.id = l.job_id GROUP BY 1', [])
    BY_ENTRY = ('Costs by entry', 'entry', "SELECT entry, SUM(amount) FROM ledger WHERE entry = 'cost' GROUP BY 1", [{'column': 'entry'}])

    def test_every_chart_of_the_report_is_on_the_page(self):
        # The report had two charts and the page one, and nobody was told (29 December 2026).
        with self.dashboard(self.TOTAL, self.BY_JOB, self.BY_ENTRY):
            out = self.build({'title': 'Yard', 'file': 'yard-dashboard.html'})
        self.assertEqual([c['title'] for c in out['charts']], ['Margin by job', 'Costs by entry'])
        self.assertEqual([(r['label'], r['shown']) for r in out['charts'][1]['rows']], [('cost', '-£800.50')])
        self.assertEqual(dashboard_page.words('crew_name'), 'Crew name', 'a column name never reaches the page')
        self.assertEqual(out['not_drawn'], [])
        page = (self.work / 'yard-dashboard.html').read_text(encoding='utf-8')
        for words in ('Margin by job', 'Costs by entry', 'Contract value less costs.', 'One row per entry.'):
            self.assertIn(words, page)

    def test_a_chart_asked_for_comes_first_and_only_once(self):
        with self.dashboard(self.TOTAL, self.BY_JOB, self.BY_ENTRY):
            out = self.build({'breakdowns': [{'metric': 'Margin', 'by': 'Job', 'order': 'asc', 'title': 'What each job earned'}]})
        self.assertEqual([c['title'] for c in out['charts']], ['What each job earned', 'Costs by entry'])
        self.assertEqual(out['charts'][0]['rows'][0]['label'], 'Porch')

    def test_a_chart_that_cannot_be_drawn_is_named_with_its_reason(self):
        lines = ('Margin by job and entry', 'name', 'SELECT j.name, l.entry, SUM(l.amount) FROM ledger l JOIN jobs j ON j.id = l.job_id GROUP BY 1, 2', [])
        with self.dashboard(self.TOTAL, lines):
            out = self.build({'file': 'yard-dashboard.html'})
        self.assertEqual(out['charts'], [])
        self.assertEqual(out['not_drawn'][0]['title'], 'Margin by job and entry')
        self.assertIn('not_drawn', out['next'])

    def test_a_tile_that_was_never_built_is_named_too(self):
        with self.dashboard(self.TOTAL, self.BY_JOB):
            fragments = self.work / '.atlan-analytics' / 'run_test' / 'engine' / 'fragments'
            fragments.mkdir(parents=True)
            for page, title in (('Page 1', 'Margin by job'), ('Page 1', 'Forecast'), ('Page 2', 'Not chosen')):
                (fragments / (title + '.widget.json')).write_text(json.dumps({'unit_id': 'bi::%s::%s' % (page, title), 'title': title}), encoding='utf-8')
            out = self.build({'file': 'yard-dashboard.html'})
        self.assertEqual([n['title'] for n in out['not_drawn']], ['Forecast'])
        self.assertIn('Not on this page: 1', (self.work / 'yard-dashboard.html').read_text(encoding='utf-8'))

    def test_a_chart_looks_as_on_the_report(self):
        rows = [{'label': 'Rob', 'value': 1}]
        for drawn_as, kind in (('clusteredColumnChart', 'column'), ('lineChart', 'line'), ('areaChart', 'line'), ('clusteredBarChart', 'bar'), ('treemap', 'bar'), (None, 'bar')):
            self.assertEqual(dashboard_page.kind_of({'drawn_as': drawn_as}, rows), kind)
        self.assertEqual(dashboard_page.kind_of({}, [{'label': '2026-10', 'value': 1}]), 'column', 'time runs from left to right')

    def test_a_changed_rule_changes_its_charts_too(self):
        # The saved query still counts the old way. The metric's own breakdown counts the new one.
        with self.dashboard(self.TOTAL, self.BY_JOB, self.BY_ENTRY):
            export = self.work / '.atlan-analytics' / 'run_test' / 'engine-export'
            export.mkdir()
            (export / 'metrics.json').write_text(json.dumps(METRICS), encoding='utf-8')
            METRICS[0]['definition']['mandatory_filters'] = ['l.job_id < 3']
            out = self.build({'file': 'yard-dashboard.html'})
        self.assertEqual([(c['title'], len(c['rows'])) for c in out['charts']], [('Margin by job', 2)])
        self.assertIn('its rule was changed', out['not_drawn'][0]['reason'])   # this one had a filter of its own

    def test_months_stay_in_order_and_the_one_under_way_is_marked(self):
        self.db.executescript("CREATE TABLE sales(day TEXT, amount REAL); INSERT INTO sales VALUES ('2026-10-03',5),('2026-11-09',9),('2026-12-02',2);")
        months = ('Sales by month', 'day', "SELECT strftime('%Y-%m', day), SUM(amount) FROM sales GROUP BY 1 ORDER BY 2", [])
        with self.dashboard(self.TOTAL, months), mock.patch.object(dashboard_page, 'today', return_value='2026-12-29'):
            out = self.build({'file': 'yard-dashboard.html'})
        self.assertEqual([r['label'] for r in out['charts'][0]['rows']], ['2026-10', '2026-11', '2026-12'])
        self.assertEqual([r.get('note') for r in out['charts'][0]['rows']], [None, None, 'not over yet'])
        self.assertIn('not over yet', (self.work / 'yard-dashboard.html').read_text(encoding='utf-8'))

    def test_a_long_chart_says_how_much_it_shows(self):
        self.db.executemany('INSERT INTO ledger VALUES (?, ?, 1)', [(1, 'e%02d' % n) for n in range(40)])
        out = self.build({'file': 'yard-dashboard.html', 'breakdowns': [{'metric': 'Margin', 'by': 'Entry'}]})
        self.assertEqual(len(out['charts'][0]['rows']), 30)
        self.assertIn('30 of 42', (self.work / 'yard-dashboard.html').read_text(encoding='utf-8'))

    def test_the_page_goes_in_the_working_folder_never_the_run(self):
        out = self.build({'file': 'yard-dashboard.html'})
        self.assertEqual(Path(out['file']).parent, self.work)
        self.assertFalse(any((self.work / '.atlan-analytics').rglob('*.html')))

    def test_a_breakdown_by_a_dimension_the_metric_does_not_declare_is_refused(self):
        with self.assertRaisesRegex(dashboard_page.PageError, 'one of its dimensions: Entry, Job'):
            self.build({'breakdown': {'metric': 'Margin', 'by': 'Supplier'}})
        with self.assertRaisesRegex(dashboard_page.PageError, "breakdown's metric as the run names it"):
            self.build({'breakdown': {'metric': 'Profit', 'by': 'Job'}})

    def test_a_metric_that_will_not_run_is_named_and_the_rest_are_drawn(self):
        METRICS.append({'name': 'Broken', 'definition': {'formula': 'SUM(nothing)', 'source': {'table': 'ledger'}}})
        self.addCleanup(METRICS.pop)
        out = self.build({'file': 'yard-dashboard.html'})
        self.assertEqual([f['metric'] for f in out['failed']], ['Broken'])
        self.assertEqual(out['tiles'][-1]['shown'], 'Not available')
        self.assertEqual(out['tiles'][0]['shown'], '£599.50')

    def test_without_a_file_it_returns_the_tiles_for_the_hosts_own_dashboard(self):
        out = self.build({'breakdown': {'metric': 'Margin', 'by': 'Entry'}})
        self.assertNotIn('file', out)
        self.assertIn("host's dashboard", out['next'])
        self.assertFalse(list(self.work.glob('*.html')))

    def test_on_a_warehouse_the_hosts_tool_runs_the_statements_and_their_rows_come_back(self):
        asked = self.build({'file': 'yard-dashboard.html'}, kind='warehouse')
        self.assertEqual(asked['status'], 'run_on_warehouse')
        self.assertEqual([s['key'] for s in asked['statements']], ['metric:Margin', 'metric:On-time rate'])
        self.assertEqual(self.ran, [])
        out = self.build({'file': 'yard-dashboard.html', 'results': {'metric:Margin': {'rows': [[599.5]]},
                                                                     'metric:On-time rate': {'rows': [[0.5]]}}},
                         kind='warehouse')
        self.assertEqual([t['shown'] for t in out['tiles']], ['£599.50', '50.0%'])
        self.assertEqual(len(self.kept), 2)

    def test_the_command_is_on_the_project_helper(self):
        helped = subprocess.run([sys.executable, str(SCRIPTS / 'project.py'), 'dashboard-page', '--help'],
                                capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(helped.returncode, 0, helped.stderr)
        self.assertIn('request', helped.stdout)


if __name__ == '__main__':
    unittest.main()
