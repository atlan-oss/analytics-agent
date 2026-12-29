"""What a change is tested with on GitHub: nothing that it can affect is left out, and nothing left out counts as passed by mistake."""
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import ci  # noqa: E402

ALL, NONE = {'engine': True, 'build': True}, {'engine': False, 'build': False}
BUILD = {'engine': False, 'build': True}


class ByName(unittest.TestCase):
    def test_the_engine_its_release_tool_and_these_tests_need_everything(self):
        for path in ('engine/src/core.py', 'engine/README.md', 'engine/a-new-file', 'tools/release_engine.py', 'tools/ci.py', '.github/workflows/ci.yml'):
            with self.subTest(path):
                self.assertEqual(ALL, ci.slow_jobs([path]))

    def test_the_plugin_and_any_unknown_file_need_the_build(self):
        for path in ('skills/ask/scripts/answer.py', 'skills/ask/README.md', 'hooks/new.sh', 'Makefile', 'uv.lock', 'tests/test_new.py', 'a-new-file', 'NEW.md',
                     'docs/new.md', '.github/workflows/publish.yml', 'skills/logo.png', 'changelog.d.py'):
            with self.subTest(path):
                self.assertEqual(BUILD, ci.slow_jobs([path]))

    def test_texts_and_pictures_need_neither(self):
        for path in ('README.md', 'PRIVACY.md', 'CHANGELOG.md', 'CONTRIBUTING.md', 'AGENTS.md', 'SECURITY.md', 'changelog.d/b.md', 'assets/logo.svg', 'assets/new.png',
                     '.github/ISSUE_TEMPLATE/bug.yml', '.github/CODEOWNERS', '.github/pull_request_template.md'):
            with self.subTest(path):
                self.assertEqual(NONE, ci.slow_jobs([path]))
        self.assertEqual(BUILD, ci.slow_jobs(['README.md', 'skills/ask/scripts/answer.py']), 'one file that matters is enough')
        self.assertEqual(NONE, ci.slow_jobs([]), 'an empty change')

    def test_no_build_test_reads_a_text_at_the_root(self):
        """It would not run when that text changes. Such a test belongs in tests/, for example in test_skill_guides.py."""
        reads = re.compile(r'''(?:ROOT|PLUGIN|REPO)\w*\s*/\s*['"](?:%s)['"]''' % '|'.join(map(re.escape, ci.TEXTS)))
        found = [f'{path.name}: {match[0]}' for path in (ROOT / 'tests/build').rglob('*.py') for match in reads.finditer(path.read_text(encoding='utf-8'))]
        self.assertEqual([], found)


