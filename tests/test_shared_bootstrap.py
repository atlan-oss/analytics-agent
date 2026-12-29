"""The bundled setup and launch paths work before the engine can be imported."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
MIGRATION = (ROOT / 'skills/migrate').is_dir()
SCRIPTS = ROOT / ('skills/migrate/scripts' if MIGRATION else 'skills/setup/scripts')
spec = importlib.util.spec_from_file_location('shared_prepare_test', SCRIPTS / 'prepare.py')
setup = importlib.util.module_from_spec(spec)
with mock.patch.object(sys, 'path', sys.path.copy()):
    spec.loader.exec_module(setup)
runtime = setup.locked_runtime
INFO = subprocess.CompletedProcess([], 0, b'{"python":"3.13.1","platform":"darwin","machine":"arm64"}', b'')
MISS = subprocess.CompletedProcess([], 1, b'', b'network connectivity is disabled')

after_the_relaunch = unittest.skipIf(sys.version_info < (3, 11), 'An older Python hands this step to a newer one.')


class Bootstrap(unittest.TestCase):
    def setUp(self):
        cache = self.enter(tempfile.TemporaryDirectory(prefix='café-'))
        self.enter(mock.patch.dict(os.environ, {'XDG_CACHE_HOME': cache}))
        self.enter(mock.patch.object(runtime.shutil, 'which', return_value='/usr/bin/uv'))
        self.enter(mock.patch.object(runtime, 'installed_python', return_value=sys.executable))
        self.enter(mock.patch.object(runtime, '_refresh_tried', set(), create=True))
        self.pins = self.enter(mock.patch.object(runtime, 'fingerprint', return_value='old'))
        self.uv = self.enter(mock.patch.object(runtime.subprocess, 'run', return_value=INFO))

    def enter(self, context):   # enterContext, which Python 3.9 doesn't have
        value = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        return value

    def cli(self, *args, status=0):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(setup.main(args), status)
        return json.loads(output.getvalue())

    @after_the_relaunch
    def test_feature_names_match_the_frozen_lock(self):
        import tomllib
        packages = tomllib.loads((ROOT / 'uv.lock').read_text(encoding='utf-8'))['package']
        project, = (package for package in packages if package['source'] == {'virtual': '.'})
        self.assertEqual(runtime.EXTRAS, set(project.get('optional-dependencies', {})))

    @after_the_relaunch
    def test_missing_python_plan_names_the_exact_managed_launcher(self):
        runtime.installed_python.side_effect = runtime.MissingPython(runtime.PYTHON_HELP)
        for version in ((3, 9), (3, 14)):
            with self.subTest(version=version), mock.patch.object(sys, 'version_info', version):
                plan = self.cli('--check', 'core')
            self.assertIn('Python 3.13', plan['python_download'])
            self.assertIn('--managed-python --python 3.13', plan['python_setup'])
            self.assertIn('--apply core', plan['python_setup'])
            self.assertEqual(plan['source'], 'PyPI and GitHub')
        self.uv.assert_not_called()

    def test_stock_mac_relaunches_the_same_bundled_entry(self):
        with mock.patch.object(sys, 'platform', 'darwin'), mock.patch.object(sys, 'version_info', (3, 9)), \
                mock.patch.object(sys.modules['__main__'], '__file__', str(SCRIPTS / 'prepare.py'), create=True), \
                mock.patch.object(sys, 'argv', ['prepare.py', '--check', 'core']), \
                mock.patch.object(runtime.subprocess, 'call', return_value=0) as relaunch, \
                self.assertRaises(SystemExit) as outcome:
            self.cli('--check', 'core')
        self.assertEqual(outcome.exception.code, 0)
        self.assertEqual(relaunch.call_args.args[0][-3:], [str(SCRIPTS / 'prepare.py'), '--check', 'core'])
        self.assertEqual(relaunch.call_args.kwargs['env']['PYTHONUTF8'], '1')

    def test_windows_uses_uv_and_keeps_process_text_utf8(self):
        with mock.patch.object(sys, 'platform', 'win32'), mock.patch.dict(os.environ, {'PYTHONUTF8': '0'}):
            self.assertIn('uv run', runtime.python_launcher())
            self.assertIn('--offline --no-python-downloads', runtime.python_launcher())
            self.assertEqual(runtime.environment()['PYTHONUTF8'], '1')
            self.assertEqual(runtime.decode_utf8('répertoire/name'.encode()), 'répertoire/name')

    def test_missing_and_damaged_tools_name_their_recovery_commands(self):
        self.uv.return_value = MISS
        self.assertIn(runtime.SETUP_COMMAND, runtime.check_ready(()))
        self.uv.return_value = subprocess.CompletedProcess([], 1, b'core', b'private diagnostic')
        problem = runtime.check_ready(())
        self.assertIn('uv cache clean atlan-analytics-engine', problem)
        self.assertIn(runtime.SETUP_COMMAND, problem)
        self.assertNotIn('private diagnostic', problem)

    @after_the_relaunch
    def test_warm_update_is_offline_and_a_cold_approved_update_downloads_once(self):
        self.cli('--apply', 'core')
        summary = runtime.summary_path()
        self.pins.return_value = 'new'
        self.uv.reset_mock()
        self.assertIsNone(runtime.check_ready(()))
        self.assertTrue(all('--offline' in call.args[0] for call in self.uv.call_args_list))

        self.pins.return_value = 'another'
        self.uv.reset_mock()
        self.uv.side_effect = [MISS, INFO, INFO]
        with contextlib.redirect_stderr(io.StringIO()) as output:
            self.assertIsNone(runtime.check_ready(()))
        self.assertEqual(len(output.getvalue().splitlines()), 1)
        self.assertEqual(sum('--offline' not in call.args[0] for call in self.uv.call_args_list), 1)
        self.assertEqual(json.loads(summary.read_text(encoding='utf-8'))['fingerprint'], 'another')

    @after_the_relaunch
    def test_update_hash_failure_keeps_the_last_successful_setup(self):
        self.cli('--apply', 'core')
        summary = runtime.summary_path()
        before = summary.read_bytes()
        self.pins.return_value = 'new'
        self.uv.side_effect = [MISS, subprocess.CompletedProcess([], 1, b'', b'hash mismatch, private')]
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(runtime.check_ready(()), runtime.FAILURES['runtime_integrity'])
        self.assertEqual(summary.read_bytes(), before)
