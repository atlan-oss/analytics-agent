"""A package that was damaged after its download names what repairs it. Setup alone would take the damaged copy again."""
import base64
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import ModuleType
import unittest
from unittest import mock

BOOTSTRAP = Path(__file__).resolve().parents[1] / 'src/metrics_agent/bootstrap'


class DamagedPackages(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root, self.site = Path(folder.name), Path(folder.name) / 'site'
        shutil.copy(BOOTSTRAP / 'runtime_check.py', self.root)
        (self.root / 'package_words.py').write_text("IMPORTS = {'core': ('sample',)}\n", encoding='utf-8')
        files = {'sample/__init__.py': 'A = 1\n', 'sample/later.py': 'B = 2\n'}   # nothing imports later.py at the start
        listed = []
        for name, text in files.items():
            path = self.site / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding='utf-8')
            listed.append(f'{name},sha256={base64.urlsafe_b64encode(hashlib.sha256(path.read_bytes()).digest()).rstrip(b"=").decode()},{len(text)}')
        info = self.site / 'sample_package-1.0.dist-info'
        info.mkdir()
        (info / 'METADATA').write_text('Metadata-Version: 2.1\nName: sample-package\nVersion: 1.0\n', encoding='utf-8')
        (info / 'RECORD').write_text('\n'.join([*listed, '../../bin/sample,sha256=changed-by-the-installer,1', 'sample_package-1.0.dist-info/RECORD,,']), encoding='utf-8')

    def check(self, *arguments):
        done = subprocess.run([sys.executable, '-S', '-B', str(self.root / 'runtime_check.py'), *arguments], capture_output=True, encoding='utf-8',
                              env={**os.environ, 'PYTHONPATH': str(self.site)})
        return done.returncode, done.stdout.strip()

    def test_a_whole_package_passes(self):
        self.assertEqual(0, self.check('--verify')[0], self.check('--verify'))

    def test_a_file_that_changed_or_is_gone_names_its_package(self):
        later = self.site / 'sample/later.py'
        later.write_text('import (', encoding='utf-8')
        self.assertEqual((1, 'damaged sample-package'), self.check('--verify'))
        self.assertEqual(0, self.check()[0], 'a normal start only looks whether the packages are there')
        later.unlink()
        self.assertEqual((1, 'damaged sample-package'), self.check('--verify'))

    def test_a_damaged_description_still_names_its_package(self):
        info = self.site / 'sample_package-1.0.dist-info'
        listed = info / 'RECORD'
        name = 'sample_package-1.0.dist-info/METADATA'
        whole = base64.urlsafe_b64encode(hashlib.sha256((info / 'METADATA').read_bytes()).digest()).rstrip(b'=').decode()
        listed.write_text(listed.read_text(encoding='utf-8') + f'\n{name},sha256={whole},50', encoding='utf-8')
        self.assertEqual(0, self.check('--verify')[0])
        (info / 'METADATA').write_text('', encoding='utf-8')
        self.assertEqual((1, 'damaged sample-package'), self.check('--verify'))

    def test_a_list_from_windows_or_one_that_was_cut_off_is_no_damage(self):
        listed = self.site / 'sample_package-1.0.dist-info/RECORD'
        listed.write_text(listed.read_text(encoding='utf-8') + '\n..\\..\\Scripts\\sample.exe,sha256=changed-by-the-installer,1\nsample/la', encoding='utf-8')
        self.assertEqual(0, self.check('--verify')[0], self.check('--verify'))

    def test_the_message_names_the_command_that_repairs_it(self):
        words = ModuleType('package_words')
        vars(words).update(ROOT=self.root, SCRIPTS=BOOTSTRAP, FEATURES={}, CORE='reading', SETUP='setup', ENV_PREFIX='SAMPLE', NAME='Sample', STDLIB_FEATURES=set(),
                           SETUP_ACTION='Set it up again.', START_ACTION='', MISSING_ACTION='', TRACK_HOST=False)
        with mock.patch.dict(sys.modules, {'package_words': words}), mock.patch.object(sys, 'path', [str(BOOTSTRAP), *sys.path]):
            sys.modules.pop('locked_runtime', None)
            import locked_runtime
        for said, expected in (('damaged sqlglot', 'uv cache clean sqlglot'), ('damaged x; rm -rf /', 'could not start')):
            with mock.patch.object(locked_runtime.subprocess, 'run', return_value=subprocess.CompletedProcess([], 1, said.encode(), b'')), \
                    self.assertRaisesRegex(ValueError, expected) as problem:
                locked_runtime._probe(['uv', '--offline'], (), verify=True)
            self.assertNotIn('rm -rf', str(problem.exception))


if __name__ == '__main__':
    unittest.main()