class Repository(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.git('init', '-q', '-b', 'main')
        for path, text in {'README.md': 'a\n', 'PRIVACY.md': 'a\n', 'CHANGELOG.md': 'a\n', 'changelog.d/a.md': 'a\n', 'assets/logo.svg': 'a',
                           'engine/src/core.py': 'a = 1\n', 'engine/README.md': 'a\n', 'skills/ask/scripts/answer.py': 'a = 1\n', 'skills/ask/README.md': 'a\n',
                           '.github/workflows/ci.yml': 'a\n', '.github/ISSUE_TEMPLATE/bug.yml': 'a\n', 'tools/release_engine.py': 'a = 1\n', 'tools/ci.py': 'a = 1\n',
                           **{path: '{"name": "a",\n "version": "1.0.0"}\n' for path in ci.release.MANIFESTS}}.items():
            self.write(path, text)
        self.first = self.commit()

    def git(self, *args):
        return subprocess.run(['git', '-c', 'user.name=a', '-c', 'user.email=a@example.com', '-c', 'commit.gpgsign=false', '-c', f'core.hooksPath={os.devnull}', *args],
                              cwd=self.root, check=True, capture_output=True, encoding='utf-8').stdout.strip()

    def write(self, path, text):
        (self.root / path).parent.mkdir(parents=True, exist_ok=True)
        (self.root / path).write_text(text, encoding='utf-8')

    def commit(self):
        self.git('add', '-A')
        self.git('commit', '-q', '--allow-empty', '-m', 'a')
        return self.git('rev-parse', 'HEAD')


class WhatAChangeNeeds(Repository):
    def after(self, **files):
        """What is needed after a change to these files alone. None deletes one."""
        self.git('reset', '-q', '--hard', self.first)
        for path, text in files.items():
            if text is None:
                (self.root / path).unlink()
            else:
                self.write(path, text)
        self.commit()
        return ci.needed(self.root, self.first)

    def test_a_release_that_only_sets_the_version_needs_neither(self):
        manifest = '{"name": "a",\n "version": "1.1.0"}\n'
        release = {**{path: manifest for path in ci.release.MANIFESTS}, 'CHANGELOG.md': 'new\n', 'changelog.d/a.md': None}
        self.assertEqual(NONE, self.after(**release))
        self.assertEqual(BUILD, self.after(**release, **{'uv.lock': 'another engine\n'}))
        for text in (manifest.replace('"a"', '"b"'), 'no JSON', '[]'):
            with self.subTest(text):
                self.assertEqual(BUILD, self.after(**{**release, 'plugin.json': text}))
        self.assertEqual(BUILD, self.after(**{**release, 'plugin.json': None}), 'a manifest that is gone')

    def test_a_deleted_and_a_moved_file_count_where_they_were(self):
        self.assertEqual(ALL, self.after(**{'engine/src/core.py': None}))
        self.assertEqual(BUILD, self.after(**{'skills/ask/scripts/answer.py': None}))
        self.assertEqual(ALL, self.after(**{'engine/src/core.py': None, 'assets/core.svg': 'a = 1\n'}), 'moved out of the engine')
        self.assertEqual(BUILD, self.after(**{'README.md': None, 'skills/README.md': 'a\n'}), 'moved into the plugin')

    def test_names_that_git_would_quote_are_read_as_they_are(self):
        self.assertEqual(ALL, self.after(**{'engine/caf\u00e9 "a".py': 'new\n'}))

    def test_without_something_to_compare_with_everything_runs(self):
        for base in ('', None, '0' * 40, 'f' * 40, '--help'):
            with self.subTest(base):
                self.assertEqual(ALL, ci.needed(self.root, base))


class WhatItComparesWith(Repository):
    def setUp(self):
        super().setUp()
        self.runs, self.asked = {}, []

    def api(self, path):
        self.asked.append(path)
        if self.runs is None:
            raise ci.release.Refused('no answer')
        return {'workflow_runs': [{'status': 'completed' if result else 'in_progress', 'conclusion': result}
                                  for result in self.runs.get(path.rpartition('head_sha=')[2], [])]}

    def base(self, event, given=''):
        return ci.base(self.root, event, given, self.api)

    def test_a_pull_request_with_its_base(self):
        self.assertEqual('abc', self.base('pull_request', 'abc'))
        self.assertEqual([], self.asked)

    def test_main_with_the_last_commit_that_passed(self):
        """A release only sets a version. It must not go out because its own short round passed on top of one that failed."""
        code, release = self.commit(), self.commit()
        self.assertEqual(release, self.git('rev-parse', 'HEAD'))
        self.runs = {self.first: ['success'], code: ['success']}
        self.assertEqual(code, self.base('push'))
        for result in (['failure'], ['cancelled'], [None], []):
            with self.subTest(result):
                self.runs[code] = result
                self.assertEqual(self.first, self.base('push'))
        self.runs[code] = ['failure', 'success']
        self.assertEqual(code, self.base('push'), 'run again, and passed')
        self.assertTrue(all('branch=main&event=push&head_sha=' in path for path in self.asked))

    def test_with_nothing_that_passed_or_no_answer_there_is_no_base(self):
        self.commit()
        self.assertIsNone(self.base('push'))
        self.runs = None
        self.assertIsNone(self.base('push'))

    def test_the_weekly_round_and_the_button_run_everything(self):
        for event in ('schedule', 'workflow_dispatch', 'something new', ''):
            self.assertIsNone(self.base(event, self.first))


class TheVerdict(unittest.TestCase):
    def needs(self, engine='yes', build='yes', scope='success', **results):   # results: engine_result='failure'
        found = {name: {'result': results.get(name.replace('-', '_') + '_result', 'success' if {'engine': engine, 'build': build}.get(why, 'yes') == 'yes' else 'skipped'),
                        'outputs': {}} for name, why in ci.JOBS.items()}
        return {'scope': {'result': scope, 'outputs': {'engine': engine, 'build': build}}, **found}

    def test_everything_passed_or_was_said_not_to_be_needed(self):
        for engine, build in (('yes', 'yes'), ('no', 'yes'), ('no', 'no')):
            with self.subTest(engine=engine, build=build):
                self.assertEqual([], ci.missing(self.needs(engine, build)))

    def test_a_job_that_was_skipped_without_a_word_is_red(self):
        for name in ci.JOBS:
            for result in ('skipped', 'failure', 'cancelled', '', None):
                with self.subTest(name, result=result):
                    self.assertTrue(ci.missing(self.needs(**{name.replace('-', '_') + '_result': result})))

    def test_a_job_that_was_not_needed_and_failed_all_the_same_is_red(self):
        self.assertTrue(ci.missing(self.needs('no', 'no', engine_result='failure')))

    def test_without_a_clear_word_from_the_first_job_it_is_red(self):
        for scope in ('failure', 'skipped', 'cancelled', ''):
            self.assertTrue(ci.missing(self.needs('no', 'no', scope)))
        for word in ('', None, 'maybe', 'NO', 'false'):
            with self.subTest(word):
                needs = self.needs('no', 'no')
                needs['scope']['outputs']['engine'] = word
                self.assertTrue(ci.missing(needs))
        needs = self.needs('no', 'no')
        del needs['scope']['outputs']['build']
        self.assertTrue(ci.missing(needs))

    def test_a_job_that_nobody_knows_or_that_is_not_there_is_red(self):
        for name in (*ci.JOBS, 'scope'):
            needs = self.needs()
            del needs[name]
            self.assertTrue(ci.missing(needs), name)
        self.assertTrue(ci.missing({**self.needs(), 'new': {'result': 'success', 'outputs': {}}}))
        self.assertTrue(ci.missing({}))

    def test_the_command_says_it_with_its_exit_code(self):
        for needs, code in ((json.dumps(self.needs()), 0), (json.dumps(self.needs('no', 'no', 'failure')), 1), ('', 1), ('[]', 1)):
            with self.subTest(needs[:30]):
                done = subprocess.run([sys.executable, str(ROOT / 'tools/ci.py'), 'verdict'], input='', capture_output=True, encoding='utf-8',
                                      env={**os.environ, 'NEEDS': needs})
                self.assertEqual(code, done.returncode, done.stdout + done.stderr)


class TheWorkflow(unittest.TestCase):
    """ci.yml and tools/ci.py each say which jobs there are. Read as text, because Python has no YAML of its own."""
    def setUp(self):
        text = (ROOT / '.github/workflows/ci.yml').read_text(encoding='utf-8').partition('\njobs:\n')[2]
        found = re.split(r'^  ([\w-]+):\n', text, flags=re.M)
        self.jobs = dict(zip(found[1::2], found[2::2]))

    def test_the_last_job_waits_for_all_that_are_known_and_always_runs(self):
        waits = re.search(r'^    needs: \[(.+)\]$', self.jobs['test'], re.M)[1].split(', ')
        self.assertEqual({'scope', *ci.JOBS}, set(waits))
        self.assertEqual({'scope', 'check', 'test', *ci.JOBS}, set(self.jobs))
        self.assertRegex(self.jobs['test'], r'(?m)^    if: always\(\)$')
        self.assertIn('NEEDS: ${{ toJSON(needs) }}', self.jobs['test'])

    def test_each_job_is_left_out_for_the_reason_that_the_verdict_knows(self):
        for name, why in ci.JOBS.items():
            with self.subTest(name):
                self.assertEqual([f"needs.scope.outputs.{why} == 'yes'"] if why else [], re.findall(r'^    if: (.+)$', self.jobs[name], re.M))
        for name in ('scope', 'check'):
            self.assertNotRegex(self.jobs[name], r'(?m)^    if: ')
        self.assertNotIn('continue-on-error', ''.join(self.jobs.values()))


class Parts(unittest.TestCase):
    def test_every_test_file_is_in_exactly_one_part(self):
        for folder in (ROOT / 'tests', ROOT / 'engine/tests'):
            if not folder.is_dir():
                continue   # a release has neither
            there = sorted('.'.join(path.relative_to(folder).with_suffix('').parts) for path in folder.rglob('test_*.py')
                           if all((parent / '__init__.py').is_file() for parent in path.parents if folder in parent.parents))
            for parts in (1, 2, 3):
                with self.subTest(folder.parent.name, parts=parts):
                    split = ci.parts(folder, parts)
                    self.assertEqual(parts, len(split))
                    self.assertEqual(there, sorted(name for part in split for name in part))
                    self.assertTrue(all(split))

    def test_the_slow_files_are_still_there(self):
        there = {name for folder in ('tests', 'engine/tests') if (ROOT / folder).is_dir() for part in ci.parts(ROOT / folder, 1) for name in part}
        if (ROOT / 'engine/tests').is_dir():
            self.assertEqual(set(), set(ci.SLOW) - there)

    def test_a_part_holds_what_unittest_finds_and_nothing_is_lost(self):
        with tempfile.TemporaryDirectory() as folder:
            tests = Path(folder) / 'tests'
            for name, text in {'test_a.py': 'def test_1(self): pass\n    def test_2(self): pass', 'test_b.py': 'def test_1(self): self.fail("no")',
                               'inner/__init__.py': None, 'inner/test_c.py': 'def test_1(self): pass', 'no_package/test_d.py': 'def test_1(self): pass'}.items():
                (tests / name).parent.mkdir(parents=True, exist_ok=True)
                (tests / name).write_text('' if text is None else f'import unittest\nclass A(unittest.TestCase):\n    {text}\n', encoding='utf-8')

            def ran(*command):
                done = subprocess.run([sys.executable, *command], cwd=folder, capture_output=True, encoding='utf-8')
                said = done.stdout + done.stderr
                return done.returncode, sum(int(number) for number in re.findall(r'^Ran (\d+) test', said, re.M)), said
            self.assertEqual((1, 4), ran('-m', 'unittest', 'discover', '-s', 'tests')[:2])
            code, count, said = ran(str(ROOT / 'tools/ci.py'), 'run', 'tests', '2')
            self.assertEqual((1, 4), (code, count), said)
            self.assertIn('FAIL: test_1 (test_b.A', said)
            (tests / 'test_b.py').write_text('import not_there\n', encoding='utf-8')
            self.assertEqual(1, ran(str(ROOT / 'tools/ci.py'), 'run', 'tests', '2')[0], 'a file that cannot be loaded')
            (tests / 'test_b.py').unlink()
            self.assertEqual((0, 3), ran(str(ROOT / 'tools/ci.py'), 'run', 'tests', '2')[:2])


if __name__ == '__main__':
    unittest.main()
