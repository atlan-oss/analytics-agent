"""Run synthetic acceptance probes with the engine and extras from the plugin lock."""
from pathlib import Path
import subprocess

PLUGIN = Path(__file__).resolve().parents[2]
MODULE = PLUGIN / 'skills/metrics-generation/modules/metrics'


def run_probe(program, *args, features=('duckdb',), conformance=False, **kwargs):
    """Run against the checkout engine and packages in the test interpreter."""
    import importlib.util
    import sys
    import unittest

    modules = {'databricks': 'databricks', 'snowflake': 'snowflake', 'powerbi': 'azure',
               'postgres': 'psycopg', 'pbix': 'pbixray', 'duckdb': 'duckdb'}
    needed = {'yaml', 'sqlglot', 'jsonschema'} | {modules[name] for name in features if name in modules}
    if conformance:
        needed.add('pytest')
    missing = sorted(name for name in needed if importlib.util.find_spec(name) is None)
    if missing:
        raise unittest.SkipTest('Missing test packages: ' + ', '.join(missing))
    bootstrap = f"import sys; sys.path[:0] = [{str(MODULE)!r}, {str(PLUGIN)!r}, {str(PLUGIN / 'engine/src')!r}]; "
    kwargs.setdefault('capture_output', True)
    return subprocess.run([sys.executable, '-c', bootstrap + '\n' + program, *map(str, args)], **kwargs)
