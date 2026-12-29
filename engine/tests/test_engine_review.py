"""Regression checks for metric completion and dashboard reads."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import plain_pytest  # noqa: F401  the engine's path, or a skip where its packages are missing
from metrics_agent.dashboard import translate
from metrics_agent.dashboard.collect import dates_of, looks_around, without_notes
from metrics_agent.dashboard.stages import Stopped
from metrics_agent.lib import card_sql, declared, dimensions, manifest
from metrics_agent.lib.card_sql import canonical_statement
from metrics_agent.stages import x3_emit


class MetricJoins(unittest.TestCase):
    def test_an_authors_join_cannot_change_a_declared_total(self):
        card = {
            'formula': 'SUM(sales.amount)', 'source': {'entity': 'sales'},
            'joins': [{'name': 'bands', 'to': 'bands', 'sql': 'sales.id = bands.id',
                       'cardinality': 'many_to_one'}],
            'dimensions': [{'name': 'Band', 'sql': 'bands.band', 'required_join': 'bands'}],
        }
        declaration = {
            'entity': 'sales', 'source': 'sales\nLEFT JOIN bands\n  ON sales.id = bands.unique_id',
            'joins': [{'name': 'governed_band', 'to': 'bands', 'sql': 'sales.id = bands.unique_id',
                       'cardinality': 'many_to_one'}],
        }
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript("""
                CREATE TABLE sales(id, amount);
                INSERT INTO sales VALUES (1,100), (2,20), (3,30);
                CREATE TABLE bands(id, unique_id UNIQUE, band);
                INSERT INTO bands VALUES (1,1,'X'), (1,4,'Y'), (2,2,'Z');
            """)
            completed, _ = declared.complete(card, declaration, dialect='sqlite')
            self.assertEqual(150, db.execute(canonical_statement(completed, 'sqlite')).fetchone()[0])
            self.assertIn('sales.id = bands.unique_id', completed['source']['sql'])
            self.assertNotIn('sales.id = bands.id', completed['source']['sql'])
            self.assertRegex(' '.join(declared.unreachable(completed, dialect='sqlite')),
                             r"Band.*bands.*declared relationship")

    def test_a_declared_join_with_a_condition_of_its_own_still_counts(self):
        """LookML and others declare joins such as this one, and it finds one row at most."""
        on = 'sales.customer = customers.id AND customers.is_current = 1'
        card = {'formula': 'SUM(sales.amount)', 'source': {'entity': 'sales'},
                'dimensions': [{'name': 'Region', 'sql': 'customers.region', 'required_join': 'customers'}]}
        declaration = {'entity': 'sales', 'source': f'sales\nLEFT JOIN customers\n  ON {on}',
                       'joins': [{'name': 'customers', 'to': 'customers', 'sql': on, 'cardinality': 'many_to_one'}]}
        completed, _ = declared.complete(card, declaration, dialect='sqlite')
        self.assertEqual([], declared.unreachable(completed, dialect='sqlite'))
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript("""
                CREATE TABLE sales(customer, amount);
                INSERT INTO sales VALUES (1,100), (1,20), (2,30);
                CREATE TABLE customers(id, region, is_current);
                INSERT INTO customers VALUES (1,'North',1), (1,'East',0), (2,'South',1);
            """)
            self.assertEqual(150, db.execute(canonical_statement(completed, 'sqlite')).fetchone()[0])
            by = f"SELECT customers.region, SUM(sales.amount) FROM {completed['source']['sql']} GROUP BY 1 ORDER BY 1"
            self.assertEqual([('North', 120), ('South', 30)], db.execute(by).fetchall())
        again, _ = declared.complete(completed, declaration, dialect='sqlite')
        self.assertEqual(1, again['source']['sql'].count('LEFT JOIN'))

    def test_role_joins_keep_their_keys_and_aliases(self):
        parent = {'sql': '''SELECT SUM(s.amount) FROM sales s
                            LEFT JOIN party buyer ON buyer.id = s.buyer_id
                            LEFT JOIN party seller ON seller.id = s.seller_id'''}
        joins, roles = dimensions.declare_joins([parent], 'sqlite', entity='sales')
        self.assertEqual(2, len(joins))
        by_name = {j['name']: j['sql'] for j in joins}
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript("""
                CREATE TABLE sales(buyer_id, seller_id, amount);
                INSERT INTO sales VALUES (1,2,100), (1,3,20), (2,1,30);
                CREATE TABLE party(id, region);
                INSERT INTO party VALUES (1,'A'), (2,'B'), (3,'C');
            """)
            for role, expected in (('buyer', [('A', 120), ('B', 30)]),
                                   ('seller', [('A', 30), ('B', 100), ('C', 20)])):
                query = f'SELECT {role}.region, SUM(m.amount) FROM sales m {by_name[roles[role]]} GROUP BY 1 ORDER BY 1'
                self.assertEqual(expected, db.execute(query).fetchall())

    def test_cardinality_belongs_to_the_statement_and_its_directed_keys(self):
        relation = {'from_table': 'warehouse.shop.sales', 'to_table': 'warehouse.shop.party', 'from_column': 'buyer_id',
                    'to_column': 'id', 'cardinality': 'many_to_one'}

        def statement(sql, relationships=(), model='sales_model', vq_id='sales_query'):
            return {'vq_id': vq_id, 'sql': sql, 'tables': ['warehouse.shop.sales', 'warehouse.shop.party'],
                    'provenance': {'bi': {'model': model, 'relationships': list(relationships)}}}

        direct = 'SELECT SUM(s.amount) FROM warehouse.shop.sales s JOIN warehouse.shop.party p ON p.id = s.buyer_id'
        examples = [
            (statement(direct), 'unknown'),
            (statement(direct, [relation]), 'many_to_one'),
            (statement(direct.replace('buyer_id', 'seller_id'), [relation]), 'unknown'),
            (statement(direct.replace('warehouse.shop.party', 'warehouse.other.party'), [relation]), 'unknown'),
            (statement('SELECT SUM(s.amount) FROM warehouse.shop.party p JOIN warehouse.shop.sales s ON s.buyer_id = p.id',
                       [relation]), 'unknown'),
            (statement(direct, [{**relation, 'columns': [
                {'from_column': 'buyer_id', 'to_column': 'id'},
                {'from_column': 'tenant', 'to_column': 'tenant'}]}]), 'unknown'),
        ]
        other = statement(direct, [relation], 'other_model', 'other_query')
        for parent, expected in examples:
            with self.subTest(sql=parent['sql'], expected=expected):
                stmts = {'sales_query': parent, 'other_query': other}
                evidence = x3_emit._evidence_for(
                    {'entity': 'warehouse.shop.sales', 'expression': 'SUM(s.amount)',
                     'sources': [{'vq_id': 'sales_query'}]},
                    stmts, 'sqlite', {}, None, max_values=1)
                self.assertEqual([expected], [j['cardinality'] for j in evidence['joins']])


class CanonicalFilters(unittest.TestCase):
    def test_top_level_or_is_kept_together(self):
        card = {'name': 'Sales', 'entity': 'sales', 'formula': 'SUM(amount)',
                'mandatory_filters': ["region='A' OR region='B'", 'paid=1']}
        sql = canonical_statement(card, 'sqlite')
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript("""
                CREATE TABLE sales(region, amount, paid);
                INSERT INTO sales VALUES ('A',100,0), ('B',20,1), ('C',30,1);
            """)
            self.assertEqual(20, db.execute(sql).fetchone()[0])
        self.assertEqual('SELECT SUM(amount) AS "Sales"\nFROM   sales\n'
                         "WHERE  (region='A' OR region='B')\n  AND  paid=1", sql)
        for bracketed in ("(region='A' OR region='B') AND paid=1", "region='this or that'", 'region= OR'):
            with self.subTest(filter=bracketed):
                card['mandatory_filters'][0] = bracketed
                self.assertTrue(canonical_statement(card, 'sqlite').endswith(f'WHERE  ({bracketed})\n  AND  paid=1'))
        card['mandatory_filters'][0] = "region='ORDER'"
        self.assertTrue(canonical_statement(card, 'sqlite').endswith("WHERE  region='ORDER'\n  AND  paid=1"))

    def test_the_statement_needs_no_packages(self):
        """Ask composes a built metric's statement with the person's own Python."""
        code = ("import importlib.util, sys\nspec = importlib.util.spec_from_file_location('card_sql', sys.argv[1])\n"
                "module = importlib.util.module_from_spec(spec)\nspec.loader.exec_module(module)\n"
                "print(module.canonical_statement({'name': 'Sales', 'entity': 'sales', 'formula': 'SUM(amount)', "
                "'mandatory_filters': ['a = 1 OR b = 1', 'c = 2']}))")
        run = subprocess.run([sys.executable, '-I', '-S', '-c', code, card_sql.__file__], capture_output=True, text=True, encoding='utf-8')
        self.assertEqual('', run.stderr)
        self.assertTrue(run.stdout.rstrip().endswith('WHERE  (a = 1 OR b = 1)\n  AND  c = 2'), run.stdout)


class DashboardRead(unittest.TestCase):
    def test_dates_belong_to_the_alias_that_reads_them(self):
        facts = {'tables': [
            {'name': 'sales', 'columns': [{'name': 'day', 'data_type': 'date'}]},
            {'name': 'calendar', 'columns': [{'name': 'fiscal_start', 'data_type': 'date'}]},
        ]}
        unit = {'warehouse_tables': ['sales', 'calendar']}
        sql = 'SELECT SUM(f.amount) FROM sales f JOIN calendar c ON c.day = f.day'
        dates = dates_of(sql, '', unit, facts, 'sqlite')
        self.assertEqual(['f.day', 'c.fiscal_start'], dates)
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript("""
                CREATE TABLE sales(day, amount);
                CREATE TABLE calendar(day, fiscal_start);
                INSERT INTO sales VALUES ('2026-01-02', 5);
                INSERT INTO calendar VALUES ('2026-01-02', '2026-01-01');
            """)
            self.assertEqual(('2026-01-02', '2026-01-01', 5),
                             db.execute(sql.replace('SUM(f.amount)', ', '.join([*dates, 'SUM(f.amount)']))).fetchone())
        self.assertEqual(['f.day'], dates_of('SELECT SUM(f.amount) FROM sales f', '', unit, facts, 'sqlite'))
        linked = {**unit, 'join_graph': [{'is_active': True, 'from_table': 'sales', 'from_column': 'day', 'to_table': 'calendar', 'to_column': 'day'}]}
        self.assertEqual(['f.day'], dates_of(sql, '', linked, facts, 'sqlite'), 'the model says which date it is, so nobody is asked')

    def test_dollar_quoted_values_keep_comment_markers(self):
        sql = "SELECT $$retail--net$$, $tag$gross/*retail*/--net$tag$ /* remove */"
        cleaned = without_notes(sql)
        self.assertEqual("SELECT $$retail--net$$, $tag$gross/*retail*/--net$tag$  ", cleaned)
        import sqlglot

        values = sqlglot.parse_one(cleaned, read='postgres').expressions
        self.assertEqual(['retail--net', 'gross/*retail*/--net'], [value.this for value in values])

    def test_repeated_dependencies_are_visited_once(self):
        class Formulas(dict):
            def get(self, name, default=None):
                reads.append(name)
                return super().get(name, default)

        reads = []
        formulas = Formulas({f'M{i}': {'formula': f'[M{i-1}] + [M{i-1}]'} for i in range(1, 9)})
        formulas['M0'] = {'formula': '[M8] + SUM([amount])'}
        self.assertFalse(looks_around('M8', formulas))
        self.assertCountEqual(formulas, reads)
        formulas['M0']['formula'] = 'TOTALYTD([M8])'
        self.assertTrue(looks_around('M8', formulas))

    def test_invalid_requests_leave_the_run_empty(self):
        source = Path(__file__).resolve().parent / 'fixtures/powerbi/Sales.rdl'
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            request = {'tool': 'powerbi', 'folder': str(folder), 'dialect': 'sqlite'}
            for path, extra, message in (
                ('Sales.rdl', {}, 'absolute'),
                (str(folder / 'missing.rdl'), {}, 'exist'),
                (str(source), {'settings': {'password': 'placeholder'}}, 'remove'),
            ):
                with self.subTest(path=path, message=message):
                    try:
                        with self.assertRaisesRegex(Stopped, message):
                            translate({**request, 'path': path, **extra})
                    finally:
                        contents = list(folder.iterdir())
                        for item in contents:
                            if item.is_file():
                                item.unlink()
                        self.assertEqual([], contents)
            self.assertEqual(1, len(translate({**request, 'path': str(source)})['numbers']))


class ManifestWrites(unittest.TestCase):
    def test_readers_keep_the_previous_manifest_until_replace(self):
        with TemporaryDirectory() as directory:
            run = Path(directory)
            path = run / 'manifest.json'
            policy = SimpleNamespace(path='policy.yml', sha256='policy-hash')
            with manifest.record(run, 'run', 'first', 'first.py', policy):
                pass
            previous = path.read_bytes()
            replace = Path.replace

            def inspect(temporary, target):
                self.assertEqual(run, temporary.parent)
                self.assertEqual(previous, path.read_bytes())
                self.assertEqual(path, target)
                json.loads(temporary.read_text(encoding='utf-8'))
                return replace(temporary, target)

            decision = {'stage': 'first', 'kind': 'continue_untraced', 'detail': 'Continue.'}
            with patch.object(Path, 'replace', autospec=True, side_effect=inspect) as swapped:
                manifest.record_decision(run, 'run', decision)
                swapped.assert_called_once()
            self.assertEqual('continue_untraced', json.loads(path.read_bytes())['decisions'][0]['kind'])


class TableauRead(unittest.TestCase):
    def test_two_sources_with_the_same_calculation_caption(self):
        sources, sheets = [], []
        for table, field, formula in (('gross', 'calculation_1', 'SUM([amount])'),
                                      ('net', 'calculation_1', 'SUM([amount]) - SUM([fee])')):
            column = (f'<column name="[{field}]" caption="Revenue" datatype="real" role="measure" type="quantitative">'
                      f'<calculation class="tableau" formula="{formula}"/></column>')
            pill = f'[usr:{field}:qk]'
            sources.append(f'''<datasource name="{table}" caption="{table}">
                <connection class="postgres"><relation type="table" table="[{table}]"/></connection>
                <column name="[amount]" datatype="real" role="measure" type="quantitative"/>
                <column name="[fee]" datatype="real" role="measure" type="quantitative"/>
                {column}</datasource>''')
            sheets.append(f'''<worksheet name="{table}"><table><view>
                <datasources><datasource name="{table}"/></datasources>
                <datasource-dependencies datasource="{table}">{column}
                <column-instance name="{pill}" column="[{field}]" derivation="User" type="quantitative"/>
                </datasource-dependencies><aggregation value="true"/></view>
                <panes><pane><mark class="Text"/><encodings>
                <text column="[{table}].{pill}"/></encodings></pane></panes><rows/><cols/>
                </table></worksheet>''')
        with TemporaryDirectory() as directory:
            root = Path(directory)
            workbook = root / 'revenue.twb'
            workbook.write_text(f'<workbook><datasources>{"".join(sources)}</datasources>'
                                f'<worksheets>{"".join(sheets)}</worksheets></workbook>', encoding='utf-8')
            result = translate({'tool': 'tableau', 'dialect': 'sqlite',
                                'path': str(workbook), 'folder': str(root / 'run')})
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript("""
                CREATE TABLE gross(amount, fee);
                CREATE TABLE net(amount, fee);
                INSERT INTO gross VALUES (100, 8);
                INSERT INTO net VALUES (30, 10);
            """)
            numbers = {number['id']: number for number in result['numbers']}
            answered = {}
            for tile in result['tiles']:
                number, = (numbers[number_id] for number_id in tile['numbers'])
                answered[tile['title']] = (number['formula'], db.execute(number['sql']).fetchone()[0])
            self.assertEqual({'gross': ('SUM([amount])', 100), 'net': ('SUM([amount]) - SUM([fee])', 20)},
                             answered)

    def test_a_sheet_over_two_sources_that_both_have_the_name_is_refused_alone(self):
        def column(formula):
            return (f'<column name="[calculation_1]" caption="Revenue" datatype="real" role="measure" type="quantitative">'
                    f'<calculation class="tableau" formula="{formula}"/></column>')
        formulas, pill = {'gross': 'SUM([amount])', 'net': 'SUM([amount]) - SUM([fee])'}, '[usr:calculation_1:qk]'
        sources = ''.join(f'''<datasource name="{table}" caption="{table}"><connection class="postgres"><relation type="table" table="[{table}]"/></connection>
            <column name="[amount]" datatype="real" role="measure" type="quantitative"/><column name="[fee]" datatype="real" role="measure" type="quantitative"/>
            {column(formula)}</datasource>''' for table, formula in formulas.items())

        def sheet(name, used):
            return f'''<worksheet name="{name}"><table><view><datasources>{"".join(f'<datasource name="{each}"/>' for each in used)}</datasources>
                {"".join(f'<datasource-dependencies datasource="{each}">{column(formulas[each])}<column-instance name="{pill}" column="[calculation_1]" derivation="User" type="quantitative"/></datasource-dependencies>' for each in used)}
                <aggregation value="true"/></view><panes><pane><mark class="Text"/><encodings><text column="[{used[0]}].{pill}"/></encodings></pane></panes><rows/><cols/></table></worksheet>'''
        with TemporaryDirectory() as directory:
            root = Path(directory)
            workbook = root / 'blend.twb'
            workbook.write_text(f'<workbook><datasources>{sources}</datasources><worksheets>{sheet("one", ["gross"])}{sheet("both", ["gross", "net"])}</worksheets></workbook>',
                                encoding='utf-8')
            result = translate({'tool': 'tableau', 'dialect': 'sqlite', 'path': str(workbook), 'folder': str(root / 'run')})
        tiles = {tile['title']: tile for tile in result['tiles']}
        self.assertIn('sql', tiles['one'], tiles['one'].get('why'))
        self.assertNotIn('sql', tiles['both'])
        self.assertIn('data source', tiles['both']['why'])
