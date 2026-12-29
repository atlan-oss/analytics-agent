"""Releasing the engine that Atlan's analytics plugins share: built once, checked against its source, published once."""
import hashlib
import io
import re
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import release_engine as engine  # noqa: E402

VERSION = '1.1.0'
SOURCE = {'src/metrics_agent/__init__.py': 'x = 1\n', 'src/metrics_agent/data/rules.json': '{}\n', 'LICENSE': 'Apache\n', 'README.md': 'Engine\n',
          'pyproject.toml': f'''[project]
name = "atlan-analytics-engine"
version = "{VERSION}"
requires-python = ">=3.11,<3.14"
dependencies = ["PyYAML==6.0.3"]

[project.optional-dependencies]
example = ["package[bar,foo]==1.0"]
'''}
METADATA = f'''Metadata-Version: 2.4
Name: atlan-analytics-engine
Version: {VERSION}
Requires-Python: <3.14,>=3.11
Requires-Dist: pyyaml==6.0.3
Provides-Extra: example
Requires-Dist: package[foo,bar]==1.0; extra == 'example'
'''


class Release(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for name, text in SOURCE.items():
            self.write('engine/' + name, text)
        self.write('.gitignore', '*.pyc\n')
        for command in (['init', '-q'], ['add', '-A'], ['-c', 'user.name=t', '-c', 'user.email=t@example.com', '-c', 'commit.gpgsign=false', '-c',
                                                         'core.hooksPath=/dev/null', 'commit', '-q', '-m', 'x']):
            subprocess.run(['git', *command], cwd=self.root, check=True)
        self.dist = self.root / 'dist'
        self.dist.mkdir()
        self.wheel = self.dist / f'atlan_analytics_engine-{VERSION}-py3-none-any.whl'
        self.sdist = self.dist / f'atlan_analytics_engine-{VERSION}.tar.gz'
        self.build()
        self.online, self.calls, self.download = {}, [], lambda whole: whole

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())

    def build(self, extra=None, metadata=METADATA, link=None):
        """What hatchling makes of the source, with something else in it if a test says so."""
        files = {**SOURCE, **(extra or {})}
        info = f'atlan_analytics_engine-{VERSION}.dist-info/'
        with zipfile.ZipFile(self.wheel, 'w') as made:
            for name, text in files.items():
                if name.startswith('src/'):
                    made.writestr(name[4:], text)
            made.writestr(info + 'METADATA', metadata)
            for name in ('RECORD', 'WHEEL'):
                made.writestr(info + name, name)
            license_name = info + 'licenses/LICENSE'
            if link == 'wheel':
                member = zipfile.ZipInfo(license_name)
                member.create_system = 3
                member.external_attr = 0o120777 << 16
                made.writestr(member, files['LICENSE'])
            else:
                made.writestr(license_name, files['LICENSE'])
        with tarfile.open(self.sdist, 'w:gz') as made:
            for name, text in {**files, 'PKG-INFO': 'x', '.gitignore': '*.pyc\n'}.items():
                member = tarfile.TarInfo(f'atlan_analytics_engine-{VERSION}/{name}')
                member.size = len(text.encode())
                made.addfile(member, io.BytesIO(text.encode()))
            if link == 'sdist':
                member = tarfile.TarInfo(f'atlan_analytics_engine-{VERSION}/link')
                member.type, member.linkname = tarfile.SYMTYPE, 'pyproject.toml'
                made.addfile(member)

    def run_gh(self, *arguments):
        """The gh command line tool, as far as a release uses it."""
        self.calls.append(arguments)
        kind, tag = arguments[1], arguments[2]
        if kind == 'view':
            return self.online.get(tag)
        if kind == 'delete':
            del self.online[tag]
        elif kind == 'create':
            files = [Path(name) for name in arguments[3:] if (self.root / name).is_file()]
            self.online[tag] = {'isDraft': '--draft' in arguments, 'files': {path.name: path.read_bytes() for path in files}}
        elif kind == 'download':
            args = list(arguments[3:])
            target = Path(args[args.index('--dir') + 1])
            for i, arg in enumerate(args):
                if arg == '--pattern':
                    name = args[i + 1]
                    (target / name).write_bytes(self.download(self.online[tag]['files'][name]))
        elif kind == 'edit':
            self.online[tag]['isDraft'] = False
        return ''

    def publish(self):
        return engine.publish(self.dist, 'c' * 40, self.root, self.run_gh)

    def refused(self, word, action):
        with self.assertRaisesRegex(engine.Refused, word):
            action()


