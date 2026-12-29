"""The plugin's pre-install scripts follow the engine, even without importing it."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def wheel_version():
    return Path(os.environ['ANALYTICS_ENGINE_WHEEL']).name.split('-')[1]


class Shared(unittest.TestCase):
    def run_tool(self, tool, *args):
        return subprocess.run([sys.executable, str(tool), *args], capture_output=True, encoding='utf-8')

    def test_the_ask_copies_match_the_engine(self):
        done = self.run_tool(ROOT / 'tools/shared.py', 'check')
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, 'ok\n', ''))
        self.assertEqual((ROOT / 'skills/ask/scripts/metric.py').read_bytes(),
                         (ROOT / 'engine/src/metrics_agent/bootstrap/metric.py').read_bytes())

    def test_a_copy_that_is_newer_than_the_engine_is_held_to_one_exact_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tool, copy = root / 'tools/shared.py', root / 'skills/ask/scripts/trident.py'
            for name in ('tools/shared.py', 'skills/ask/scripts/metric.py', 'skills/ask/scripts/trident.py',
                         'engine/src/metrics_agent/bootstrap/metric.py', 'engine/src/metrics_agent/bootstrap/trident.py'):
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / name, root / name)
            self.assertEqual(self.run_tool(tool, 'check').returncode, 0)
            for wrong in (copy.read_bytes() + b'\n', (root / 'engine/src/metrics_agent/bootstrap/trident.py').read_bytes()):
                copy.write_bytes(wrong)
                for action in ('update', 'check'):
                    done = self.run_tool(tool, action)
                    self.assertEqual(done.returncode, 1)
                    self.assertIn('skills/ask/scripts/trident.py: newer in the plugins', done.stdout)
                self.assertEqual(copy.read_bytes(), wrong)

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

    def test_a_plugin_can_copy_to_its_own_skill(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tool = root / 'tools/shared.py'
            tool.parent.mkdir()
            shutil.copyfile(ROOT / 'tools/shared.py', tool)
            scripts = Path('skills/read-dashboard/scripts')
            (root / scripts).mkdir(parents=True)
            source = root / 'engine/src/metrics_agent/bootstrap'
            source.mkdir(parents=True)
            names = ('metric.py', 'trident.py', 'locked_runtime.py', 'runtime_check.py', 'prepare.py', 'shown.py', 'drawn.py')
            for name in names:
                (source / name).write_text(f'# {name}\n', encoding='utf-8')
            for action in ('update', 'check'):
                done = self.run_tool(tool, action, '--scripts', str(scripts))
                self.assertEqual((0, 'ok\n', ''), (done.returncode, done.stdout, done.stderr))
            self.assertEqual(set(names), {file.name for file in (root / scripts).iterdir()})
            for name in names:
                self.assertEqual((source / name).read_bytes(), (root / scripts / name).read_bytes())

    def test_a_source_checkout_must_match_the_plugin_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tool = root / 'plugin/tools/shared.py'
            tool.parent.mkdir(parents=True)
            shutil.copyfile(ROOT / 'tools/shared.py', tool)
            scripts = root / 'plugin/skills/ask/scripts'
            scripts.mkdir(parents=True)
            checkout = root / 'checkout'
            source = checkout / 'src/metrics_agent/bootstrap'
            source.mkdir(parents=True)
            (source.parent / '__init__.py').touch()
            for name in ('metric.py', 'trident.py'):
                (source / name).write_bytes(b'pass\n')
                (scripts / name).write_bytes(b'pass\n')
            (root / 'plugin/uv.lock').write_text('[[package]]\nname = "analytics-engine"\nversion = "8.8.8"\n',
                                                 encoding='utf-8')
            project = checkout / 'pyproject.toml'

            def check(version):
                project.write_text(f'[project]\nname = "analytics-engine"\nversion = "{version}"\n', encoding='utf-8')
                return subprocess.run([sys.executable, '-S', str(tool), 'check'], capture_output=True, text=True,
                                      env={**os.environ, 'PYTHONPATH': str(checkout / 'src')}, encoding='utf-8')

            wrong = check('7.7.7')
            self.assertEqual((3, ''), (wrong.returncode, wrong.stderr))
            self.assertIn('8.8.8', wrong.stdout)
            right = check('8.8.8')
            self.assertEqual((0, 'ok\n'), (right.returncode, right.stdout))
            self.assertIn(str(source.resolve()), right.stderr)

    @unittest.skipUnless(os.environ.get('ANALYTICS_ENGINE_WHEEL'), 'set ANALYTICS_ENGINE_WHEEL to a local engine wheel')
    def test_installed_wheel_equal_different_and_missing(self):
        import zipfile

        version = wheel_version()
        wrong_version = '0.0.1' if version == '0.0.0' else '0.0.0'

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
            (root / 'uv.lock').write_text(f'[[package]]\nname = "analytics-engine"\nversion = "{version}"\n',
                                          encoding='utf-8')

            def run(*args, path=site):
                return subprocess.run([sys.executable, '-S', str(tool), *args], capture_output=True, encoding='utf-8',
                                      env={**os.environ, 'PYTHONPATH': str(path)})

            absent = run('check', path=root)
            self.assertEqual((absent.returncode, absent.stderr), (3, ''))
            self.assertEqual(len(absent.stdout.splitlines()), 1)
            self.assertIn(version, absent.stdout)
            self.assertEqual(run('update').returncode, 0)
            self.assertEqual(run('check').returncode, 0)
            (scripts / 'prepare.py').write_bytes(b'pass\n')
            different = run('check')
            self.assertEqual(different.returncode, 1)
            self.assertIn('skills/migrate/scripts/prepare.py', different.stdout)
            (root / 'uv.lock').write_text(f'[[package]]\nname = "analytics-engine"\nversion = "{wrong_version}"\n',
                                          encoding='utf-8')
            wrong = run('check')
            self.assertEqual((wrong.returncode, wrong.stdout, wrong.stderr),
                             (3, f'analytics-engine {wrong_version} is not installed.\n', ''))

    @unittest.skipUnless(os.environ.get('ANALYTICS_ENGINE_WHEEL'), 'set ANALYTICS_ENGINE_WHEEL to a local engine wheel')
    def test_the_installed_wheel_can_judge_and_read(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'Sales.rdl'
            shutil.copyfile(ROOT / 'engine/tests/fixtures/powerbi/Sales.rdl', source)

            installed = subprocess.check_output(
                [sys.executable, '-I', '-c',
                 'from importlib.metadata import version; print(version("analytics-engine"))'],
                cwd=root, text=True, encoding='utf-8').strip()
            self.assertEqual(wheel_version(), installed)

            def dashboard(*args):
                done = subprocess.run([sys.executable, '-I', '-m', 'metrics_agent.dashboard', *map(str, args)],
                                      cwd=root, capture_output=True, text=True, encoding='utf-8')
                self.assertEqual(0, done.returncode, done.stderr or done.stdout)
                self.assertEqual('', done.stderr)
                return json.loads(done.stdout)

            results = root / 'results.json'
            results.write_text('{"metric":{"rows":[[7]]},"dashboard":{"rows":[[7]]}}', encoding='utf-8')
            self.assertEqual({'ok': True, 'status': 'same'}, dashboard('judge', results))
            request = root / 'request.json'
            request.write_text(json.dumps({'tool': 'powerbi', 'dialect': 'sqlite', 'path': str(source),
                                           'folder': str(root / 'read')}), encoding='utf-8')
            reply = dashboard(request)
            self.assertIs(reply['ok'], True)
            sale, = reply['read']['numbers']
            self.assertIn("status = 'Paid'", sale['sql'])
