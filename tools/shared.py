#!/usr/bin/env python3
"""Check or update the scripts a plugin ships before the engine is installed."""
import argparse
from importlib import metadata, util
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
ENGINE = 'atlan-analytics-engine'
BOOTSTRAP = Path('metrics_agent/bootstrap')
MISSING_ENGINE = 3
RULES = ('metric.py', 'trident.py')
RUNTIME = ('locked_runtime.py', 'runtime_check.py')


def copies(root):
    migrate = Path('skills/migrate/scripts')
    if (root / migrate).is_dir():
        return {name: migrate / name for name in (*RULES, *RUNTIME, 'prepare.py', 'shown.py')}
    paths = {name: Path('skills/ask/scripts') / name for name in RULES}
    if (root / 'skills/setup/scripts').is_dir():
        paths.update((name, Path(name)) for name in RUNTIME)
        paths['prepare.py'] = Path('skills/setup/scripts/prepare.py')
        paths['shown.py'] = Path('skills/build/scripts/shown.py')
    return paths


def source(root):
    local = root / 'engine/src' / BOOTSTRAP
    if local.is_dir():
        return local
    engine = util.find_spec('metrics_agent')
    if engine and engine.origin:
        package = Path(engine.origin).resolve().parent
        if package.parent.name == 'src' and (package / 'bootstrap').is_dir():
            return package / 'bootstrap'
    lock = (root / 'uv.lock').read_text(encoding='utf-8')
    for package in re.split(r'^\[\[package\]\]\s*$', lock, flags=re.M)[1:]:
        if re.search(rf'^name = "{ENGINE}"$', package, re.M):
            pin = re.search(r'^version = "([^"]+)"$', package, re.M)
            if pin:
                break
    else:
        raise ValueError(f'uv.lock does not pin {ENGINE}.')
    version = pin[1]
    for dist in metadata.distributions(name=ENGINE):
        if dist.version == version:
            return Path(dist.locate_file(BOOTSTRAP))
    raise LookupError(f'{ENGINE} {version} is not installed.')


def compare(root, *, update=False):
    try:
        canonical = source(root)
        files = [(path, (canonical / name).read_bytes()) for name, path in copies(root).items()]
    except LookupError as error:
        return MISSING_ENGINE, [str(error)]
    except (OSError, ValueError) as error:
        return 1, [str(error)]

    problems = []
    for path, expected in files:
        target = root / path
        try:
            if target.is_symlink() or not target.resolve().is_relative_to(root):
                problems.append(f'{path.as_posix()}: expected a file inside the plugin')
            elif not target.is_file() or target.read_bytes() != expected:
                if update:
                    target.write_bytes(expected)
                else:
                    problems.append(f'{path.as_posix()}: differs from the engine. Run python3 tools/shared.py update.')
        except OSError as error:
            problems.append(str(error))
    return int(bool(problems)), problems


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('action', choices=('check', 'update'))
    status, problems = compare(ROOT, update=cli.parse_args().action == 'update')
    print('\n'.join(problems) or 'ok')
    return status


if __name__ == '__main__':
    raise SystemExit(main())
