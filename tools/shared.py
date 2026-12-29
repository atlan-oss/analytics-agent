#!/usr/bin/env python3
"""Check or update the scripts a plugin ships before the engine is installed."""
import argparse
from contextlib import suppress
import hashlib
from importlib import metadata, util
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
ENGINE = 'analytics-engine'
BOOTSTRAP = Path('metrics_agent/bootstrap')
MISSING_ENGINE = 3
RULES = ('metric.py', 'trident.py')
RUNTIME = ('locked_runtime.py', 'runtime_check.py')
# A file that is newer in both plugins than in the engine, which only hands it out: the engine's file, and the one that belongs in its place.
# trident.py no longer stores the key for an upload, and locked_runtime.py says when an app's sandbox is what stops the tools. The next engine
# takes them over, and then these lines can go.
NEWER = {'154406d9f479e047a21e9838b44e0f9a1244865e93ea2bafc1794bf553533465': 'c7f92713575a5ea9d1a01155aed0b2ac07e20b9dc639347ca7cfd8f97f4e0a31',
         '9985dbf1718ee4a22e27b46ddf9df955128e284bb73dd10f093901571a0d393f': '51fb80373510b4810aec806219d5ee9aba6ccf6fefb9b6e5af0fafb065ab6241'}


def copies(root, scripts=None):
    if scripts is not None:
        if scripts.is_absolute() or not scripts.is_relative_to('skills') or '..' in scripts.parts:
            raise ValueError('--scripts must name a folder inside skills.')
        return {name: scripts / name for name in (*RULES, *RUNTIME, 'prepare.py', 'shown.py', 'drawn.py')}
    migrate = Path('skills/migrate/scripts')
    if (root / migrate).is_dir():
        return {name: migrate / name for name in (*RULES, *RUNTIME, 'prepare.py', 'shown.py', 'drawn.py')}
    paths = {name: Path('skills/ask/scripts') / name for name in RULES}
    if (root / 'skills/setup/scripts').is_dir():
        paths.update((name, Path(name)) for name in RUNTIME)
        paths['prepare.py'] = Path('skills/setup/scripts/prepare.py')
        paths['shown.py'] = Path('skills/build/scripts/shown.py')
        paths['drawn.py'] = Path('skills/build/scripts/drawn.py')
    return paths


def source(root):
    local = root / 'engine/src' / BOOTSTRAP
    if local.is_dir():
        return local
    lock = (root / 'uv.lock').read_text(encoding='utf-8')
    for package in re.split(r'^\[\[package\]\]\s*$', lock, flags=re.M)[1:]:
        if re.search(rf'^name = "{ENGINE}"$', package, re.M):
            pin = re.search(r'^version = "([^"]+)"$', package, re.M)
            if pin:
                break
    else:
        raise ValueError(f'uv.lock does not pin {ENGINE}.')
    version = pin[1]
    engine = util.find_spec('metrics_agent')
    if engine and engine.origin:
        package = Path(engine.origin).resolve().parent
        project = package.parents[1] / 'pyproject.toml'
        if package.parent.name == 'src' and (package / 'bootstrap').is_dir() and project.is_file():
            section = re.search(r'(?ms)^\[project\][ \t]*\n(.*?)(?=^\[|\Z)', project.read_text(encoding='utf-8'))
            if section and re.search(rf"""^version\s*=\s*["']{re.escape(version)}["']\s*$""", section[1], re.M):
                return package / 'bootstrap'
    for dist in metadata.distributions(name=ENGINE):
        if dist.version == version:
            return Path(dist.locate_file(BOOTSTRAP))
    raise LookupError(f'{ENGINE} {version} is not installed.')


def compare(root, *, update=False, scripts=None):
    try:
        canonical = source(root)
        files = [(path, (canonical / name).read_bytes()) for name, path in copies(root, scripts).items()]
    except LookupError as error:
        return MISSING_ENGINE, [str(error)]
    except (OSError, ValueError) as error:
        return 1, [str(error)]

    problems = []
    for path, expected in files:
        target = root / path
        newer = NEWER.get(hashlib.sha256(expected).hexdigest())
        try:
            if target.is_symlink() or not target.resolve().is_relative_to(root):
                problems.append(f'{path.as_posix()}: expected a file inside the plugin')
            elif newer:
                if not target.is_file() or hashlib.sha256(target.read_bytes()).hexdigest() != newer:
                    problems.append(f'{path.as_posix()}: newer in the plugins than in the engine. Copy it from Analytics Agent or BI Migration.')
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
    cli.add_argument('--scripts', type=Path, help='copy all bootstrap files into this folder under skills')
    args = cli.parse_args()
    status, problems = compare(ROOT, update=args.action == 'update', scripts=args.scripts)
    print('\n'.join(problems) or 'ok')
    if not (ROOT / 'engine/src' / BOOTSTRAP).is_dir():
        with suppress(LookupError, OSError, ValueError):
            print(f'Compared with {source(ROOT).resolve()}.', file=sys.stderr)
    return status


if __name__ == '__main__':
    raise SystemExit(main())
