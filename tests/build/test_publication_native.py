"""Regression tests for Analytics publication through ordinary native MCP tools."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace

from test_analytics_reconciliation import mine as context_contracts, metric, query, link
import publication_batches as batches
import publication_followup as native
import publication_receipts as receipts


class PublicationFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.run = self.root / 'run'
        self.ctx = self.run / 'context'
        self.ctx.mkdir(parents=True)
        self.workspace = 'workspace_example'
        self.configure()

    def configure(self, count=1):
        self.metrics = [metric('order-amount')] if count == 1 else [metric(f'amount-{i}') for i in range(count)]
        for i, body in enumerate(self.metrics):
            if count > 1:
                body['definition']['formula'] = f'SUM(demo.orders.amount_{i})'
            source = body['definition']['source']
            source['sql'] = source.pop('table')
        self.queries = [query('paid-order-count')]
        self.links = [link('sql_query', 'paid-order-count', 'order-amount')] if count == 1 else []
        for name, value in (('metrics', self.metrics), ('queries', self.queries), ('links', self.links), ('existing', [])):
            (self.ctx / (name + '.json')).write_text(json.dumps(value), encoding='utf-8')
        (self.ctx / 'candidate-checks.json').write_text(json.dumps({
            'metric:' + body['name']: {'status': 'executed', 'definition_hash': context_contracts.definition_hash(body)}
            for body in self.metrics}), encoding='utf-8')
        (self.run / 'run.json').write_text(json.dumps({'version': 2, 'entrypoint': 'project', 'sources': [], 'source_root': str(self.root)}), encoding='utf-8')
        context_contracts.cmd_check(SimpleNamespace(dir=str(self.ctx)))
        self.metrics = json.loads((self.ctx / 'metrics.json').read_text(encoding='utf-8'))
        self.artifacts = []
        for kind, bodies in (('metric', self.metrics), ('sql_query', self.queries)):
            for body in bodies:
                ident = kind + '_' + body['name'].replace('-', '_')
                self.artifacts.append({**body, 'id': ident, 'workspace_id': self.workspace,
                    'kind': kind, 'is_released': True, 'artifact_status': 'active',
                    'metadata': {'definition': body['definition']},
                    'release': {'release_id': 'rel_' + ident, 'version_id': 'ver_' + ident,
                                'channel': 'latest', 'release_status': 'released', 'is_current': True}})
                self.artifacts[-1].pop('definition', None)

class NativePublicationTest(unittest.TestCase):
    def setUp(self):
        self.fixture = PublicationFixture()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.run = self.fixture.run
        self.workspace = self.fixture.workspace
        self.prepare()

    def prepare(self):
        ctx = self.fixture.ctx
        sources = ['example-source']
        plan_id, _ = batches.publication_identity(workspace_id=self.workspace, sources=sources,
                                                  documents=batches.checked_documents(ctx))
        result = batches.prepare(ctx, {'intent': 'publish', 'sources': sources, 'workspace_id': self.workspace,
                                     'approved_plans': [plan_id]}, self.workspace, sources)
        self.path = Path(result['manifest'])
        self.manifest = native.manifest_data(self.path, self.run, self.workspace)
        self.directory = Path(self.manifest['record_dir'])
        self.directory.mkdir(parents=True, exist_ok=True)

    def test_an_older_approved_plan_cannot_send_an_untested_metric(self):
        (self.fixture.ctx / 'candidate-checks.json').unlink()
        with self.assertRaisesRegex(ValueError, 'current metric before publishing'):
            batches.checked_documents(self.fixture.ctx)

    def test_no_row_and_no_value_from_the_data_goes_along(self):
        path, checks = self.fixture.ctx / 'queries.json', self.fixture.ctx / 'candidate-checks.json'
        query, = json.loads(path.read_text(encoding='utf-8'))
        query['definition']['extensions'] = {'metrics_agent': {'vq_id': 'q', 'evidence': {
            'grain': 'one row per customer', 'witness': {'result': 'pass', 'rows': 2, 'sample': [['Zephyrine Quill', '5040.0']]},
            'observed_values': {'by_column': {'customer_id': [{'value': 'QUILL-7', 'n_users': 4}]}, 'tokens': ['QUILL-7']}}}}
        path.write_text(json.dumps([query]), encoding='utf-8')
        key = 'sql_query:' + query['name']
        metrics = json.loads((self.fixture.ctx / 'metrics.json').read_text(encoding='utf-8'))
        metrics[0]['definition']['examples'] = [{'source': 'authored', 'question': 'How much?', 'sql': 'SELECT 1', 'result': [['Quill', 5040]]}]
        (self.fixture.ctx / 'metrics.json').write_text(json.dumps(metrics), encoding='utf-8')
        checks.write_text(json.dumps({'metric:' + metrics[0]['name']: {'status': 'executed',
                                                                       'definition_hash': context_contracts.definition_hash(metrics[0])},
                                      key: {'status': 'executed', 'definition_hash': context_contracts.definition_hash(query)}}), encoding='utf-8')
        context_contracts.cmd_check(SimpleNamespace(dir=str(self.fixture.ctx)))
        sent = json.dumps(batches.checked_documents(self.fixture.ctx))
        self.assertNotRegex(sent, '(?i)quill')
        self.assertIn('one row per customer', sent)
        body, = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual(context_contracts.definition_hash(body), json.loads(checks.read_text(encoding='utf-8'))[key]['definition_hash'], 'its test still counts')

    def test_records_and_resumes_more_than_150_writes_and_reads(self):
        self.fixture.configure(150)
        self.prepare()
        self.assertGreater(len(self.manifest['calls']), 2)
        self.assertEqual(sum(c['count'] for c in self.manifest['calls'] if c['arguments']['kind'] == 'metric'), 150)
        live = {artifact['name']: artifact for artifact in self.fixture.artifacts}
        for index in range(len(self.manifest['calls'])):
            call = self.claim(index)
            self.capture(call, {'items': [{'index': i, 'ok': True,
                                          'artifact': {'id': live[item['name']]['id'], 'name': item['name']}}
                                         for i, item in enumerate(call['arguments']['items'])]})
        for i in range(len(self.fixture.artifacts)):
            self.capture(self.get(i), self.fixture.artifacts[i])
        command = [sys.executable, native.__file__, '--run-dir', str(self.run), '--manifest',
                   str(self.path), '--workspace', self.workspace, 'status', '--finalize']
        result = json.loads(subprocess.run(command, capture_output=True, text=True, check=True, encoding='utf-8').stdout)
        self.assertEqual(result['artifacts'], 151)
        self.assertEqual(result['unsent_batches'], [])

    def test_a_result_segment_past_its_limit_is_refused_with_a_reason(self):
        segment = self.directory / 'part-00'
        segment.mkdir()
        for i in range(receipts.MAX_FILES_PER_SEGMENT + 1):
            (segment / f'{i:064x}.json').touch()
        command = [sys.executable, native.__file__, '--run-dir', str(self.run), '--manifest',
                   str(self.path), '--workspace', self.workspace, 'status']
        result = subprocess.run(command, capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 2)
        self.assertIn('Too many files in a result segment', json.loads(result.stdout)['reason'])

    def test_one_conflict_among_forty_keeps_the_other_39(self):
        self.fixture.configure(40)
        self.prepare()
        for index, batch in enumerate(self.manifest['calls']):
            if batch['arguments']['kind'] != 'metric':
                continue
            call = self.claim(index)
            rows = [{'index': i, 'ok': True, 'artifact': {
                'id': 'metric_' + item['name'], 'name': item['name']}}
                    for i, item in enumerate(call['arguments']['items'])]
            if index == 0:
                rows[3] = {'index': 3, 'ok': False, 'code': 'conflict', 'error': 'Name already used'}
            self.capture(call, {'items': rows})
        result = self.status()
        self.assertEqual(result['captured_creates'], 39)
        self.assertEqual(len(result['held']), 1)
        self.assertEqual(result['held'][0]['error'], 'Name already used')
        self.assertEqual(result['lookup_calls'], [])

    def test_settles_cut_results_and_plans_only_safe_next_calls(self):
        self.fixture.configure(5)
        self.prepare()
        call = self.claim(0)
        first, conflict = call['arguments']['items'][:2]
        reply = {'created': 4, 'failed': 1, 'items': [
            {'index': 0, 'ok': True, 'artifact': {'id': 'metric_amount_0', 'name': first['name']}},
            {'index': 1, 'ok': False, 'code': 'conflict', 'error': 'taken'},
            {'index': 2, 'ok': False, 'code': 'internal', 'error': 'Try later'}]}
        self.capture(call, [{'type': 'text', 'text': json.dumps(reply)}])
        result = self.status()
        self.assertEqual(result['captured_creates'], 1)
        self.assertEqual([item['name'] for item in result['held']], [conflict['name']])
        self.assertEqual({call['arguments']['name'] for call in result['lookup_calls']},
                         {'amount-2', 'amount-3', 'amount-4'})
        self.assertEqual(result['link_calls'], [])

    def test_all_items_refused(self):
        for index in range(2):
            self.capture(self.claim(index), {'code': 'forbidden',
                'error': 'You do not have permission to perform this action'})
        result = self.status(finalize=True)
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(result['artifacts'], 0)
        self.assertEqual(len(result['held']), 2)
        self.assertTrue(all(row['error'] == 'You do not have permission to perform this action'
                            for row in result['held']))

    def test_native_tool_permission_error_is_a_refusal_not_a_lost_reply(self):
        self.capture(self.claim(0), {'isError': True, 'content': [
            {'type': 'text', 'text': 'You do not have permission to perform this action'}]})
        result = self.status()
        self.assertEqual(result['lookup_calls'], [])
        self.assertEqual(result['held'][0]['code'], 'forbidden')
        self.assertEqual(result['held'][0]['name'], 'order-amount')

    def test_file_batches_use_the_upload_key(self):
        file = native.prepare_file(self.path, self.manifest, 0)
        trident = Path(native.__file__).resolve().parents[2] / 'ask/scripts/trident.py'
        prepared = subprocess.run([sys.executable, str(trident), 'prepare', file['file'], self.workspace],
                                  env={**os.environ, 'TMPDIR': str(self.run)}, capture_output=True, text=True, check=True, encoding='utf-8')
        upload = json.loads(prepared.stdout)
        self.assertEqual(upload['request']['sha256'], file['sha256'])
        self.assertEqual(upload['items'], self.manifest['calls'][0]['count'])
        call = native.claim(self.path, self.manifest, self.directory, 0, upload_key='example-upload')
        arguments = call['arguments']
        self.assertEqual(arguments['items_upload_key'], 'example-upload')
        self.assertIn('items[].artifact.id', arguments['select'])
        self.assertNotIn('items', arguments)
        with self.assertRaisesRegex(ValueError, 'never replay'):
            self.claim(0)

    def test_saved_head_can_be_unreleased(self):
        self.created(0)
        self.created(1)
        for artifact in self.fixture.artifacts:
            request = {'name': 'registry__get_artifact', 'arguments': {'artifact_id': artifact['id']}}
            self.capture(request, {**artifact, 'is_released': False, 'release': None})
        result = self.status()
        self.assertEqual(result['released_readbacks'], 0)
        self.assertEqual(set(result['unreleased']), {'order-amount', 'paid-order-count'})

    def status(self, finalize=False):
        return receipts.assemble(self.run, self.directory, self.workspace, finalize)

    def claim(self, index):
        return native.claim(self.path, self.manifest, self.directory, index, inline=True)

    def capture(self, request, response):
        return native.capture(self.directory, request, response, self.workspace)

    def created(self, index):
        artifact = self.fixture.artifacts[index]
        request = self.claim(index)
        self.assertEqual(set(request['arguments']), {'kind', 'items', 'select'})
        self.capture(request, {'items': [{'index': 0, 'ok': True, 'artifact': artifact}]})

    def get(self, index):
        return {'name': 'registry__get_artifact',
                'arguments': {'artifact_id': self.fixture.artifacts[index]['id'], 'channel': 'latest'}}

    def releases(self):
        for i, artifact in enumerate(self.fixture.artifacts):
            self.capture(self.get(i), artifact)

    def edges(self, outgoing):
        self.capture(self.status()['link_readback_calls'][0], {'incoming': [], 'outgoing': outgoing})

    def test_finishes_with_native_results_and_reuses_existing_links(self):
        self.created(0)
        self.created(1)
        self.assertEqual(self.status()['readback_batches'], [{'calls': [self.get(0), self.get(1)]}])
        self.releases()
        self.assertEqual(self.status()['link_calls'], [])
        self.edges([])
        writes = self.status()['link_calls']
        self.assertEqual(len(writes), 1)
        [link] = writes[0]['arguments']['links']
        self.edges([{'rel_type': link['rel_type'], 'to': {'id': link['subject_id']}, 'attributes': link['attributes']}])
        self.assertEqual(self.status()['link_calls'], [])
        self.assertTrue(self.status(finalize=True)['recorded'])
        self.assertEqual(self.status(finalize=True)['artifacts'], 2)

    def test_native_phase_groups_requests_and_keeps_valid_receipts_after_a_refusal(self):
        command = [sys.executable, native.__file__, '--run-dir', str(self.run), '--manifest',
                   str(self.path), '--workspace', self.workspace]

        def run(*args, payload=None):
            return json.loads(subprocess.run([*command, *args], input=json.dumps(payload),
                                             capture_output=True, text=True, check=True, encoding='utf-8').stdout)

        initial = run('status')
        self.assertEqual(initial['unsent_batches'], [0, 1])
        self.assertEqual(initial['lookup_calls'], [])
        group = run('claim', '--inline', '0', '1')
        self.assertEqual([row['index'] for row in group['requests']], [0, 1])
        scratch = self.directory / 'native-results.json'
        scratch.write_text(json.dumps({'results': [
            {'batch': 0, 'reply': {'isError': True}},
            {'batch': 1, 'reply': {'items': [{'index': 0, 'ok': True, 'artifact': self.fixture.artifacts[1]}]}}
        ]}), encoding='utf-8')
        recorded = run('advance', '--input', str(scratch))
        self.assertEqual(recorded['refused_inputs'], [0])
        self.assertEqual(recorded['captured'], 1)
        self.assertEqual(len(recorded['lookup_calls']), 1)
        self.assertEqual(recorded['verification_batches'][0]['calls'], [
            self.get(1), {'name': 'registry__get_related_artifacts',
                          'arguments': {'artifact_id': self.fixture.artifacts[1]['id']}}])
        self.assertEqual(recorded['link_calls'], [])

    def test_lost_create_reply_requires_lookup_and_never_replays(self):
        self.claim(0)
        with self.assertRaisesRegex(ValueError, 'never replay'):
            self.claim(0)
        self.created(1)
        [lookup] = self.status()['lookup_calls']
        self.capture(lookup, {'items': [self.fixture.artifacts[0]]})
        self.assertEqual(self.status()['lookup_calls'], [])
        self.assertIn(self.get(0), self.status()['readback_calls'])
        self.releases()
        self.assertEqual(self.status()['released_readbacks'], 2)

    def test_file_dispatch_waits_for_the_previous_batch_lookup(self):
        self.claim(0)
        command = [sys.executable, native.__file__, '--run-dir', str(self.run), '--manifest',
                   str(self.path), '--workspace', self.workspace, 'file', '1']
        blocked = subprocess.run(command, capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(blocked.returncode, 2)
        self.assertIn('Look up unknown outcomes', json.loads(blocked.stdout)['reason'])
        [lookup] = self.status()['lookup_calls']
        self.capture(lookup, {'items': []})
        ready = subprocess.run(command, capture_output=True, text=True, check=True, encoding='utf-8')
        self.assertTrue(Path(json.loads(ready.stdout)['file']).is_file())

    def test_partial_batch_keeps_success_and_retries_only_missing_read(self):
        self.created(0)
        self.created(1)
        calls = [self.get(0), self.get(1)]
        results = [{'name': 'registry__get_artifact', 'resultType': 'complete', 'isError': False,
                    'content': [{'type': 'text', 'text': json.dumps(self.fixture.artifacts[0])}]},
                   {'name': 'registry__get_artifact', 'resultType': 'complete', 'isError': True,
                    'content': [{'type': 'text', 'text': '{}'}]}]
        self.assertEqual(self.capture({'name': 'mcp__call_read_tools', 'arguments': {'calls': calls}}, {'results': results}),
                         {'captured': 1, 'pending': 1})
        self.assertEqual(self.status()['readback_calls'], [self.get(1)])

    def test_conflict_is_held_and_cannot_create_a_link(self):
        self.created(0)
        self.capture(self.claim(1), {'items': [{'index': 0, 'ok': False, 'code': 'conflict'}]})
        self.capture(self.get(0), self.fixture.artifacts[0])
        result = self.status(finalize=True)
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(result['artifacts'], 1)
        self.assertEqual(len(result['held_links']), 1)
        self.assertEqual(result['link_calls'], [])
        self.assertEqual(result['lookup_calls'], [])
        state = json.loads((self.run / 'progress.json').read_text(encoding='utf-8'))
        self.assertEqual(state['status'], 'complete-with-held-items')

    def test_cannot_dispatch_after_the_approved_definition_changes(self):
        path = self.fixture.ctx / 'metrics.json'
        value = json.loads(path.read_text(encoding='utf-8'))
        value[0]['description'] += ' Changed.'
        path.write_text(json.dumps(value), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'changed after approval'):
            native.manifest_data(self.path, self.run, self.workspace)

    def test_reuse_requires_release_proof_and_prepares_zero_writes(self):
        (self.fixture.ctx / 'existing.json').write_text(json.dumps(
            [{**row, 'definition': row['metadata']['definition']} for row in self.fixture.artifacts]), encoding='utf-8')
        context_contracts.cmd_check(SimpleNamespace(dir=str(self.fixture.ctx)))
        self.prepare()
        self.assertEqual(self.manifest['calls'], [])
        self.assertEqual(self.status()['readback_calls'], [self.get(0), self.get(1)])
