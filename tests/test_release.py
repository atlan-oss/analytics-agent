"""The release flow: notes decide the version, a pull request sets it on main, and merging that one releases it."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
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
        self.fail_on, self.ci_failed = None, set()

    def git(self, *args, send=None, index=None):
        return subprocess.run(['git', '-c', 'user.name=bot', '-c', 'user.email=bot@example.com', *args], cwd=self.root,
                              input=send, check=True, capture_output=True, encoding='utf-8',
                              env={**os.environ, **({'GIT_INDEX_FILE': index} if index else {})}).stdout.strip()

    def tree(self, body):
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
            return {'total_count': int(path.split('head_sha=')[1] not in self.ci_failed)}
        if path.startswith('releases/tags/'):
            return self.releases.get(path.split('/')[-1])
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

    def publish(self):
        return release.publish(self.root, self.github)

    def merge(self):
        """Merge the release pull request."""
        self.git('merge', '-q', '--no-ff', '--no-edit', REMOTE + release.BRANCH)
        self.github.pull = None

    def at(self, ref):
        return release.version_at(self.root, ref)


class SharedFiles(Repo):
    """The Release workflow brings the files that every Atlan plugin shares up to date first, and leaves them uncommitted."""
    PAGE = 'skills/ask/references/connect.md'

    def setUp(self):
        super().setUp()
        self.write(self.PAGE, 'old page')
        self.commit()
        self.publish()

    def test_a_release_takes_them_along(self):
        self.change('trend', 'minor')
        self.write(self.PAGE, 'new page')
        self.prepare()
        self.git('checkout', '-q', '--', '.')
        self.merge()
        self.publish()
        self.assertEqual(('1.1.0', 'new page'), (self.at(REMOTE + 'stable'), self.git('show', f'{REMOTE}stable:{self.PAGE}')))
        self.assertIn('Atlan Trident', release.section(self.git('show', 'HEAD:CHANGELOG.md'), '1.1.0'))

    def test_they_are_enough_for_a_release(self):
        self.write(self.PAGE, 'new page')
        self.prepare()
        self.assertEqual('1.0.1', self.at(REMOTE + release.BRANCH))

    def test_a_release_pull_request_may_hold_them_and_nothing_else(self):
        self.write(self.PAGE, 'new page')
        self.prepare()
        self.git('checkout', '-q', '--', '.')
        self.git('checkout', '-q', '-B', 'pull', REMOTE + release.BRANCH)
        self.assertIn('releases 1.0.1', release.check_pr('main', self.root, 'github-actions[bot]'))
        self.write('skills/ask/SKILL.md', 'something else')
        self.commit()
        with self.assertRaisesRegex(release.Refused, 'SKILL.md'):
            release.check_pr('main', self.root, 'github-actions[bot]')


class ReleaseWorkflow(unittest.TestCase):
    """The shared files come from a script in another repository. It never runs where a token can write to this one."""

    def setUp(self):
        text = (ROOT / '.github/workflows/release.yml').read_text(encoding='utf-8')
        found = re.split(r'^  (\w+):\n', text.split('\njobs:\n')[1], flags=re.M)
        self.jobs = dict(zip(found[1::2], found[2::2]))
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        for name in ('work', 'temp'):
            (self.root / name).mkdir()
        for name in release.SHARED:
            self.write(f'work/{name}', 'as it is here')

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')

    def run_step(self, job, name):
        """Run one step's script as GitHub does. Returns what it wrote for the summary and for the next steps."""
        script = re.search(rf'- name: {name}\n(?:        .*\n)*?        run: \|\n((?:          .*\n|\n)+)', self.jobs[job])[1]
        for file in ('summary', 'output'):
            (self.root / file).write_text('')
        done = subprocess.run(['bash', '--noprofile', '--norc', '-eo', 'pipefail', '-c', textwrap.dedent(script)], cwd=self.root / 'work', capture_output=True,
                              encoding='utf-8', env={**os.environ, 'RUNNER_TEMP': str(self.root / 'temp'), 'GITHUB_STEP_SUMMARY': str(self.root / 'summary'),
                                                     'GITHUB_OUTPUT': str(self.root / 'output')})
        self.assertEqual(0, done.returncode, done.stderr)
        return (self.root / 'summary').read_text(), (self.root / 'output').read_text()

    def files_in(self, folder):
        return {name: (self.root / folder / name).read_text() for name in release.SHARED if (self.root / folder / name).exists()}

    def test_the_other_repository_only_reaches_a_job_that_can_only_read(self):
        self.assertEqual({'shared', 'prepare', 'publish'}, set(self.jobs))
        self.assertIn('kit.py', self.jobs['shared'])
        self.assertEqual(['contents: read'], re.findall(r'^      (\w[\w-]*: (?:read|write))$', self.jobs['shared'], re.M))
        self.assertNotIn('token', self.jobs['shared'].lower())
        for name in ('prepare', 'publish'):
            self.assertNotRegex(self.jobs[name], r'kit\.py|repository: ', name)

    def test_a_release_does_not_wait_for_it_to_work(self):
        self.assertRegex(self.jobs['prepare'], r'needs: shared\n    if: \$\{\{ !cancelled\(\) && ')
        self.assertRegex(self.jobs['shared'], r'\n    continue-on-error: true\n')

    def test_actions_are_pinned(self):
        for path in (ROOT / '.github/workflows').glob('*.yml'):
            for used in re.findall(r'uses: (.*)', path.read_text(encoding='utf-8')):
                self.assertRegex(used, r'^[\w./-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+$')

    @unittest.skipIf(os.name == 'nt', 'GitHub runs these on Linux')
    def test_two_files_are_handed_over_or_none(self):
        take = ('shared', 'Take the newest files that every Atlan plugin shares')
        summary, output = self.run_step(*take)
        self.assertIn('no plugin-kit', summary)
        self.assertEqual(('', {}), (output, self.files_in('temp/files')))
        kit = 'import pathlib, sys\nassert sys.argv[1:] == ["update", "."]\nfor name in {}: pathlib.Path(name).write_text("newest")\nprint("Two are newer")\nsys.exit({})\n'
        self.write('work/shared/plugin-kit/kit.py', kit.format(release.SHARED[:1], 1))
        summary, output = self.run_step(*take)
        self.assertIn('Two are newer', summary)
        self.assertIn('did not finish', summary)
        self.assertEqual(('', {}), (output, self.files_in('temp/files')))
        self.write('work/shared/plugin-kit/kit.py', kit.format(release.SHARED, 0))
        self.write('work/tools/release.py', 'changed by the kit')
        summary, output = self.run_step(*take)
        self.assertEqual(('Two are newer\n', 'ready=yes\n'), (summary, output))
        self.assertEqual(sorted(release.SHARED), sorted(str(path.relative_to(self.root / 'temp/files')) for path in (self.root / 'temp/files').rglob('*') if path.is_file()))
        self.assertEqual({'newest'}, set(self.files_in('temp/files').values()))

    @unittest.skipIf(os.name == 'nt', 'GitHub runs these on Linux')
    def test_only_the_two_files_are_put_in_their_places(self):
        put = ('prepare', 'Put the shared files in their places')
        self.assertIn('goes on without', self.run_step(*put)[0])
        for name in release.SHARED:
            self.assertEqual({'as it is here'}, set(self.files_in('work').values()))
            self.write(f'temp/shared/{name}', 'newest')
            summary = self.run_step(*put)[0]
        self.assertEqual(('', {'newest'}), (summary, set(self.files_in('work').values())))
        self.write('temp/shared/tools/release.py', 'something else')
        self.run_step(*put)
        self.assertFalse((self.root / 'work/tools').exists())
        self.write('secret', 'secret')
        (self.root / 'temp/shared/.mcp.json').unlink()
        (self.root / 'temp/shared/.mcp.json').symlink_to(self.root / 'secret')
        self.assertIn('goes on without', self.run_step(*put)[0])
        self.assertEqual({'newest'}, set(self.files_in('work').values()))


