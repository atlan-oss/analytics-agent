"""The release flow: notes decide the version, a pull request sets it on main, and merging that one releases it."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import release  # noqa: E402

REMOTE = 'refs/remotes/origin/'


class FakeGitHub:
    """Does what GitHub does with the calls a release makes, on a real repository, and remembers the rest."""

    def __init__(self, root):
        self.root, self.releases, self.pull = root, {}, None
        self.fail_on, self.ci_failed, self.ci_running = None, set(), {}   # ci_running: how often it is looked at before it ends

    def git(self, *args, send=None, index=None):
        # Sent as bytes: on Windows a text gets \r\n, and git takes the \r for a part of the file's name.
        return subprocess.run(['git', '-c', 'user.name=bot', '-c', 'user.email=bot@example.com', *args], cwd=self.root,
                              input=send and send.encode('utf-8'), check=True, capture_output=True,
                              env={**os.environ, **({'GIT_INDEX_FILE': index} if index else {})}).stdout.decode('utf-8').strip()

    def tree(self, body):
        if 'base_tree' not in body:
            return {'sha': self.git('mktree', send=''.join(f'{item["mode"]} {item["type"]} {item["sha"]}\t{item["path"]}\n' for item in body['tree']))}
        index = str(Path(self.root) / '.git/fake-index')
        self.git('read-tree', body['base_tree'], index=index)
        for item in body['tree']:
            if 'content' in item:
                blob = self.git('hash-object', '-w', '--stdin', send=item['content'])
                self.git('update-index', '--add', '--cacheinfo', f'{item["mode"]},{blob},{item["path"]}', index=index)
            else:
                assert item['sha'] is None
                self.git('update-index', '--force-remove', item['path'], index=index)
        return {'sha': self.git('write-tree', index=index)}

    def __call__(self, path, method='GET', body=None):
        if self.fail_on and path.startswith(self.fail_on) and method == 'POST':
            raise release.Refused('GitHub Actions is not permitted to create or approve pull requests')
        if path.startswith('actions/workflows/ci.yml/runs?'):
            commit = path.split('head_sha=')[1]
            if self.ci_running.get(commit, 0):
                self.ci_running[commit] -= 1
                return {'workflow_runs': [{'status': 'in_progress', 'conclusion': None}]}
            return {'workflow_runs': [{'status': 'completed', 'conclusion': 'failure' if commit in self.ci_failed else 'success'}]}
        if path.startswith('releases/tags/'):
            return self.releases.get(path.split('/')[-1])
        if path.startswith('releases?'):
            return list(self.releases.values())
        if path == 'releases':
            self.releases[body['tag_name']] = body
            self.git('tag', body['tag_name'], body['target_commitish'])
            return {'html_url': 'https://example.com/' + body['tag_name']}
        if path == 'git/trees':
            return self.tree(body)
        if path == 'git/commits':
            parents = [word for sha in body['parents'] for word in ('-p', sha)]
            return {'sha': self.git('commit-tree', body['tree'], *parents, '-m', body['message'])}
        if path.startswith('git/ref/heads/'):
            return self.git('for-each-ref', REMOTE + path[len('git/ref/heads/'):])
        if path.startswith('git/refs'):
            ref = REMOTE + body.get('ref', path).split('heads/')[1]
            if method == 'PATCH' and not body.get('force'):
                assert self.git('merge-base', ref, body['sha']) == self.git('rev-parse', ref), 'not a fast-forward'
            self.git('update-ref', ref, body['sha'])
            return {}
        if path.startswith('pulls?'):
            return [self.pull] if self.pull else []
        if path.startswith('pulls'):
            assert (method == 'POST') is (self.pull is None), 'one pull request at a time'
            self.pull = {'number': 5, **(self.pull or {}), **body, 'html_url': 'https://example.com/5'}
            return self.pull
        raise AssertionError((method, path))


class Repo(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.git('init', '-q', '-b', 'main')
        self.write('README.md', 'x')
        self.write('.github/CODEOWNERS', f'* @ann @bo @cy\n/{release.MANIFEST} @ann @bo\n')
        self.empty = self.commit()
        self.version('1.0.0')
        self.write('CHANGELOG.md', '# Changelog\n\n## 1.0.0\n\n- First version.\n')
        self.first = self.commit()
        self.github = FakeGitHub(self.root)

    def git(self, *args):
        return subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@example.com', '-c', 'commit.gpgsign=false',
                               '-c', 'core.hooksPath=/dev/null', *args], cwd=self.root, check=True, capture_output=True,
                              encoding='utf-8').stdout.strip()

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')

    def version(self, version):
        for path in release.MANIFESTS:
            self.write(path, json.dumps({'name': 'analytics-agent', 'version': version, 'description': 'é'},
                                        indent=2, ensure_ascii=False) + '\n')

    def commit(self):
        self.git('add', '-A')
        self.git('commit', '-q', '--allow-empty', '-m', 'x')
        return self.git('rev-parse', 'HEAD')

    def change(self, name, level='patch'):
        """A merged pull request that changes the plugin."""
        self.write(f'skills/ask/{name}.md', name)
        self.note(name, level, f'- Change {name}.')
        return self.commit()

    def note(self, name, level, text='- Something a person notices.'):
        self.write(f'changelog.d/{name}.md', f'release: {level}\n\n{text}\n')

    def prepare(self, **how):
        return release.prepare(self.root, self.github, **how)

    def publish(self, **how):
        return release.publish(self.root, self.github, **how)

    def merge(self):
        """Merge the release pull request."""
        self.git('merge', '-q', '--no-ff', '--no-edit', REMOTE + release.BRANCH)
        self.github.pull = None

    def at(self, ref):
        return release.version_at(self.root, ref)

    def same_files(self, one, other):
        return self.git('rev-parse', one + '^{tree}') == self.git('rev-parse', other + '^{tree}')


class CheckingAPullRequest(Repo):
    def check(self, base=None, author='ann'):
        self.commit()
        return release.check_pr(base or self.first, self.root, author, api=self.github)

    def refused(self, word, **how):
        with self.assertRaisesRegex(release.Refused, word):
            self.check(**how)

    def test_the_first_one_releases_the_version_it_names(self):
        self.assertIn('Merging this releases 1.0.0', self.check(base=self.empty))

    def test_a_change_to_the_plugin_needs_a_note(self):
        self.publish()
        self.write('skills/ask/SKILL.md', 'new')
        self.refused('changelog.d')

    def test_files_that_start_the_tools_need_a_note(self):
        self.publish()
        for name in ('pyproject.toml', 'uv.lock', 'locked_runtime.py', 'runtime_check.py', 'package_words.py'):
            with self.subTest(name):
                base = self.git('rev-parse', 'HEAD')
                self.write(name, '# changed\n')
                self.refused('changelog.d', base=base)

    def test_only_what_the_plugin_does_needs_a_note(self):
        self.publish()
        for name in ('README.md', 'AGENTS.md', 'tests/test_ask.py', 'tools/check.py', '.github/workflows/ci.yml',
                     '.claude-plugin/marketplace.json'):
            self.write(name, 'new')
        self.assertIn('nothing to release', self.check())
        for name in ('PRIVACY.md', 'assets/logo.svg', 'hooks/hooks.json', 'skills/another/SKILL.md'):
            self.write(name, 'new')
            self.refused('changelog.d')
            self.git('reset', '-q', '--hard', 'HEAD~1')

    def test_a_fix_to_a_version_that_is_not_out_yet_needs_no_note(self):
        """Otherwise a release whose CI fails on main could never be repaired."""
        self.github.ci_failed.add(self.first)
        with self.assertRaisesRegex(release.Refused, 'CI has not passed'):
            self.publish()
        self.write('skills/ask/SKILL.md', 'fixed')
        self.assertIn('part of 1.0.0', self.check())
        self.assertIn('Released 1.0.0', self.publish())
        self.assertEqual(self.git('show', REMOTE + 'stable:skills/ask/SKILL.md'), 'fixed')

    def test_a_note_says_which_version_it_goes_out_with(self):
        self.change('faster', 'minor')
        self.assertIn('1.1.0', self.check())

    def test_a_note_cannot_ask_for_a_major_version(self):
        self.change('big', 'major')
        self.refused('release owner')

    def test_tests_and_docs_need_no_note(self):
        self.write('tests/test_x.py', 'pass')
        self.assertIn('nothing', self.check())

    def test_a_change_to_the_engine_needs_a_version_that_is_not_out(self):
        """A plugin pins the engine it was tested with, so a version that is out never changes."""
        self.publish()
        self.write('engine/pyproject.toml', '[project]\nname = "analytics-engine"\nversion = "1.1.0"\n')
        self.write('engine/src/metrics_agent/core.py', 'one')
        self.assertIn('publishes engine 1.1.0', self.check())
        self.git('tag', 'engine-v1.1.0')
        before = self.git('rev-parse', 'HEAD')
        self.write('engine/src/metrics_agent/core.py', 'two')
        self.refused('Raise the version in engine/pyproject.toml', base=before)
        self.write('engine/pyproject.toml', '[project]\nname = "analytics-engine"\nversion = "1.2.0"\n')
        self.assertIn('publishes engine 1.2.0', self.check(base=before))

    def test_the_engine_s_tests_need_no_version(self):
        self.publish()
        self.write('engine/pyproject.toml', '[project]\nversion = "1.1.0"\n')
        before = self.commit()
        self.git('tag', 'engine-v1.1.0')
        self.write('engine/tests/test_core.py', 'x')
        self.assertIn('nothing to release', self.check(base=before))

    def test_changes_to_an_unreleased_engine_also_need_a_higher_version(self):
        self.publish()
        self.write(release.engine.PROJECT, '[project]\nversion = "1.9.0"\n')
        before = self.commit()
        self.write('engine/src/metrics_agent/core.py', 'x')
        self.refused('Raise the version in engine/pyproject.toml', base=before)
        self.write(release.engine.PROJECT, '[project]\nversion = "1.8.0"\n')
        self.refused('Raise the version in engine/pyproject.toml', base=before)
        self.write(release.engine.PROJECT, '[project]\nversion = "1.10.0"\n')
        self.assertIn('publishes engine 1.10.0', self.check(base=before))

    def test_changes_to_the_unreleased_project_file_need_a_higher_version(self):
        self.publish()
        project = '[project]\nversion = "1.1.0"\n'
        self.write(release.engine.PROJECT, project)
        before = self.commit()
        self.write(release.engine.PROJECT, project + 'description = "changed"\n')
        self.refused('Raise the version in engine/pyproject.toml', base=before)

    def test_a_malformed_note_is_refused(self):
        for text in ('- No level.\n', 'release: huge\n\n- Text.\n', 'release: patch\n\n'):
            self.write('changelog.d/bad.md', text)
            self.refused('bad.md')

    def test_a_note_that_would_never_be_read_is_refused(self):
        for name in ('fix.txt', 'réads.md', 'two words.md'):
            self.write(f'changelog.d/{name}', 'release: patch\n\n- A fix.\n')
            self.refused('letters, digits and dashes')
            (self.root / 'changelog.d' / name).unlink()

    def test_nobody_edits_the_version_by_hand(self):
        base = self.change('a')
        for version in ('1.0.1', '1.1.0', '3.0.0', '0.9.0'):
            self.version(version)
            self.refused('Prepare a release', base=base)


class PreparingARelease(Repo):
    def setUp(self):
        super().setUp()
        self.publish()

    def test_it_sets_the_version_and_the_changelog_and_nothing_else(self):
        self.change('b-fix')
        head = self.change('a-new', 'minor')
        self.prepare()
        branch = REMOTE + release.BRANCH
        self.assertEqual(self.git('diff', '--name-status', head, branch).split(),
                         [word for path in sorted((*release.MANIFESTS, 'CHANGELOG.md', 'changelog.d/a-new.md', 'changelog.d/b-fix.md'))
                          for word in ('D' if path.startswith('changelog.d') else 'M', path)])
        for path in release.MANIFESTS:
            self.assertEqual(json.loads(self.git('show', f'{branch}:{path}')),
                             {'name': 'analytics-agent', 'version': '1.1.0', 'description': 'é'})
        self.assertEqual(self.git('show', f'{branch}:CHANGELOG.md'),
                         '# Changelog\n\n## 1.1.0\n\n- Change a-new.\n- Change b-fix.\n\n## 1.0.0\n\n- First version.')

    def test_its_pull_request_passes_the_check(self):
        head = self.change('a', 'minor')
        self.assertIn('https://example.com/5', self.prepare())
        self.assertEqual((self.github.pull['title'], self.github.pull['base']), ('Release 1.1.0', 'main'))
        self.assertIn('- Change a.', self.github.pull['body'])
        self.merge()
        self.assertIn('Merging this releases 1.1.0', release.check_pr(head, self.root, 'cy'))

    def test_a_person_gets_a_link_where_a_workflow_may_not_open_it(self):
        self.github.fail_on = 'pulls'
        self.change('a', 'minor')
        link, = [word for word in self.prepare().split() if word.startswith('https://github.com/')]
        self.assertIn('/compare/main...release/next?expand=1&title=Release%201.1.0&body=', link)
        self.assertIn('- Change a.', unquote(link))
        self.assertEqual(self.at(REMOTE + release.BRANCH), '1.1.0', 'the branch is ready for that link')

    def test_pressing_again_updates_the_open_one(self):
        self.change('a', 'patch')
        self.prepare()
        self.change('b', 'minor')
        self.prepare()
        self.assertEqual(self.github.pull['title'], 'Release 1.1.0')

    def test_a_note_merged_after_it_was_prepared_is_not_left_out(self):
        self.change('a')
        self.prepare()
        head = self.change('late', 'minor')
        self.merge()
        with self.assertRaisesRegex(release.Refused, 'press it again'):
            release.check_pr(head, self.root, 'ann')

    def test_nothing_else_can_ride_along(self):
        head = self.change('a')
        self.prepare()
        self.merge()
        self.write('skills/ask/SKILL.md', 'slipped in')
        self.commit()
        with self.assertRaisesRegex(release.Refused, 'SKILL.md'):
            release.check_pr(head, self.root, 'ann')

    def test_one_tool_cannot_be_left_behind(self):
        head = self.change('a')
        self.prepare()
        self.merge()
        self.write(release.MANIFESTS[-1], '{"name": "analytics-agent", "version": "1.0.0", "description": "é"}\n')
        self.commit()
        with self.assertRaisesRegex(release.Refused, 'cortex'):
            release.check_pr(head, self.root, 'ann')

    def test_nothing_new_is_not_released(self):
        self.write('tests/test_x.py', 'pass')
        self.commit()
        with self.assertRaisesRegex(release.Refused, 'Nothing to release since 1.0.0'):
            self.prepare()

    def test_one_release_at_a_time(self):
        self.change('a')
        self.prepare()
        self.merge()
        self.change('b')
        with self.assertRaisesRegex(release.Refused, '1.0.1 is not out yet'):
            self.prepare()

    def test_the_preview_changes_nothing(self):
        self.change('new', 'minor')
        self.assertRegex(release.preview(self.root), r'(?s)1\.1\.0.*Change new')
        self.assertEqual(self.git('for-each-ref', REMOTE + release.BRANCH), '')


class EngineUpdates(Repo):
    def setUp(self):
        super().setUp()
        old = self.engine('1.0.0')['assets'][0]
        address = old['browser_download_url']
        self.write('pyproject.toml', f'[project]\ndependencies = ["analytics-engine @ {address}"]\n')
        self.write('uv.lock', f'[[package]]\nname = "analytics-agent-runtime"\n[package.metadata]\n'
                   f'requires-dist = [\n    {{ name = "analytics-engine", url = "{address}" }},\n]\n\n'
                   f'[[package]]\nname = "analytics-engine"\nversion = "1.0.0"\nsource = {{ url = "{address}" }}\n'
                   f'wheels = [\n    {{ url = "{address}", hash = "{old["digest"]}", size = 123 }},\n]\n')
        self.first = self.commit()
        self.github.ci_failed.add(self.git('rev-parse', 'HEAD^'))
        self.publish()

    def engine(self, version, digest='a', **attributes):
        tag = f'engine-v{version}'
        name = f'analytics_engine-{version}-py3-none-any.whl'
        asset = {'name': name, 'digest': 'sha256:' + digest * 64, 'size': 123 if version == '1.0.0' else 456,
                 'browser_download_url': f'https://github.com/atlan-oss/analytics-agent/releases/download/{tag}/{name}'}
        engine = {'tag_name': tag, 'draft': False, 'prerelease': False, 'body': '- Engine changes.', 'assets': [asset], **attributes}
        self.github.releases[tag] = engine
        return engine

    def test_a_first_release_with_the_placeholder_waits_for_the_engine(self):
        tag = 'engine-v1.0.0'
        published = self.github.releases.pop(tag)
        locked = self.git('show', 'HEAD:uv.lock')
        self.write('uv.lock', locked.replace('sha256:' + 'a' * 64 + '", size = 123', 'HASH_PLACEHOLDER"') + '\n')
        self.commit()
        with self.assertRaisesRegex(release.Refused, r'^engine-v1\.0\.0 is not a published engine release\.$'):
            release.check_pr(self.empty, self.root, 'ann', api=self.github)
        self.github.releases[tag] = published
        with self.assertRaisesRegex(release.Refused, 'uv.lock'):
            release.check_pr(self.empty, self.root, 'ann', api=self.github)
        self.write('uv.lock', locked + '\n')
        self.commit()
        self.assertIn('the first version', release.check_pr(self.empty, self.root, 'ann', api=self.github))

    def test_a_newer_compatible_engine_alone_makes_a_patch_release(self):
        self.engine('1.9.0')
        latest = self.engine('1.10.0', 'b')['assets'][0]
        self.engine('1.11.0', draft=True)
        self.engine('1.12.0', prerelease=True)
        self.engine('2.0.0')
        self.assertIn('this plugin has to change first', self.prepare())
        self.assertEqual(self.github.pull['title'], 'Release 1.0.1')
        self.assertIn('- Engine changes.', self.github.pull['body'])
        self.merge()
        self.assertIn(latest['browser_download_url'], self.git('show', 'HEAD:pyproject.toml'))
        locked = self.git('show', 'HEAD:uv.lock')
        self.assertIn('version = "1.10.0"', locked)
        self.assertEqual(locked.count(latest['browser_download_url']), 3)
        self.assertIn(f'hash = "{latest["digest"]}", size = 456', locked)
        self.assertIn('- Engine changes.', self.git('show', 'HEAD:CHANGELOG.md'))
        self.assertIn('releases 1.0.1', release.check_pr(self.first, self.root, 'ann', api=self.github))

    def test_a_higher_major_alone_is_reported_and_kept_out(self):
        self.engine('2.0.0')
        with self.assertRaisesRegex(release.Refused, '2.0.0.*this plugin has to change first'):
            self.prepare()
        self.assertIsNone(self.github.pull)
        head = self.change('fix')
        self.assertIn('this plugin has to change first', self.prepare())
        self.merge()
        self.assertFalse(self.git('diff', head, 'HEAD', '--', 'pyproject.toml', 'uv.lock'))

    def test_the_check_rejects_a_wrong_fingerprint_or_a_different_lock_edit(self):
        self.engine('1.1.0', 'b')
        self.prepare()
        self.merge()
        path = self.root / 'uv.lock'
        locked = path.read_text(encoding='utf-8')
        for changed in (locked.replace('sha256:' + 'b' * 64, 'sha256:' + 'c' * 64), locked + '\nrevision = 2\n'):
            path.write_text(changed, encoding='utf-8')
            self.commit()
            with self.assertRaisesRegex(release.Refused, 'uv.lock'):
                release.check_pr(self.first, self.root, 'ann', api=self.github)

    def test_an_ordinary_pull_request_cannot_swap_the_engine(self):
        """Only the file with the packages changes, so nothing else in the pull request would show it."""
        base, path = self.git('rev-parse', 'HEAD'), self.root / 'uv.lock'
        locked = path.read_text(encoding='utf-8')
        path.write_text(locked + '\n# another package\n', encoding='utf-8')
        self.note('packages', 'patch')
        self.commit()
        release.check_pr(base, self.root, 'ann', api=self.github)
        source = next(line for line in locked.splitlines() if line.startswith('source = '))
        changes = {'hash': locked.replace('sha256:' + 'a' * 64, 'sha256:' + 'c' * 64),
                   'size': locked.replace('size = 123', 'size = 124'),
                   'address': locked.replace('atlan-oss/analytics-agent', 'someone/analytics-agent'),
                   'source': locked.replace(source, source.replace('atlan-oss', 'someone')) + f'\n# {source}\n'}
        for field, changed in changes.items():
            with self.subTest(field=field):
                path.write_text(changed, encoding='utf-8')
                self.commit()
                with self.assertRaisesRegex(release.Refused, 'uv.lock'):
                    release.check_pr(base, self.root, 'ann', api=self.github)

    def test_prepare_rejects_an_asset_without_a_fingerprint(self):
        del self.engine('1.1.0')['assets'][0]['digest']
        with self.assertRaisesRegex(release.Refused, 'fingerprint'):
            self.prepare()
        self.assertIsNone(self.github.pull)

    def test_engine_and_plugin_changes_can_go_together_with_the_published_pin(self):
        self.write(release.engine.PROJECT, '[project]\nversion = "1.1.0"\n')
        self.change('fix')
        self.assertRegex(release.check_pr(self.first, self.root, 'ann', api=self.github),
                         r'next release, 1\.0\.1.*publishes engine 1\.1\.0')
        for name in ('pyproject.toml', 'uv.lock'):
            content = (self.root / name).read_text(encoding='utf-8')
            self.write(name, content.replace('1.0.0', '1.1.0'))
        self.commit()
        with self.assertRaisesRegex(release.Refused, r'^engine-v1\.1\.0 is not a published engine release\.$'):
            release.check_pr(self.first, self.root, 'ann', api=self.github)

    def test_a_release_checks_the_engine_it_keeps(self):
        """The file behind an address can be swapped after the plugin took it."""
        before = self.git('rev-parse', 'HEAD')
        self.change('fix')
        self.prepare()
        self.merge()
        self.github.releases['engine-v1.0.0']['assets'][0]['digest'] = 'sha256:' + 'f' * 64
        with self.assertRaisesRegex(release.Refused, 'is not the file that engine-v1.0.0 published'):
            release.check_pr(self.git('rev-parse', 'HEAD^'), self.root, 'ann', api=self.github)
        with self.assertRaisesRegex(release.Refused, 'is not the file that engine-v1.0.0 published'):
            self.publish(commit=self.git('rev-parse', 'HEAD'))   # swapped after the pull request was checked

    def test_an_engine_only_plugin_release_follows_due_and_publish(self):
        self.engine('1.1.0', 'b')
        self.prepare()
        self.merge()
        due, _ = release.due(self.root, self.github)
        self.assertEqual(due, {'plugin': self.git('rev-parse', 'HEAD')})
        self.publish(commit=due['plugin'])
        self.assertTrue(self.same_files(REMOTE + 'stable', due['plugin']))
        self.assertIn('### Analytics engine 1.1.0', self.github.releases['analytics-agent--v1.0.1']['body'])


class PublishingIt(Repo):
    def test_users_get_exactly_what_was_merged(self):
        self.assertIn('Released 1.0.0', self.publish())
        self.assertTrue(self.same_files(REMOTE + 'stable', self.first))
        made = self.github.releases['analytics-agent--v1.0.0']
        self.assertEqual((made['target_commitish'], made['body']), (self.git('rev-parse', REMOTE + 'stable'), '- First version.'))

    def test_people_get_the_plugin_and_not_what_is_for_working_on_it(self):
        """Each plugin downloads the engine from its own release. Tests, tools and workflows only add to what a directory has to scan."""
        ours = {'engine/src/metrics_agent/core.py', 'tests/test_ask.py', 'tools/check.py', 'changelog.d/README.md', 'Makefile', '.github/workflows/ci.yml'}
        theirs = {'engineering.md', 'toolbox/x.md', '.github/plugin/marketplace.json', 'skills/ask/tests/x.md', 'skills/ask/scripts/tools/x.py'}
        for name in ours | theirs:
            self.write(name, 'x')
        commit = self.commit()
        self.github.ci_failed.add(self.first)
        self.publish()
        self.assertEqual(ours, set(self.git('diff', '--name-only', REMOTE + 'stable', commit).splitlines()))

    def test_stable_grows_from_what_was_released_before(self):
        """So that a tool that follows it can update, and a release says which commit of main it is."""
        self.publish()
        before = self.git('rev-parse', REMOTE + 'stable')
        self.change('a')
        self.prepare()
        self.merge()
        self.publish()
        self.assertEqual([before], self.git('log', '-1', '--format=%P', REMOTE + 'stable').split())
        self.assertIn(self.git('rev-parse', 'HEAD'), self.git('log', '-1', '--format=%B', REMOTE + 'stable'))

    def test_a_merged_change_reaches_nobody_before_the_release_is_merged(self):
        self.publish()
        self.change('a')
        self.assertIn('already out', self.publish())
        self.assertEqual(self.at(REMOTE + 'stable'), '1.0.0')
        self.prepare()
        self.publish()
        self.assertEqual(self.at(REMOTE + 'stable'), '1.0.0')
        self.merge()
        self.publish()
        self.assertEqual((self.at('HEAD'), self.at(REMOTE + 'stable')), ('1.0.1', '1.0.1'))

    def test_what_is_merged_just_after_a_release_waits_for_the_next_one(self):
        self.publish()
        self.change('a')
        self.prepare()
        self.merge()
        released = self.git('rev-parse', 'HEAD')
        self.change('late')
        self.publish()
        self.assertTrue(self.same_files(REMOTE + 'stable', released))

    def test_it_waits_until_ci_has_passed(self):
        self.github.ci_failed.add(self.first)
        with self.assertRaisesRegex(release.Refused, 'CI has not passed'):
            self.publish()
        self.assertEqual(self.github.releases, {})

    def test_it_releases_the_next_passing_commit_if_the_release_commit_failed(self):
        self.write('README.md', 'the next commit with passing tests')
        passed = self.commit()
        self.github.ci_failed.add(self.first)
        self.assertIn('Released 1.0.0', self.publish())
        self.assertTrue(self.same_files(REMOTE + 'stable', passed))

    def test_a_note_merged_beside_a_release_does_not_hold_it_up(self):
        self.publish()
        self.change('a')
        self.prepare()
        self.change('late')
        self.merge()
        self.assertIn('Released 1.0.1', self.publish())

    def test_one_that_stopped_halfway_is_finished_by_running_it_again(self):
        self.github.fail_on = 'releases'
        with self.assertRaises(release.Refused):
            self.publish()
        halfway = self.git('rev-parse', REMOTE + 'stable')
        self.github.fail_on = None
        self.assertIn('Released 1.0.0', self.publish())
        self.assertEqual(halfway, self.git('rev-parse', REMOTE + 'stable'))


class WhatIsDue(Repo):
    """The Publish workflow starts when a version number on main changes. It asks this first."""

    def setUp(self):
        super().setUp()
        self.waited = []

    def due(self):
        return release.due(self.root, self.github, self.waited.append)[0]

    def engine(self, version):
        self.write(release.engine.PROJECT, f'[project]\nversion = "{version}"\n')

    def test_a_merge_without_a_new_version_waits_for_nothing(self):
        self.publish()
        self.write('README.md', 'a new sentence')
        self.github.ci_running[self.commit()] = 99
        self.assertEqual(({}, []), (self.due(), self.waited))

    def test_it_waits_for_the_tests_on_main(self):
        self.github.ci_running[self.first] = 3
        self.write('README.md', 'a later passing merge')
        self.commit()
        self.assertEqual({'plugin': self.first}, self.due())
        self.assertEqual(3, len(self.waited))

    def test_when_they_fail_it_says_what_to_do(self):
        self.github.ci_failed.add(self.first)
        with self.assertRaisesRegex(release.Refused, 'Re-run them.*before anything else, without a note.*re-run this job'):
            self.due()

    def test_a_fix_without_a_note_goes_out_as_that_version(self):
        self.github.ci_failed.add(self.first)
        self.write('skills/ask/SKILL.md', 'fixed')
        fixed = self.commit()
        self.write('README.md', 'a later passing merge')
        self.commit()
        self.assertEqual({'plugin': fixed}, self.due())
        self.github.ci_failed.remove(self.first)
        self.publish(commit=fixed)
        self.assertTrue(self.same_files(REMOTE + 'stable', fixed))

    def test_the_release_commit_wins_over_a_later_passing_merge(self):
        self.write('README.md', 'a later passing merge')
        self.commit()
        self.assertEqual({'plugin': self.first}, self.due())

    def test_publish_uses_the_commit_from_due_if_main_has_moved_to_another_version(self):
        commit = self.due()['plugin']
        self.version('1.0.1')
        self.commit()
        self.assertIn('Released 1.0.0', self.publish(commit=commit))
        self.assertTrue(self.same_files(REMOTE + 'stable', commit))

    def test_it_does_not_wait_for_ever(self):
        self.github.ci_running[self.first] = 10_000
        with self.assertRaisesRegex(release.Refused, 'still running'):
            self.due()

    def test_a_new_engine_is_due_without_the_plugin(self):
        self.publish()
        self.engine('1.1.0')
        raised = self.commit()
        self.assertEqual({'engine': raised}, self.due())
        self.github.releases['engine-v1.1.0'] = {'tag_name': 'engine-v1.1.0'}
        self.assertEqual({}, self.due())

    def test_both_can_be_due(self):
        self.engine('1.1.0')
        raised = self.commit()
        self.assertEqual({'plugin': self.first, 'engine': raised}, self.due())


class MajorVersions(Repo):
    BREAKS = 'Saved rules from 1.x are not read. Save them again.'

    def setUp(self):
        super().setUp()
        self.publish()
        self.head = self.change('fix')

    def test_a_release_owner_says_what_breaks(self):
        self.prepare(breaks=self.BREAKS, who='Bo')
        self.assertEqual(self.github.pull['title'], 'Release 2.0.0 (major)')
        self.merge()
        self.assertIn('MAJOR', release.check_pr(self.head, self.root, 'ann'))
        self.publish()
        self.assertEqual(self.github.releases['analytics-agent--v2.0.0']['body'], f'**Major: {self.BREAKS}**\n\n- Change fix.')

    def test_nobody_else_can(self):
        for who in ('cy', '', 'github-actions[bot]'):
            with self.assertRaisesRegex(release.Refused, '@ann or @bo'):
                self.prepare(breaks=self.BREAKS, who=who)
        self.prepare(breaks=self.BREAKS, who='ann')
        self.merge()
        with self.assertRaisesRegex(release.Refused, '@ann or @bo'):
            release.check_pr(self.head, self.root, 'cy')

    def test_a_pull_request_cannot_make_its_author_a_release_owner(self):
        self.write('.github/CODEOWNERS', f'/{release.MANIFEST} @cy\n')
        self.version('2.0.0')
        self.write('CHANGELOG.md', '# Changelog\n\n## 2.0.0\n\n**Major: x**\n')
        self.commit()
        with self.assertRaises(release.Refused):
            release.check_pr(self.head, self.root, 'cy')


class ThisRepository(unittest.TestCase):
    def workflow(self, name):
        return (ROOT / f'.github/workflows/{name}.yml').read_text(encoding='utf-8')

    def starts_on(self, name):
        """What starts a workflow, as its lines say it."""
        return self.workflow(name).split('\non:\n')[1].split('\n\n')[0]

    def test_publishing_starts_only_when_a_version_number_can_have_changed(self):
        self.assertEqual(f'  push:\n    branches: [main]\n    paths: [{release.MANIFEST}, {release.engine.PROJECT}]', self.starts_on('publish'))

    def test_the_workflow_publishes_the_plugin_commit_that_is_due(self):
        workflow = self.workflow('publish')
        publish = workflow.split('\n  publish:\n')[1].split('\n\n')[0]
        self.assertIn('release.py publish "$SHA"', publish)
        self.assertIn('SHA: ${{ needs.due.outputs.plugin }}', publish)
        for job in re.split(r'^  [\w-]+:\n', workflow.split('\njobs:\n', 1)[1], flags=re.M):
            if 'contents: write' in job:
                self.assertRegex(job, r'ref: \$\{\{ needs\.due\.outputs\.(plugin|engine) \}\}')
        self.assertIn('ref: main', workflow.split('\n  due:\n')[1].split('\n\n')[0])

    def test_the_workflow_checks_the_downloaded_engine_before_publishing(self):
        publish = self.workflow('publish').split('\n  publish-engine:\n')[1]
        self.assertIn('ref: ${{ needs.due.outputs.engine }}', publish)
        self.assertRegex(publish, r'(?s)actions/download-artifact@.*release_engine\.py check dist\n.*release_engine\.py publish dist')

    def test_the_built_wheel_is_installed_and_tried_before_it_can_be_published(self):
        workflow = self.workflow('publish')
        build = workflow.split('\n  build-engine:\n')[1].split('\n  publish-engine:\n')[0]
        self.assertRegex(build, r'(?s)hatchling build.*uv export --frozen.*uv venv.*uv pip install.*ANALYTICS_ENGINE_WHEEL=.*test_shared\.py.*actions/upload-artifact@')
        self.assertIn('needs: [due, build-engine]', workflow.split('\n  publish-engine:\n')[1])
        for action in re.findall(r'uses: (\S+)', workflow):
            self.assertRegex(action, r'@[0-9a-f]{40}$')

    def test_the_button_prepares_and_never_publishes(self):
        self.assertTrue(self.starts_on('prepare-release').startswith('  workflow_dispatch:'))
        self.assertNotIn('push', self.starts_on('prepare-release'))
        self.assertNotIn('release.py publish', self.workflow('prepare-release'))
        self.assertNotIn('workflow_dispatch', self.workflow('publish'))
        self.assertFalse((ROOT / '.github/workflows/release.yml').exists())

    def test_it_names_its_release_owners(self):
        self.assertTrue(release.owners(ROOT, 'HEAD'))

    def test_its_version_and_notes_can_be_read(self):
        version = json.loads((ROOT / release.MANIFEST).read_text(encoding='utf-8'))['version']
        self.assertTrue(release.section((ROOT / 'CHANGELOG.md').read_text(encoding='utf-8'), version))
        release.notes(ROOT, 'HEAD')

    def test_installs_follow_the_stable_branch(self):
        for name in ('.claude-plugin/marketplace.json', '.agents/plugins/marketplace.json', '.github/plugin/marketplace.json'):
            entry, = json.loads((ROOT / name).read_text(encoding='utf-8'))['plugins']
            self.assertEqual((entry['source'].get('path'), entry['source']['ref']), (None, release.STABLE), name)

    def test_claude_code_updates_without_an_ssh_key(self):
        """With a "github" source it installs over HTTPS, but updates over SSH, which fails for most people."""
        entry, = json.loads((ROOT / '.claude-plugin/marketplace.json').read_text(encoding='utf-8'))['plugins']
        self.assertEqual(('url', 'https://github.com/atlan-oss/analytics-agent.git'),
                         (entry['source']['source'], entry['source'].get('url')))


if __name__ == '__main__':
    unittest.main()
