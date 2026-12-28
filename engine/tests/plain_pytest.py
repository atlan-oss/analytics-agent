"""The parts of pytest that the dashboard tests use, on unittest alone: fixtures, parametrize, raises, approx. A module that
imports this one is skipped where the engine's packages or DuckDB are not installed.

    import plain_pytest as pytest
    ...
    Tests = pytest.cases(globals())      # the last line: one test case for each test and each set of parameters
"""
import contextlib
import importlib.util
import inspect
import itertools
import math
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import types
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
for package in ('sqlglot', 'yaml', 'jsonschema', 'duckdb'):
    if importlib.util.find_spec(package) is None:
        raise unittest.SkipTest(f'{package} is not installed')


def fixture(function=None, *, scope='function', params=None, autouse=False):
    def mark(made):
        made.fixture = types.SimpleNamespace(scope=scope, params=params, autouse=autouse)
        return made
    return mark(function) if function else mark


def _parametrize(names, values, ids=None):
    names = [name.strip() for name in names.split(',')] if isinstance(names, str) else list(names)

    def mark(function):
        sets = [dict(zip(names, value if len(names) > 1 else (value,))) for value in values]
        function.parameters = [*getattr(function, 'parameters', []), sets]
        return function
    return mark


mark = types.SimpleNamespace(parametrize=_parametrize)


def skip(reason=''):
    raise unittest.SkipTest(reason)


def importorskip(name):
    if importlib.util.find_spec(name) is None:
        raise unittest.SkipTest(f'{name} is not installed')
    return importlib.import_module(name)


@contextlib.contextmanager
def raises(kinds, match=None):
    caught = types.SimpleNamespace(value=None)
    try:
        yield caught
    except kinds as error:
        caught.value = error
        assert match is None or re.search(match, str(error)), f'{match!r} is not in {error}'
        return
    raise AssertionError(f'{kinds} was not raised')


class approx:
    """Equal to about one part in a million, inside lists, tuples and dicts too."""

    def __init__(self, expected, rel=1e-6, abs=1e-12):
        self.expected, self.rel, self.abs = expected, rel, abs

    def same(self, got, want):
        if isinstance(want, dict):
            return isinstance(got, dict) and got.keys() == want.keys() and all(self.same(got[key], want[key]) for key in want)
        if isinstance(want, (list, tuple)):
            return isinstance(got, (list, tuple)) and len(got) == len(want) and all(map(self.same, got, want))
        if isinstance(want, (str, bytes, bool, type(None))) or isinstance(got, (str, type(None))):
            return got == want
        try:
            return math.isclose(float(got), float(want), rel_tol=self.rel, abs_tol=self.abs)
        except (TypeError, ValueError):
            return got == want

    def __eq__(self, got):
        return self.same(got, self.expected)

    def __repr__(self):
        return f'about {self.expected!r}'


class MonkeyPatch:
    def __init__(self):
        self.undone = []

    def setattr(self, target, name, value):
        self.undone.append((setattr, target, name, getattr(target, name)))
        setattr(target, name, value)

    def setitem(self, target, name, value):
        self.undone.append((dict.__setitem__, target, name, target[name]) if name in target else (dict.pop, target, name))
        target[name] = value

    def setenv(self, name, value):
        self._environ(name, value)

    def delenv(self, name, raising=True):
        self._environ(name, None)

    def _environ(self, name, value):
        before = os.environ.get(name)
        self.undone.append((lambda: os.environ.pop(name, None),) if before is None else (os.environ.__setitem__, name, before))
        os.environ.pop(name, None) if value is None else os.environ.__setitem__(name, value)

    def undo(self):
        for call, *arguments in reversed(self.undone):
            call(*arguments)
        self.undone.clear()


class _Run:
    """The fixtures of one module: what is made once for all of its tests, and what each test gets anew."""

    def __init__(self, names):
        self.names = names
        self.kept, self.closing = {}, []

    def _folder(self, name):
        folder = Path(tempfile.mkdtemp(prefix=f'{name}_')).resolve()
        self.closing.append(lambda: shutil.rmtree(folder, ignore_errors=True))
        return folder

    def made(self, name, mine, closing, given):
        if name in given:
            return given[name]
        if name in mine:
            return mine[name]
        if name in self.kept:
            return self.kept[name]
        if name == 'tmp_path':
            folder = tempfile.mkdtemp()
            closing.append(lambda: shutil.rmtree(folder, ignore_errors=True))
            mine[name] = Path(folder).resolve()
            return mine[name]
        if name == 'tmp_path_factory':
            return types.SimpleNamespace(mktemp=self._folder)
        if name == 'monkeypatch':
            mine[name] = MonkeyPatch()
            closing.append(mine[name].undo)
            return mine[name]
        function = self.names[name]
        shared = function.fixture.scope != 'function'
        store, ends = (self.kept, self.closing) if shared else (mine, closing)
        value = function(**{each: self.made(each, mine, ends, given) for each in inspect.signature(function).parameters})
        if inspect.isgenerator(value):
            steps, value = value, next(value)
            ends.append(lambda: next(steps, None))
        store[name] = value
        return value


def _label(value):
    return re.sub(r'\W+', '_', value if isinstance(value, str) else getattr(value, '__name__', repr(value)))[:40].strip('_')


def cases(names):
    """A TestCase with a method for each `test_` function in `names`, a module's globals."""
    run = _Run({name: value for name, value in names.items() if callable(value) and hasattr(value, 'fixture')})
    always = [name for name, value in run.names.items() if value.fixture.autouse]

    def method(function, given):
        def test(self):
            mine, closing = {}, []
            try:
                for name in always:
                    run.made(name, mine, closing, given)
                function(**{each: run.made(each, mine, closing, given) for each in inspect.signature(function).parameters})
            finally:
                for close in reversed(closing):
                    close()
        test.__doc__ = None
        return test

    def close(cls):
        for each in reversed(run.closing):
            each()
        run.closing.clear()
        run.kept.clear()
    found = {'tearDownClass': classmethod(close), '__module__': names['__name__'], 'maxDiff': None}
    for name, function in list(names.items()):
        if not name.startswith('test_') or not inspect.isfunction(function) or function.__module__ != names['__name__']:
            continue
        for number, chosen in enumerate(itertools.product(*getattr(function, 'parameters', []))):
            given = {key: value for each in chosen for key, value in each.items()}
            label = '_'.join(filter(None, map(_label, given.values())))[:80]
            found[f'{name}__{number:02}_{label}' if given else name] = method(function, given)
    return type('Tests', (unittest.TestCase,), found)
