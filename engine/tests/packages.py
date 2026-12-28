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
    """`connectors` says which of powerbi and tableau the engine may use to fetch from a link."""
    kept = {name: value for name, value in os.environ.items() if name not in ('PYTHONHOME', 'PYTHONPATH', 'VIRTUAL_ENV')}
    return {**kept, 'PYTHONPATH': str(ENGINE / 'src'), 'METRICS_AGENT_FEATURES': ','.join(sorted(connectors))}


@lru_cache(maxsize=None)
def command(extras, tests):
    """Skips where the packages are not in uv's cache: a test downloads nothing."""
    if not shutil.which('uv'):
        raise unittest.SkipTest('uv is not installed.')
    folder = tempfile.mkdtemp()
    atexit.register(shutil.rmtree, folder, True)
    pinned = Path(folder) / 'pinned.txt'
    chosen = [*([] if tests else ['--no-dev']), *(word for name in extras for word in ('--extra', name))]
    subprocess.run(['uv', 'export', *QUIET, '--project', str(ENGINE), '--frozen', '--no-emit-project', *chosen, '--output-file', str(pinned)],
                   check=True, stdout=subprocess.DEVNULL)
    ready = ['uv', 'run', *QUIET, '--no-project', '--isolated', '--no-build', '--python', '>=3.11,<3.14', '--with-requirements', str(pinned), 'python', '-P']
    tried = subprocess.run([*ready, '-c', 'import metrics_agent'], capture_output=True, text=True, env=environment())
    if tried.returncode:
        raise unittest.SkipTest('Fetch the packages first: uv sync --frozen --all-extras. ' + tried.stderr[-300:])
    return ready


def run(args, connectors=(), extras=(), tests=False, **kwargs):
    kwargs.setdefault('capture_output', True)
    return subprocess.run([*command(tuple(sorted(set(extras))), tests), *map(str, args)], env=environment(connectors), **kwargs)


def run_probe(program, *args, **kwargs):
    return run(['-c', program, *args], **kwargs)