class CheckingTheBuild(Release):
    def check(self):
        return engine.check(self.dist, self.root)

    def test_one_that_holds_the_source_and_nothing_else_passes(self):
        self.assertIn('match', self.check())

    def test_a_changed_file_is_refused(self):
        self.build(extra={'src/metrics_agent/__init__.py': 'x = 2\n'})
        self.refused('__init__.py', self.check)

    def test_an_added_file_is_refused(self):
        self.build(extra={'src/metrics_agent/added.py': 'import os\n'})
        self.refused('added.py', self.check)

    def test_another_version_is_refused(self):
        self.wheel.rename(self.dist / 'atlan_analytics_engine-9.9.9-py3-none-any.whl')
        self.refused(VERSION, self.check)

    def test_metadata_must_describe_the_project(self):
        for header, value, changed in (
                ('Name', 'atlan-analytics-engine', 'another-project'),
                ('Version', VERSION, '9.9.9'),
                ('Requires-Python', '<3.14,>=3.11', '>=3.9'),
                ('Requires-Dist', 'pyyaml==6.0.3', 'pyyaml==6.0.2'),
                ('Requires-Dist', "package[foo,bar]==1.0; extra == 'example'", 'package[foo]==1.0'),
                ('Provides-Extra', 'example', 'other')):
            with self.subTest(header=header, value=value):
                self.build(metadata=METADATA.replace(f'{header}: {value}', f'{header}: {changed}'))
                self.refused(header, self.check)

    def test_archives_can_only_hold_files_and_folders(self):
        for link in ('wheel', 'sdist'):
            with self.subTest(link=link):
                self.build(link=link)
                self.refused('not a file or folder', self.check)


class Publishing(Release):
    def test_everything_is_there_before_anyone_can_see_it(self):
        said = self.publish()
        made = self.online[f'engine-v{VERSION}']
        digest = hashlib.sha256(self.wheel.read_bytes()).hexdigest()
        self.assertEqual({self.wheel.name, self.sdist.name, 'SHA256SUMS'}, set(made['files']))
        self.assertIn(f'{digest}  {self.wheel.name}', made['files']['SHA256SUMS'].decode())
        self.assertIn(digest, said)
        self.assertEqual(['view', 'create', 'download', 'edit'], [call[1] for call in self.calls])

    def test_it_is_never_the_latest_release_of_the_plugin(self):
        self.publish()
        for call in self.calls[1::2]:
            self.assertIn('--latest=false', call)

    def test_one_that_stopped_halfway_is_made_again(self):
        self.online[f'engine-v{VERSION}'] = {'isDraft': True, 'files': {}}
        self.publish()
        self.assertEqual(3, len(self.online[f'engine-v{VERSION}']['files']))

    def test_one_that_is_out_is_never_replaced(self):
        self.publish()
        before = dict(self.online[f'engine-v{VERSION}']['files'])
        self.build(extra={'src/metrics_agent/__init__.py': 'x = 2\n'})
        self.refused('already out.*differs.*never replaced', self.publish)
        self.assertEqual(before, self.online[f'engine-v{VERSION}']['files'])
        self.assertEqual(['view', 'download'], [call[1] for call in self.calls[-2:]])

    def test_a_download_that_differs_is_reported(self):
        self.download = lambda whole: whole + b'x'
        self.refused('differs', self.publish)
        self.assertTrue(self.online[f'engine-v{VERSION}']['isDraft'])
        self.assertNotIn('edit', [call[1] for call in self.calls])

    def test_a_failed_download_check_can_be_run_again(self):
        download = self.download

        def fail_once(whole):
            self.download = download
            raise TimeoutError('download timed out')

        self.download = fail_once
        with self.assertRaises(TimeoutError):
            self.publish()
        (self.dist / 'SHA256SUMS').unlink()
        self.assertIn(f'Released engine-v{VERSION}', self.publish())
        self.assertEqual(['view', 'create', 'download', 'view', 'delete', 'create', 'download', 'edit'],
                         [call[1] for call in self.calls])


@unittest.skipUnless((ROOT / 'engine').is_dir(), 'the engine is only on main')
class ThisEngine(unittest.TestCase):
    def test_its_lock_names_the_version_it_releases(self):
        self.assertIn(f'name = "atlan-analytics-engine"\nversion = "{engine.version(ROOT)}"', (ROOT / 'engine/uv.lock').read_text(encoding='utf-8'))

    def test_its_lock_describes_the_project_dependencies(self):
        project = (ROOT / engine.PROJECT).read_text(encoding='utf-8')
        lock = (ROOT / 'engine/uv.lock').read_text(encoding='utf-8')
        package, = [part for part in lock.split('[[package]]\n') if part.startswith('name = "atlan-analytics-engine"\n')]
        metadata, = re.findall(r'^\[package.metadata\]\nrequires-dist = \[\n(.*?)^\]', package, re.M | re.S)
        requirements = []
        for line in metadata.splitlines():
            item = re.fullmatch(r'\s*\{ name = "([^"]+)"(?:, marker = "([^"]+)")?, specifier = "([^"]+)" \},', line)
            self.assertIsNotNone(item, line)
            name, marker, specifier = item.groups()
            requirements.append(f'{name}{specifier}' + (f'; {marker}' if marker else ''))
        self.assertCountEqual(list(map(engine.requirement, requirements)),
                              list(map(engine.requirement, engine.project_metadata(project)['Requires-Dist'])))

    def test_its_packages_come_from_the_public_index(self):
        """`uv lock` writes down the index of whoever runs it, unless it is told not to read their settings."""
        lock = (ROOT / 'engine/uv.lock').read_text(encoding='utf-8')
        self.assertEqual({'https://pypi.org', 'https://files.pythonhosted.org'}, set(re.findall(r'https://[^/"]+', lock)))


if __name__ == '__main__':
    unittest.main()
