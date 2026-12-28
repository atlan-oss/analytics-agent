"""Run the engine's steps on a dashboard file, the ones that translate.py runs. The dashboard tests describe their run with the
flags of an older command, and this turns those into the run file that the first step reads."""
import contextlib
import importlib
import io
import json
import os
from pathlib import Path
import sys
import traceback
import types

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src/metrics_agent'
DATA = SRC / 'data'
READER_DATA = SRC / 'plugs/readers/data'


def step(script, *arguments, env=None):
    """One step in this process: a step takes far less time than starting Python for it. Gives what a command gives."""
    name = Path(script).stem
    said, errors, before, code = io.StringIO(), io.StringIO(), (sys.argv, dict(os.environ)), 0
    sys.argv = [name, *map(str, arguments)]
    os.environ.update({'METRICS_AGENT_ATTENDED': '1', **(env or {})})
    try:
        with contextlib.redirect_stdout(said), contextlib.redirect_stderr(errors):
            importlib.import_module(f'metrics_agent.stages.{name}').main()
    except SystemExit as stop:
        code = stop.code if isinstance(stop.code, int) else 1 if stop.code else 0
        errors.write('' if isinstance(stop.code, int) or not stop.code else str(stop.code))
    except Exception:
        code = 1
        errors.write(traceback.format_exc())
    finally:
        sys.argv = before[0]
        os.environ.clear()
        os.environ.update(before[1])
    return types.SimpleNamespace(returncode=code, stdout=said.getvalue(), stderr=errors.getvalue())


def s0_argv(run, flags, env=None, publish_target=None):
    """The first step's own arguments for these flags, with the run file written beside the run's folder."""
    given = dict(zip(flags[::2], flags[1::2]))
    listed = Path(given['--tables-file']) if '--tables-file' in given else None
    settings = {'bi': given['--bi'], **({'bi_vendor': given['--bi-vendor']} if '--bi-vendor' in given else {})}
    config = {'version': 1, 'scope': given.get('--scope', 'test'), 'dialect': given['--dialect'], 'mode': 'standalone',
              'inputs': {'history': [], 'schema': [], 'bi': ['local-files'], 'sql_check': None},
              'settings': {'local-files': settings}, 'witness_mode': 'parse', 'publish': ['files'], 'observers': [],
              **({'tables': [line.strip() for line in listed.read_text(encoding='utf-8').splitlines() if line.strip()]} if listed else {})}
    run = Path(run)
    run.mkdir(parents=True, exist_ok=True)
    path = run.parent / f'{run.name}.config.json'
    path.write_text(json.dumps(config), encoding='utf-8')
    return ['--config', str(path)]


class Runner:
    def __init__(self, run, env=None):
        self.run, self.env = Path(run), env

    def stage(self, script, *flags, check=True):
        arguments = s0_argv(self.run, flags) if script == 's0_inputs.py' else flags
        done = step(script, '--run', self.run, *arguments, env=self.env)
        if check and done.returncode:
            raise AssertionError(f'{script} stopped: {done.stderr[-2500:]}')
        return done

    def read(self, name):
        return json.loads((self.run / name).read_text(encoding='utf-8'))
