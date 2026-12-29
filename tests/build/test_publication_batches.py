"""Local bulk publication transport, using synthetic definitions and no network."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / 'skills/build/scripts'
sys.path.insert(0, str(SCRIPTS))
import publication_batches as batches


def query(index=0):
    return {'name': 'query-' + str(index), 'display_name': 'Example query', 'source_id': 'example-query-' + str(index),
            'definition': {'spec_version': '1.0-draft.1', 'dialect': 'sqlite',
                           'question': 'How many orders are there?', 'sql': 'SELECT\n  COUNT(*)\nFROM example_orders'}}


class PublicationBatches(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.auth = {'intent': 'publish', 'workspace_id': 'workspace_example', 'sources': ['example-source']}

    def context(self, count=40):
        documents = {'metrics': [], 'queries': [query(i) for i in range(count)], 'links': [],
                     'plan': {'metrics': [], 'links': [], 'queries': [
                         {'source_id': query(i)['source_id'], 'action': 'create', 'ok': True, 'match_id': None}
                         for i in range(count)]}}
        self.write(documents)
        self.approve(documents)
        return documents

    def approve(self, documents):
        """The user's yes to this exact plan, as the skill records it."""
        identity, _ = batches.publication_identity(workspace_id='workspace_example',
            sources=['example-source'], documents=documents)
        self.auth['approved_plans'] = [identity]

    def write(self, documents):
        for name, value in documents.items():
            (self.root / (name + '.json')).write_text(json.dumps(value), encoding='utf-8')

    def prepare(self):
        return batches.prepare(self.root, self.auth, 'workspace_example', ['example-source'])

    def test_forty_definitions_use_two_files_and_keep_the_native_payload_exact(self):
        documents = self.context()
        result = self.prepare()
        self.assertEqual([call['count'] for call in result['calls']], [25, 15])
        published = []
        for call in result['calls']:
            arguments = call['arguments']
            self.assertNotIn('SELECT', json.dumps(call))
            self.assertEqual(arguments['kind'], 'sql_query')
            self.assertEqual(set(arguments), {'kind'})
            payload = (Path(result['manifest']).parent / call['items_file']).read_bytes()
            self.assertEqual(hashlib.sha256(payload).hexdigest(), call['sha256'])
            published.extend(json.loads(payload)['items'])
        self.assertEqual(published, [{**q, 'workspace_id': 'workspace_example'} for q in documents['queries']])
        self.assertEqual(result, self.prepare())

    def test_a_plan_of_an_earlier_version_sends_no_rows(self):
        # Its batches were written before the rows were left out, and were already approved.
        documents = self.context(1)
        documents['queries'][0]['definition']['extensions'] = {'metrics_agent': {'evidence': {'witness': {'sample': [['example_row', 17]]}}}}
        self.write(documents)
        self.approve(documents)
        with self.assertRaisesRegex(ValueError, 'rows of data'):
            self.prepare()
        import publication_followup as followup
        documents['plan']['queries'][0]['action'] = 'revise'
        self.write(documents)
        self.approve(documents)
        with self.assertRaisesRegex(ValueError, 'rows of data'):
            self.prepare()
        folder = self.root / 'publish-batches'
        folder.mkdir(exist_ok=True)
        payload = batches.encode({'items': documents['queries']})
        sha = hashlib.sha256(payload).hexdigest()
        (folder / f'sql_query-{sha}.json').write_bytes(payload)
        manifest = {'calls': [{'arguments': {'kind': 'sql_query'}, 'items_file': f'sql_query-{sha}.json', 'sha256': sha, 'count': 1}]}
        with self.assertRaisesRegex(ValueError, 'rows of data'):
            followup.batch_request(folder / 'plan-x.json', manifest, 0)

    def test_drafts_changed_scope_and_revisions_are_not_bulk_created(self):
        docs = self.context(3)
        for row, action in zip(docs['plan']['queries'], ('revise', 'reuse', 'create')):
            row['action'] = action
        self.write(docs)
        with self.assertRaises(ValueError):
            self.prepare()  # The changed plan, with its revision, is not yet approved.
        self.approve(docs)
        result = self.prepare()
        self.assertEqual(result['deferred']['revise'], 1)
        self.assertEqual(result['deferred']['reuse'], 1)
        self.assertEqual(result['calls'][0]['source_ids'], ['example-query-2'])
        self.auth['intent'] = 'draft'
        with self.assertRaises(ValueError):
            self.prepare()

    def test_oversize_definition_and_omitted_plan_body_are_refused(self):
        docs = self.context(1)
        docs['queries'][0]['description'] = 'x' * (250 * 1024)
        self.write(docs)
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertFalse((self.root / 'publish-batches').exists())
        docs = self.context(1)
        docs['plan']['queries'] = []
        self.write(docs)
        with self.assertRaises(ValueError):
            self.prepare()

    def test_manual_approval_is_bound_to_the_exact_bodies_and_engine_holds_are_required(self):
        docs = self.context(1)
        identity, _ = batches.publication_identity(workspace_id='workspace_example',
            sources=['example-source'], documents=docs)
        self.auth.update(mode='ask', approved_plans=[identity])
        self.assertEqual(len(self.prepare()['calls']), 1)
        docs['queries'][0]['description'] = 'A changed definition needs review.'
        self.write(docs)
        with self.assertRaises(ValueError):
            self.prepare()
        self.auth.update(mode='auto')
        (self.root / 'metrics-source.json').write_text(json.dumps({'module': 'metrics'}), encoding='utf-8')
        with self.assertRaises(ValueError):
            self.prepare()
