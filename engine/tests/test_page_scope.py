"""A person who picks some pages of a report gets those pages only.

The report is fetched before the pick, and the run's settings cannot change once it has started, so the pick is its own
record, `page_scope.json` in the run's folder. A2 leaves the other pages' tiles out, keeping the pages the chosen tiles
drill through to or show as tooltips.
"""
import argparse
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / 'src'
sys.path.insert(0, str(ENGINE))

DEPENDENCIES = all(importlib.util.find_spec(n) for n in ('sqlglot', 'yaml', 'jsonschema'))
if DEPENDENCIES:
    from metrics_agent import readers
    from metrics_agent.lib import artifacts, page_scope, policy  # noqa: E402
    from metrics_agent.plugs.readers import powerbi  # noqa: E402
    from metrics_agent.stages import a2_question_units as a2, a3_translate as a3  # noqa: E402


def unit(page, visual, *, measures=('Total Sales',), columns=(), params=(), links=()):
    return {'unit_id': f'powerbi::Sales::{page}::{visual}', 'container': page, 'container_kind': 'page',
            'dashboards': [{'name': page, 'title': page, 'position': 0}], 'visual_id': visual,
            'visual_type': 'card', 'title': visual, 'measures': list(measures), 'columns': list(columns),
            'column_tables': ['sales' for _ in columns], 'filters': [], 'sort': None, 'top_n': None,
            'parameters': [dict(p) for p in params], 'subtitle': None, 'description': None,
            'number_format': None, 'axis_titles': {}, 'tooltip': None, 'reference_lines': [],
            'conditional_formatting': [], 'source_fragments': {'widget': None, 'dashboard': None, 'prose': [page]},
            **({'links': list(links)} if links else {})}


REGION = {'name': 'p1', 'kind': 'member', 'column': 'region', 'table': 'sales', 'keeps_filters': True}
PRODUCT = {'name': 'p2', 'kind': 'member', 'column': 'product', 'table': 'sales', 'keeps_filters': True}
# Eight tiles on five pages: Overview names a tooltip page, and shows the region that Region
# Detail's drillthrough is bound to, which alone does not bring that page in (the person's
# pick decides, 2026-11-23); Product Drill is a drillthrough nothing on Overview opens.
USAGE = [unit('Overview', 'v1', columns=('Region',)), unit('Overview', 'v2', links=('Margin Tip',)),
         unit('Region Detail', 'd1', columns=('Region',), params=(REGION,)),
         unit('Margin Tip', 't1'), unit('Job Costs', 'c1'), unit('Job Costs', 'c2'),
         unit('Product Drill', 'p1', params=(PRODUCT,)), unit('Product Drill', 'p2', params=(PRODUCT,))]


def record(*pages, every=False):
    return {'contract_version': '1.0', 'pages': list(pages), 'all': every}