class CheckingAPullRequest(Repo):
    def check(self, base=None, author='ann'):
        self.commit()
        return release.check_pr(base or self.first, self.root, author)

    def refused(self, word, **how):
        with self.assertRaisesRegex(release.Refused, word):
            self.check(**how)

    def test_the_first_one_releases_the_version_it_names(self):
        self.assertIn('Merging this releases 1.0.0', self.check(base=self.empty))

    def test_a_change_to_the_plugin_needs_a_note(self):
        self.publish()
        self.write('skills/ask/SKILL.md', 'new')
        self.refused('changelog.d')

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
        self.assertIn('CI has not passed', self.publish())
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
            self.refused('Release button', base=base)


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
        with self.assertRaisesRegex(release.Refused, 'press Release again'):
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


class PublishingIt(Repo):
    def test_users_get_exactly_what_was_merged(self):
        self.assertIn('Released 1.0.0', self.publish())
        self.assertEqual(self.git('rev-parse', REMOTE + 'stable'), self.first)
        made = self.github.releases['analytics-agent--v1.0.0']
        self.assertEqual((made['target_commitish'], made['body']), (self.first, '- First version.'))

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
        self.assertEqual(self.git('rev-parse', REMOTE + 'stable'), released)

    def test_it_waits_until_ci_has_passed(self):
        self.github.ci_failed.add(self.first)
        self.assertIn('CI has not passed', self.publish())
        self.assertEqual(self.github.releases, {})

    def test_merged_as_several_commits_it_releases_the_last_one(self):
        """A rebase merge puts every commit on main, and CI runs only on the last."""
        self.write('README.md', 'the second commit of the same pull request')
        last = self.commit()
        self.github.ci_failed.add(self.first)
        self.assertIn('Released 1.0.0', self.publish())
        self.assertEqual(self.git('rev-parse', REMOTE + 'stable'), last)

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
        self.github.fail_on = None
        self.assertIn('Released 1.0.0', self.publish())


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
