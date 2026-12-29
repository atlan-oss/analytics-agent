"""The bundled setup and launch paths work before the engine can be imported."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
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
WHICH, FIND = shutil.which, runtime.installed_python   # the real ones: `setUp` replaces them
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

    @unittest.skipIf(os.name == 'nt', 'a link to Python cannot start it there')
    def test_uvs_own_python_is_known_by_its_file_not_by_its_folder(self):
        # Homebrew's Python calls itself /opt/homebrew/opt/..., while uv puts /opt/homebrew/bin first on the PATH.
        folder = Path(self.enter(tempfile.TemporaryDirectory())).resolve()
        real, linked, other = (folder / name for name in ('opt', 'bin', 'person'))
        for place in (real, linked, other):
            place.mkdir()
        for python in (real / 'python3.13', other / 'python3'):
            python.write_text('', encoding='utf-8')
            python.chmod(0o700)
        (linked / 'python3.13').symlink_to(real / 'python3.13')
        (linked / 'python3').symlink_to(real / 'python3.13')
        env = {key: value for key, value in os.environ.items() if key != runtime._HOST_PATH}
        with mock.patch.object(sys, 'executable', str(real / 'python3.13')), mock.patch.object(runtime.shutil, 'which', WHICH):
            for path, first in (((linked,), 'uv run'), ((linked, other), 'python3')):
                with self.subTest(path), mock.patch.dict(os.environ, {**env, 'UV_RUN_RECURSION_DEPTH': '1',
                                                                      'PATH': os.pathsep.join(map(str, path))}, clear=True):
                    self.assertTrue(runtime.python_launcher().startswith(first), runtime.python_launcher())
            with mock.patch.dict(os.environ, {**env, 'PATH': str(linked)}, clear=True):
                os.environ.pop('UV_RUN_RECURSION_DEPTH', None)
                self.assertEqual('python3', runtime.python_launcher(), 'without uv it is the person\'s own')

    NO_WRITE = 'error: failed to open file `/private-detail/uv/sdists-v9/.git`: {} (os error 1)'
    NO_NETWORK = ("thread 'main2' panicked at /private-detail/system-configuration-0.6.1/src/dynamic_store.rs:154:1:\nAttempted to create a NULL object.\n\n"
                  "thread 'main' panicked at /private-detail/uv/crates/uv/src/lib.rs:2409:10:\nTokio executor failed, was there a panic?: Any { .. }")

    def said(self, stderr, env=None, *, setup=False):
        plain = {key: value for key, value in os.environ.items() if not key.startswith('CODEX_SANDBOX')}
        self.uv.return_value = subprocess.CompletedProcess([], 2, b'', stderr.encode())
        with mock.patch.dict(os.environ, {**plain, **(env or {})}, clear=True):
            if not setup:
                return runtime.check_ready(())
            with self.assertRaises(ValueError) as refused:
                runtime.prepare(())
            return str(refused.exception)

    def test_a_sandbox_is_named_and_only_this_command_goes_outside_it(self):
        """What uv says in Codex's own sandbox on a Mac, without its folder and without the network."""
        inside = {'CODEX_SANDBOX_NETWORK_DISABLED': '1'}
        for stderr, env in ((self.NO_WRITE.format('Operation not permitted'), None), (self.NO_NETWORK, None), (self.NO_WRITE.format('Permission denied'), inside),
                            (self.NO_WRITE.format('Read-only file system'), inside), ("thread 'main' panicked at uv/src/lib.rs:1:1:\nTokio executor failed", {'CODEX_SANDBOX': 'seatbelt'})):
            for setup in (False, True):
                with self.subTest(stderr=stderr[-60:], setup=setup):
                    self.assertEqual(self.said(stderr, env, setup=setup), runtime.SANDBOX_HELP)
        for word in ('sandbox', 'this one command', 'Ask'):
            self.assertIn(word, runtime.SANDBOX_HELP)
        for word in ('Update uv', 'Prepare', 'turn off', 'private-detail'):
            self.assertNotIn(word, runtime.SANDBOX_HELP)

    def test_a_download_that_a_sandbox_blocks_is_no_missing_network(self):
        failed = 'error: Failed to download a wheel: dns error: private-detail'
        inside = {'CODEX_SANDBOX_NETWORK_DISABLED': '1'}
        self.assertEqual(self.said(failed, inside, setup=True), runtime.SANDBOX_HELP)
        self.assertIn('Check network access', self.said(failed, setup=True))
        self.assertNotIn('sandbox', self.said(failed, inside), 'without a download, only the packages can be missing')

    def test_outside_a_sandbox_the_old_advice_stays_where_it_is_true(self):
        self.assertIn('Update uv', self.said("thread 'main' panicked at uv/src/lib.rs:1:1:\nTokio executor failed"))
        said = self.said(self.NO_WRITE.format('Permission denied'))
        self.assertIn('who owns', said)
        self.assertNotIn('private-detail', said)

    def test_a_newer_python_is_found_without_writing_to_the_package_folder(self):
        # On a stock Mac every step looks for one first. In Codex's sandbox uv may not write there, so each step asked the person.
        self.uv.return_value = subprocess.CompletedProcess([], 0, sys.executable.encode(), b'')
        self.assertEqual(sys.executable, FIND())
        asked = self.uv.call_args.args[0]
        self.assertEqual(['python', 'find'], asked[1:3])
        self.assertIn('--no-cache', asked)

    def test_a_failed_step_says_only_what_the_sandbox_needs(self):
        # No "set up the tools" beside it: setup can't help there. Every step that starts a tool takes its words from here.
        self.assertEqual(runtime.failure(self.NO_WRITE.format('Operation not permitted'), features=['duckdb']), runtime.SANDBOX_HELP)

    def test_missing_and_damaged_tools_name_their_recovery_commands(self):
        self.uv.return_value = MISS
        self.assertIn(runtime.SETUP_COMMAND, runtime.check_ready(()))
        self.uv.return_value = subprocess.CompletedProcess([], 1, b'core', b'private diagnostic')
        problem = runtime.check_ready(())
        self.assertIn('uv cache clean analytics-engine', problem)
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