@unittest.skipUnless(DEPENDENCIES, 'needs the metrics engine dependencies')
class Matching(unittest.TestCase):
    def test_picked_pages_keep_their_tiles_and_the_pages_those_tiles_name(self):
        kept, dropped, scope = page_scope.apply(USAGE, record('Overview'))
        self.assertEqual({u['container'] for u in kept}, {'Overview', 'Margin Tip'})
        self.assertEqual(scope['chosen'], ['Overview'])
        self.assertEqual({(s['page'], s['why']) for s in scope['supporting']}, {('Margin Tip', 'linked')})
        self.assertEqual({d['unit_id'].split('::')[2] for d in dropped}, {'Region Detail', 'Job Costs', 'Product Drill'})
        self.assertTrue(all(d['reason'] == 'not_on_chosen_pages' and 'was not picked' in d['detail'] for d in dropped))
        self.assertEqual(sorted((x['page'], x['units']) for x in scope['left_out']),
                         [('Job Costs', 2), ('Product Drill', 2), ('Region Detail', 1)])
        artifacts.validate({'contract_version': '1.0', 'vendor': 'powerbi', 'units': [], 'dropped': dropped,
                            'page_scope': scope}, 'question_units.schema.json')

    def test_every_page_changes_nothing(self):
        self.assertEqual(page_scope.apply(USAGE, None), (USAGE, [], None))
        kept, dropped, scope = page_scope.apply(USAGE, record(every=True))
        self.assertEqual((kept, dropped, scope['applied']), (USAGE, [], False))
        self.assertEqual(page_scope.digest(record(every=True)), page_scope.digest(None))

    def test_a_name_with_other_case_or_spacing_still_matches(self):
        for name in ('job costs', '  JOB  COSTS ', 'Job_Costs', "'Job Costs'"):
            with self.subTest(name=name):
                kept, _dropped, scope = page_scope.apply(USAGE, record(name))
                self.assertEqual({u['container'] for u in kept}, {'Job Costs'})
                self.assertEqual((scope['chosen'], scope['unmatched']), (['Job Costs'], []))
        self.assertEqual(page_scope.digest(record('job costs')), page_scope.digest(record('JOB_COSTS')))

    def test_a_pick_naming_no_page_filters_nothing_and_says_so(self):
        kept, dropped, scope = page_scope.apply(USAGE, record('Coverage'))
        self.assertEqual((kept, dropped, scope['applied']), (USAGE, [], False))
        self.assertIn("No page of this report is called 'Coverage'", scope['note'])
        self.assertIn('Overview', scope['note'])
        kept, _dropped, scope = page_scope.apply(USAGE, record('Job Costs', 'Coverage'))
        self.assertEqual(len(kept), 2)
        self.assertEqual(scope['unmatched'], ['Coverage'])
        self.assertIn("No page is called 'Coverage'", scope['note'])

    def test_the_reader_names_tooltip_and_drillthrough_pages_but_not_navigation(self):
        names = {'tip_page': 'Margin Tip', 'drill': 'Region Detail', 'other': 'Job Costs'}
        lit = lambda v: {'expr': {'Literal': {'Value': f"'{v}'"}}}  # noqa: E731
        visual = {'visual': {'visualContainerObjects': {
            'visualTooltip': [{'properties': {'type': lit('ReportPage'), 'section': lit('tip_page')}}],
            'visualLink': [{'properties': {'drillthroughSection': lit('drill'), 'navigationSection': lit('other')}}]}}}
        self.assertEqual(sorted(powerbi._page_links(visual, names)), ['Margin Tip', 'Region Detail'])
        self.assertEqual(powerbi._page_links({'section': lit('nowhere')}, names), [])


class FakeCtx:
    """What A2's body reads and writes, with each artifact held to its schema."""

    def __init__(self, run, facts):
        self.run, self.facts, self.out, self.counts, self.said = Path(run), facts, None, {}, []
        self.policy = policy.load(None)
        self.entry = argparse.Namespace(inputs=[], outputs=[])

    def read(self, name, schema=None):
        return {'run_inputs.json': {}, 'bi_facts.json': self.facts}[name]

    def write(self, name, data, schema):
        artifacts.validate(data, schema, what=name)
        self.out = data

    def count(self, **kw):
        self.counts.update(kw)

    def say(self, msg):
        self.said.append(msg)

    def note_input_path(self, path):
        self.entry.inputs.append(str(path))


FACTS = {'contract_version': '1.0', 'vendor': 'powerbi', 'source_file': 'model', 'model_name': 'Sales',
         'tables': [{'name': 'db.sch.sales', 'logical_name': 'sales', 'source_lineage': {'object': 'db.sch.sales'},
                     'columns': [{'name': n, 'source_column': n} for n in ('region', 'product', 'amount')]}],
         'measures': [{'name': 'Total Sales', 'formula': 'SUM(sales[amount])', 'formula_language': 'dax',
                       'home_table': 'sales'}],
         'relationships': [], 'usage': USAGE, 'assets': [], 'parameters': []}


