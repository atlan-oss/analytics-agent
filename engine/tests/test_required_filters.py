"""A tile that always shows one member, such as one customer, must have that filter in its SQL. Without it the number counts everyone."""
import importlib.util
from pathlib import Path
import tempfile
import unittest

DEPENDENCIES = all(importlib.util.find_spec(name) for name in ('sqlglot', 'yaml', 'jsonschema'))
if DEPENDENCIES:
    import plain_pytest  # noqa: F401  this copy's engine, or a skip where its packages are missing
    from metrics_agent.lib.required_filters import required_filter_holds
    from metrics_agent.stages import a2_question_units
    from test_page_scope import FACTS, FakeCtx, REGION, unit


@unittest.skipUnless(DEPENDENCIES, 'needs the metrics engine dependencies')
class RequiredFilters(unittest.TestCase):
    def check(self, sql, *, variant=False, filters=None, group=None, parameters=None):
        unit = {'unit_id': 'source-unit', 'warehouse_tables': ['demo.main.items'],
                'parameters': parameters if parameters is not None else [{'kind': 'member', 'name': 'member',
                                              'column': 'member_key', 'table': 'demo.main.items'}],
                'filters': filters or [], 'group_by': group or []}
        if variant:
            unit['variant_of'] = 'original-unit'
        return required_filter_holds({'objects': [{'vq_id': 'query-1', 'sql': sql,
                                                  'provenance': {'lane': 'bi', 'bi': {'unit_id': 'source-unit'}}}],
                                      'dialect': 'duckdb'}, {'units': [unit]})

    def selection(self, value='member_a', **changes):
        return {'column': 'member_key', 'table': 'demo.main.items', 'op': 'eq', 'value': value, **changes}

    def test_missing_member_is_held_even_if_sql_invents_an_uncaptured_selection(self):
        for sql in ("SELECT SUM(amount) FROM demo.main.items", "SELECT SUM(amount) FROM demo.main.items WHERE member_key='member_a'"):
            self.assertEqual(self.check(sql)['query-1']['reason'], 'required_filter_missing')

    def test_captured_selection_must_be_an_effective_predicate_on_the_right_source(self):
        self.assertEqual(self.check("SELECT SUM(amount) FROM demo.main.items WHERE member_key='member_a'", filters=[self.selection()]), {})
        bad = ["SELECT SUM(amount) FROM demo.main.items",
               "SELECT SUM(amount) FROM demo.main.items WHERE member_key='member_b'",
               "SELECT SUM(amount) FROM demo.main.items WHERE member_key='member_a' OR TRUE",
               "SELECT SUM(amount) FROM demo.main.items WHERE member_key=member_key",
               "SELECT SUM(amount) FROM demo.main.items WHERE member_key=:member",
               "SELECT SUM(amount) FROM demo.main.items i JOIN demo.main.other j ON i.id=j.id WHERE j.member_key='member_a'",
               "SELECT SUM(amount) FROM demo.main.items WHERE EXISTS (SELECT 1 FROM demo.main.other WHERE member_key='member_a')",
               "SELECT SUM(amount) FROM demo.main.items WHERE member_key='member_a' UNION ALL SELECT SUM(amount) FROM demo.main.items"]
        for sql in bad:
            with self.subTest(sql=sql):
                self.assertIn('query-1', self.check(sql, filters=[self.selection()]))

    def test_transparent_source_lineage_is_supported_but_computed_columns_are_not_proof(self):
        good = "SELECT SUM(amount) FROM (SELECT member_key AS member, amount FROM demo.main.items) x WHERE x.member='member_a'"
        self.assertEqual(self.check(good, filters=[self.selection()]), {})
        wrong = "SELECT SUM(amount) FROM (SELECT other_key AS member_key, amount FROM demo.main.items) x WHERE member_key='member_a'"
        self.assertIn('query-1', self.check(wrong, filters=[self.selection()]))
        constant = "SELECT SUM(amount) FROM (SELECT 'member_a' AS member_key, amount FROM demo.main.items) x WHERE member_key='member_a'"
        self.assertIn('query-1', self.check(constant, filters=[self.selection()]))

    def test_only_declared_per_member_variants_with_all_actual_group_keys_are_eligible(self):
        sql = 'SELECT member_key, SUM(amount) FROM demo.main.items GROUP BY member_key'
        self.assertEqual(self.check(sql, variant=True, group=['member_key']), {})
        self.assertEqual(self.check(sql, parameters=[], filters=[self.selection(None, value_kind='absent')]), {})
        self.assertIn('query-1', self.check(sql, group=['member_key']))
        computed = 'SELECT UPPER(member_key), SUM(amount) FROM demo.main.items GROUP BY UPPER(member_key)'
        self.assertIn('query-1', self.check(computed, variant=True, group=['member_key']))
        self.assertIn('query-1', self.check('SELECT SUM(amount) FROM demo.main.items', variant=True, group=['member_key']))
        self.assertIn('query-1', self.check('SELECT other_key, SUM(amount) FROM demo.main.items GROUP BY other_key', variant=True, group=['member_key']))
        both = [{'kind': 'member', 'name': n, 'column': n, 'table': 'demo.main.items'} for n in ('member_key', 'region')]
        self.assertIn('query-1', self.check(sql, variant=True, group=['member_key'], parameters=both))

    def test_a_member_is_grouped_as_power_bi_groups_text(self):
        """Without case and without the spaces after it: one row for each member all the same. Any other change of the key is no proof."""
        def held(key, **options):
            return self.check(f'SELECT MIN(RTRIM(i.member_key)), SUM(i.amount) FROM demo.main.items i GROUP BY {key}', group=['member_key'], **options)
        self.assertEqual({}, held('UPPER(RTRIM(i.member_key))', variant=True))
        self.assertIn('query-1', held('UPPER(RTRIM(i.member_key))'))
        for key in ('UPPER(i.member_key)', 'RTRIM(i.member_key)', 'UPPER(TRIM(i.member_key))', 'UPPER(LTRIM(i.member_key))', "UPPER(RTRIM(i.member_key, 'x'))",
                    'UPPER(RTRIM(LEFT(i.member_key, 1)))', 'UPPER(RTRIM(i.other_key))'):
            with self.subTest(key):
                self.assertIn('query-1', held(key, variant=True))

    def test_in_and_null_selections_preserve_the_captured_population(self):
        clause = "SELECT SUM(amount) FROM demo.main.items WHERE member_key IN ('member_a','member_b')"
        filters = [self.selection(['member_a', 'member_b'], op='in')]
        self.assertEqual(self.check(clause, filters=filters), {})
        self.assertIn('query-1', self.check(clause.replace(",'member_b'", ''), filters=filters))
        self.assertEqual(self.check('SELECT SUM(amount) FROM demo.main.items WHERE member_key IS NULL', filters=[self.selection(None, op='is')]), {})
        self.assertIn('query-1', self.check('SELECT SUM(amount) FROM demo.main.items WHERE member_key = NULL', filters=[self.selection(None, op='is')]))

    def test_exclusions_and_ranges_prove_only_the_captured_population(self):
        cases = [
            (self.selection(negated=True), "member_key <> 'member_a'", "member_key = 'member_a'"),
            (self.selection(op='<>'), "NOT (member_key = 'member_a')", "member_key = 'member_a'"),
            (self.selection(), "NOT (NOT ('member_a' = member_key))", "member_key <> 'member_a'"),
            (self.selection(['member_a', 'member_b'], op='not_in'),
             "member_key NOT IN ('member_b', 'member_a')", "member_key IN ('member_a', 'member_b')"),
            (self.selection(['member_a', 'member_b'], op='in', negated=True),
             "NOT (member_key IN ('member_a', 'member_b'))", "member_key IN ('member_a', 'member_b')"),
            (self.selection(None, op='is', negated=True), 'member_key IS NOT NULL', 'member_key IS NULL'),
            (self.selection({'min': 1, 'max': 4}, op='range'), 'member_key >= 1 AND 4 >= member_key',
             'member_key NOT BETWEEN 1 AND 4'),
            (self.selection([1, 4], op='between', negated=True), 'NOT (member_key BETWEEN 1 AND 4)',
             'member_key BETWEEN 1 AND 4'),
        ]
        for selected, good, bad in cases:
            with self.subTest(selected=selected):
                prefix = 'SELECT SUM(amount) FROM demo.main.items WHERE '
                self.assertEqual({}, self.check(prefix + good, filters=[selected]))
                self.assertIn('query-1', self.check(prefix + bad, filters=[selected]))
        self.assertIn('query-1', self.check(prefix + "NOT (member_key IN ('member_a', NULL))",
                                          filters=[self.selection(['member_a', None], op='not_in')]))

    def test_a_per_member_variant_over_a_native_query_proves_its_member(self):
        native = 'SELECT account_name AS "Account Name", score FROM db.m.snapshot'
        unit = {'unit_id': 'drill::each', 'variant_of': 'drill', 'warehouse_tables': ['db.m.snapshot'],
                'group_by': ['Account Name'], 'filters': [],
                'native_source': {'logical': 'Snapshot', 'sql': native, 'columns': {}},
                'parameters': [{'kind': 'member', 'name': 'm', 'column': 'Account Name', 'table': 'db.m.snapshot'}]}

        def holds(sql):
            q = {'dialect': 'snowflake', 'objects': [{'vq_id': 'q', 'sql': sql,
                                                     'provenance': {'lane': 'bi', 'bi': {'unit_id': unit['unit_id']}}}]}
            return required_filter_holds(q, {'units': [unit]})
        self.assertEqual(holds(f'SELECT t."Account Name", SUM(t.score) FROM ({native}) t GROUP BY t."Account Name"'), {})
        with_pod = 'SELECT account_name AS "Account Name", pod AS "Pod", score FROM db.m.snapshot'
        self.assertIn('q', holds(f'SELECT t."Pod", SUM(t.score) FROM ({with_pod}) t GROUP BY t."Pod"'))
        self.assertIn('q', holds(f'SELECT SUM(t.score) FROM ({native}) t'))

    def test_a_member_of_a_query_that_is_joined(self):
        accounts = "(SELECT q.\"Name\" AS account_name, q.id FROM (SELECT a.label AS \"Name\", a.id FROM demo.main.accounts a) q) j1"
        unit = {'unit_id': 'source-unit', 'variant_of': 'original-unit', 'warehouse_tables': ['native.scores', 'native.accounts'], 'group_by': ['account_name'],
                'filters': [], 'native_source': {'logical': 'scores', 'sql': 'SELECT 1'},
                'parameters': [{'kind': 'member', 'name': 'account', 'column': 'account_name', 'table': 'native.accounts'}]}

        def held(key, **changes):
            sql = f"SELECT {key}, SUM(t.score) FROM (SELECT s.account_id, s.label AS part, s.score FROM demo.main.scores s) t LEFT JOIN {accounts} ON j1.id = t.account_id GROUP BY {key}"
            return bool(required_filter_holds({'objects': [{'vq_id': 'query-1', 'sql': sql, 'provenance': {'lane': 'bi', 'bi': {'unit_id': 'source-unit'}}}], 'dialect': 'duckdb'},
                                              {'units': [{**unit, **changes}]}))
        self.assertFalse(held('j1.account_name'))
        self.assertFalse(held('UPPER(RTRIM(j1.account_name))'))
        self.assertTrue(held('t.part'), 'grouped by something else')
        self.assertTrue(held('j1.account_name', variant_of=None), 'a page for one account is not a list of all of them')


    def test_only_the_question_that_requires_a_member_is_held(self):
        overview = unit('Overview', 'total')
        detail = unit('Region Detail', 'total', params=(REGION,))
        with tempfile.TemporaryDirectory() as tmp:
            ctx = FakeCtx(Path(tmp), {**FACTS, 'usage': [overview, detail]})
            a2_question_units.body(ctx)

        queries = {'dialect': 'duckdb', 'objects': [
            {'vq_id': widget['container'], 'sql': 'SELECT SUM(amount) FROM db.sch.sales',
             'provenance': {'lane': 'bi', 'bi': {'unit_id': widget['unit_id']}}}
            for widget in (overview, detail)
        ]}
        held = required_filter_holds(queries, ctx.out)
        self.assertEqual(held, {'Region Detail': {'reason': 'required_filter_missing',
                         'detail': 'Its SQL leaves out a filter its tile always applies, on region'}})
