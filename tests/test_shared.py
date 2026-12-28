"""The plugin's pre-install scripts follow the engine, even without importing it."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class Shared(unittest.TestCase):
    def run_tool(self, tool, *args):
        return subprocess.run([sys.executable, str(tool), *args], capture_output=True, encoding='utf-8')

    def test_the_ask_copies_match_the_engine(self):
        done = self.run_tool(ROOT / 'tools/shared.py', 'check')
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, 'ok\n', ''))
        for name in ('metric.py', 'trident.py'):
            self.assertEqual((ROOT / 'skills/ask/scripts' / name).read_bytes(),
                             (ROOT / 'engine/src/metrics_agent/bootstrap' / name).read_bytes())

    def test_check_detects_drift_and_update_restores_the_copy(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tool = root / 'tools/shared.py'
            tool.parent.mkdir()
            shutil.copyfile(ROOT / 'tools/shared.py', tool)
            scripts = root / 'skills/ask/scripts'
            scripts.mkdir(parents=True)
            source = root / 'engine/src/metrics_agent/bootstrap'
            source.mkdir(parents=True)
            for name in ('metric.py', 'trident.py'):
                (source / name).write_bytes(b'pass\n')
            (scripts / 'metric.py').write_bytes(b'pass\r\n')
            different = self.run_tool(tool, 'check')
            self.assertEqual(different.returncode, 1)
            self.assertIn('skills/ask/scripts/metric.py', different.stdout)
            self.assertIn('skills/ask/scripts/trident.py', different.stdout)
            self.assertEqual((scripts / 'metric.py').read_bytes(), b'pass\r\n')
            self.assertEqual(self.run_tool(tool, 'update').returncode, 0)
            self.assertEqual(self.run_tool(tool, 'check').returncode, 0)

    @unittest.skipUnless(os.environ.get('ANALYTICS_ENGINE_WHEEL'), 'set ANALYTICS_ENGINE_WHEEL to a local engine wheel')
    def test_installed_wheel_equal_different_and_missing(self):
        import zipfile

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            site = root / 'site'
            with zipfile.ZipFile(os.environ['ANALYTICS_ENGINE_WHEEL']) as wheel:
                wheel.extractall(site)
            tool = root / 'tools/shared.py'
            tool.parent.mkdir()
            shutil.copyfile(ROOT / 'tools/shared.py', tool)
            scripts = root / 'skills/migrate/scripts'
            scripts.mkdir(parents=True)
            (root / 'uv.lock').write_text('[[package]]\nname = "atlan-analytics-engine"\nversion = "1.0.0"\n',
                                          encoding='utf-8')

            def run(*args, path=site):
                return subprocess.run([sys.executable, '-S', str(tool), *args], capture_output=True, encoding='utf-8',
                                      env={**os.environ, 'PYTHONPATH': str(path)})

            absent = run('check', path=root)
            self.assertEqual((absent.returncode, absent.stderr), (3, ''))
            self.assertEqual(len(absent.stdout.splitlines()), 1)
            self.assertIn('1.0.0', absent.stdout)
            self.assertEqual(run('update').returncode, 0)
            self.assertEqual(run('check').returncode, 0)
            (scripts / 'prepare.py').write_bytes(b'pass\n')
            different = run('check')
            self.assertEqual(different.returncode, 1)
            self.assertIn('skills/migrate/scripts/prepare.py', different.stdout)
            (root / 'uv.lock').write_text('[[package]]\nname = "atlan-analytics-engine"\nversion = "1.1.0"\n',
                                          encoding='utf-8')
            wrong = run('check')
            self.assertEqual((wrong.returncode, wrong.stdout, wrong.stderr),
                             (3, 'atlan-analytics-engine 1.1.0 is not installed.\n', ''))
