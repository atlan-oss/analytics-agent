"""Run a test program with only the packages that a plugin gives a person: offline, and without the tests' own."""
import atexit
import os
import shutil
import subprocess
import tempfile
import unittest
from functools import lru_cache
from pathlib import Path

ENGINE = Path(__file__).resolve().parents[1]
QUIET = ('--no-config', '--offline', '--no-python-downloads', '--quiet')


def environment(connectors=()):
    """`connectors` says which of powerbi, tableau and the warehouses the engine may use."""
    kept = {name: value for name, value in os.environ.items() if name not in ('PYTHONHOME', 'PYTHONPATH', 'VIRTUAL_ENV')}
    return {**kept, 'PYTHONPATH': str(ENGINE / 'src'), 'METRICS_AGENT_FEATURES': ','.join(sorted(connectors))}


@lru_cache(maxsize=None)
def python(extras, tests):
    """The Python of a fresh environment with exactly the locked packages. A test downloads nothing: it skips where they are not in
    uv's cache, and fails in an automated build, which fetched them first."""
    if not shutil.which('uv'):
        raise unittest.SkipTest('uv is not installed.')
    folder = tempfile.mkdtemp()
    atexit.register(shutil.rmtree, folder, True)
    chosen = [*([] if tests else ['--no-dev']), *(word for name in extras for word in ('--extra', name))]
    made = subprocess.run(['uv', 'sync', *QUIET, '--project', str(ENGINE), '--frozen', '--no-install-project', *chosen], capture_output=True, text=True,
                          env={**environment(), 'UV_PROJECT_ENVIRONMENT': folder})
    if made.returncode:
        problem = 'Fetch the packages first: uv sync --frozen --all-extras. ' + made.stderr[-300:]
        raise RuntimeError(problem) if os.environ.get('CI') else unittest.SkipTest(problem)
    return Path(folder) / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')


def run(args, connectors=(), extras=(), tests=False, **kwargs):
    kwargs.setdefault('capture_output', True)
    # What is installed for a warehouse is switched on too, as a plugin does it: its settings load only then.
    return subprocess.run([python(tuple(sorted(set(extras))), tests), '-P', *map(str, args)], env=environment({*connectors, *extras}), **kwargs)


def run_probe(program, *args, **kwargs):
    return run(['-c', program, *args], **kwargs)
