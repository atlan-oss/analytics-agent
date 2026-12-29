import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
TOOLKIT = ROOT / 'skills/analytics-toolkit/scripts/toolkit.py'


class SavedSkillNames(unittest.TestCase):
    def test_a_stale_demo_job_cannot_overwrite_progress(self):
        with patch.object(sys, 'path', [str(TOOLKIT.parent), *sys.path]), tempfile.TemporaryDirectory() as folder:
            from kit.job import FlowError, load_job, save_job

            saved = Path(folder) / '.atlan-analytics/demo-job.json'
            saved.parent.mkdir()
            saved.write_text(json.dumps({'name': 'demo', 'flow': str(ROOT / 'skills/demo/flow.json'),
                                         'picks': {}, 'answers': []}), encoding='utf-8')
            first, stale = load_job(folder), load_job(folder)
            first['answers'].append('First question')
            save_job(folder, first)
            first['answers'].append('Second question')
            save_job(folder, first)
            stale['answers'].append('Stale question')
            with self.assertRaisesRegex(FlowError, 'This demo went on in another chat'):
                save_job(folder, stale)
            self.assertEqual(['First question', 'Second question'], load_job(folder)['answers'])

    def test_a_demo_job_replaces_the_file_after_a_complete_write(self):
        with patch.object(sys, 'path', [str(TOOLKIT.parent), *sys.path]), tempfile.TemporaryDirectory() as folder:
            from kit.job import save_job

            saved = Path(folder) / '.atlan-analytics/demo-job.json'
            save_job(folder, {'name': 'demo', 'answers': ['First question']})
            previous = saved.read_bytes()
            with patch('os.replace', side_effect=OSError('interrupted replacement')):
                with self.assertRaisesRegex(OSError, 'interrupted replacement'):
                    save_job(folder, {'name': 'demo', 'revision': 1, 'answers': ['Second question']})
            self.assertEqual(previous, saved.read_bytes())

    def test_a_saved_demo_opens_resumes_and_records_an_answer(self):
        for previous in ('checkout', 'retired-plugin'):
            with self.subTest(previous=previous), tempfile.TemporaryDirectory() as folder:
                project = Path(folder)
                old_skill = project / previous / 'skills/analytics-demo'
                saved = project / '.atlan-analytics/demo-job.json'
                saved.parent.mkdir()
                saved.write_text(json.dumps({
                    'name': 'demo', 'flow': str(old_skill / 'flow.json'), 'samples': str(old_skill / 'assets'), 'dataset': 'yard',
                    'picks': {'demo.setup.pick_demo': 'yard'}, 'answers': [],
                }), encoding='utf-8')

                def run(*args, ready=False):
                    command = [str(TOOLKIT)]
                    if ready:
                        command = ['-c', '''
import sys
from pathlib import Path
from unittest.mock import patch

script = Path(sys.argv[1])
sys.path.insert(0, str(script.parent))
import toolkit
with patch.object(toolkit.locked_runtime, "check_ready", return_value=None):
    sys.exit(toolkit.main(sys.argv[2:]))
''', str(TOOLKIT)]
                    result = subprocess.run([sys.executable, *command, '--folder', folder, *args],
                                            cwd=ROOT, text=True, capture_output=True, encoding='utf-8')
                    self.assertEqual(0, result.returncode, result.stdout + result.stderr)
                    reply = json.loads(result.stdout)
                    self.assertNotIn(reply.get('status'), {'error', 'refused'}, reply)
                    return reply

                opened = run('job', 'state')
                self.assertEqual('demo.setup.ready_to_build', opened['state']['next_question'])
                demo = ROOT / 'skills/demo'
                resumed = run('job', 'start', '--flow', str(demo / 'flow.json'), '--samples', str(demo / 'assets'), ready=True)
                self.assertEqual('resumed', resumed['status'])
                self.assertEqual(opened['state']['next_question'], resumed['state']['next_question'])
                answered = run('answer', 'record', '--question', 'What were sales?')
                self.assertEqual('What were sales?', answered['recorded'])
                reopened = run('job', 'state')
                self.assertEqual('demo.ask.after_answer', reopened['state']['next_question'])
                self.assertEqual(['What were sales?'], json.loads(saved.read_text(encoding='utf-8'))['answers'])