@unittest.skipUnless(DEPENDENCIES, 'needs the metrics engine dependencies')
class QuestionUnits(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run = Path(tmp.name)

    def build(self):
        ctx = FakeCtx(self.run, json.loads(json.dumps(FACTS)))
        a2.body(ctx)
        return ctx

    def test_a_bad_widget_does_not_stop_question_units(self):
        broken = USAGE[0]['unit_id']
        original = a2._visual_calc_measures

        def visual_measures(widget):
            if widget['unit_id'] == broken:
                raise RuntimeError('private widget data')
            return original(widget)

        with mock.patch.object(a2, '_visual_calc_measures', side_effect=visual_measures):
            ctx = self.build()
        self.assertEqual({u['unit_id'] for u in ctx.out['units']},
                         {u['unit_id'] for u in USAGE[1:]})
        [refusal] = ctx.out['dropped']
        self.assertEqual(refusal['unit_id'], broken)
        self.assertEqual(refusal['detail'], 'Question could not be built (RuntimeError).')

    def test_a_bad_question_does_not_stop_translation(self):
        ctx = self.build()
        units = ctx.out
        ctx.args = argparse.Namespace(recompile=False, rules=None)
        inputs = {'run_inputs.json': {'dialect': 'duckdb'}, 'bi_facts.json': ctx.facts,
                  'question_units.json': units}
        ctx.read = lambda name, schema: inputs[name]
        outputs = {}

        def write(name, data, schema):
            artifacts.validate(data, schema, what=name)
            outputs[name] = data

        ctx.write = write
        reader = readers.compiler('powerbi')
        original = reader.compile_unit
        broken = USAGE[0]['unit_id']

        def compile_unit(widget, *args, **kwargs):
            if widget['unit_id'] == broken:
                raise RuntimeError('private widget data')
            return original(widget, *args, **kwargs)

        with mock.patch.object(readers, 'compiler', return_value=reader), mock.patch.object(
                reader, 'compile_unit', side_effect=compile_unit):
            a3.body(ctx)
        report = json.loads((self.run / 'a3_compile_report.json').read_text())
        [refusal] = report['refused']
        self.assertEqual(refusal['unit_id'], broken)
        self.assertEqual(refusal['reason'], 'Question could not be translated (RuntimeError).')
        ids = {q['provenance']['bi']['unit_id'] for q in outputs['bi_candidates.json']['candidates']}
        self.assertIn(USAGE[1]['unit_id'], ids)
        self.assertNotIn(broken, ids)

        with mock.patch.object(a3._rules, 'load_many', side_effect=FileNotFoundError('rules')):
            with self.assertRaises(FileNotFoundError):
                a3.body(ctx)

    def test_only_the_chosen_pages_and_their_supporting_pages_reach_generation(self):
        self.build()   # the report read whole first, as the fetch does before the pick
        self.assertTrue(any('Job_Costs' in p.name for p in (self.run / 'fragments').iterdir()))
        artifacts.write(self.run, 'page_scope.json', record('overview'), 'page_scope.schema.json')
        ctx = self.build()
        self.assertEqual({u['unit_id'].split('::')[2] for u in ctx.out['units']},
                         {'Overview', 'Margin Tip'})
        self.assertEqual(ctx.out['page_scope']['chosen'], ['Overview'])
        self.assertEqual(sum(d['reason'] == 'not_on_chosen_pages' for d in ctx.out['dropped']), 5)
        self.assertEqual(ctx.counts['page_scope'], page_scope.digest(record('Overview')))
        self.assertEqual(ctx.counts['out_of_scope'], 5)
        self.assertTrue(any('left out' in s for s in ctx.said))
        # Only the kept units' fragments stay: a page picked away leaves none behind.
        self.assertFalse(any('Job_Costs' in p.name for p in (self.run / 'fragments').iterdir()))

    def test_every_page_builds_every_tile_as_before(self):
        ctx = self.build()
        self.assertEqual(len(ctx.out['units']), len(USAGE))
        self.assertNotIn('page_scope', ctx.out)
        self.assertEqual((ctx.counts['page_scope'], 'out_of_scope' in ctx.counts), ('none', False))
        artifacts.write(self.run, 'page_scope.json', record(every=True), 'page_scope.schema.json')
        ctx = self.build()
        self.assertEqual(len(ctx.out['units']), len(USAGE))
        self.assertFalse(ctx.out['page_scope']['applied'])

    def test_a_pick_naming_no_page_builds_every_tile_and_records_why(self):
        artifacts.write(self.run, 'page_scope.json', record('Coverage'), 'page_scope.schema.json')
        ctx = self.build()
        self.assertEqual(len(ctx.out['units']), len(USAGE))
        self.assertIn("No page of this report is called 'Coverage'", ctx.out['page_scope']['note'])
        self.assertTrue(any("called 'Coverage'" in s for s in ctx.said))


if __name__ == '__main__':
    unittest.main()
