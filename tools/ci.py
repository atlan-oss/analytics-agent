#!/usr/bin/env python3
"""What a change has to be tested with on GitHub, and the tests in parts side by side. Standard library, git and the gh command line tool only.

    ci.py scope               which of the slow jobs a change needs, for .github/workflows/ci.yml
    ci.py verdict             whether every job passed, or was said not to be needed
    ci.py run FOLDER PARTS    the tests in a folder, in so many parts at the same time

A file that nobody thought of needs the build's tests, so a mistake here costs minutes and hides nothing.
"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

import release

# What the engine's own tests can depend on. Its files are in the plugin's tests too, so these need both.
ENGINE = ('engine/', 'tools/release_engine.py', 'tools/ci.py', '.github/workflows/ci.yml')
# What no build test reads. The job "tests" always runs, and checks what these say.
TEXTS = ('README.md', 'PRIVACY.md', 'CHANGELOG.md', 'CONTRIBUTING.md', 'AGENTS.md', 'SECURITY.md')
OTHERS = re.compile(r'changelog\.d/[^/]+\.md|assets/[^/]+\.(?:svg|png|jpg|webp)|\.github/(?:ISSUE_TEMPLATE/[^/]+\.yml|CODEOWNERS|pull_request_template\.md)')
# Each job of ci.yml that "test" waits for, and what it is there for. None: always.
JOBS = {'tests': None, 'without-packages': 'build', 'build': 'build', 'engine': 'engine'}
# The files whose tests take much longer than their size says, in seconds on a Mac. Only the balance between the parts depends on it.
SLOW = {'build.test_guided_ask': 70, 'test_usage': 47, 'build.test_analytics_visuals': 30, 'test_release': 30, 'test_ask': 29, 'build.test_eval_scope': 27,
        'test_random_formulas': 57, 'test_flat_table_formulas': 45, 'test_dax_by_its_rules': 42, 'test_formulas_over_queries': 28,
        'test_one_measure_asked_in_several_ways': 28, 'test_databricks_module': 18, 'test_joined_queries': 14}
LOOK_BACK = 20   # commits of main, for one that passed


def changed(root, base):
    """The paths that differ. A moved file is there twice: where it was, and where it is."""
    said = subprocess.run(['git', 'diff', '--name-only', '--no-renames', '-z', '--end-of-options', base, 'HEAD', '--'],
                          cwd=root, check=True, capture_output=True, encoding='utf-8').stdout
    return [path for path in said.split('\0') if path]


def only_the_version(root, base, path):
    try:
        before, after = (json.loads(release.git(root, 'show', f'{commit}:{path}')) for commit in (base, 'HEAD'))
        return {**before, 'version': ''} == {**after, 'version': ''}
    except (subprocess.CalledProcessError, ValueError, TypeError):
        return False


def slow_jobs(paths, harmless=lambda path: False):
    """Which of the slow jobs a change to these files needs. `harmless` looks into the ones whose name doesn't say it."""
    engine = any(path.startswith(ENGINE) for path in paths)
    return {'engine': engine, 'build': engine or any(not (path in TEXTS or OTHERS.fullmatch(path) or harmless(path)) for path in paths)}


def needed(root, base):
    """The same for the change since this commit. Without a commit to compare with, all of them."""
    try:
        paths = changed(root, base) if base else ['nothing to compare with', *ENGINE]
    except subprocess.CalledProcessError:
        paths = ENGINE
    return slow_jobs(paths, lambda path: path in release.MANIFESTS and only_the_version(root, base, path))


def base(root, event, given='', api=release.github):
    """The commit to compare with. On main it is the last one whose tests passed, not the one before: otherwise a release, which
    only sets a version, could go out because its own short round passed on top of one that failed."""
    if event == 'pull_request':
        return given
    if event != 'push':
        return None
    try:
        for commit in release.git(root, 'rev-list', '--first-parent', f'--max-count={LOOK_BACK}', '--skip=1', 'HEAD').splitlines():
            runs = api(f'actions/workflows/ci.yml/runs?branch=main&event=push&head_sha={commit}')['workflow_runs']
            if any(run['conclusion'] == 'success' for run in runs):
                return commit
    except (release.Refused, subprocess.CalledProcessError, KeyError, TypeError):
        pass
    return None


def missing(needs):
    """What keeps "test" from passing, from GitHub's `needs`. A skipped job counts only when the first job said that it isn't needed."""
    first = needs.get('scope') or {}
    said = first.get('outputs') or {}
    if first.get('result') != 'success' or any(said.get(name) not in ('yes', 'no') for name in ('engine', 'build')):
        return ['The job "scope" did not say what is needed.']
    if set(needs) != {'scope', *JOBS}:
        return [f'The jobs are not the ones that tools/ci.py knows: {", ".join(sorted(set(needs) ^ {"scope", *JOBS}))}.']
    return [f'{name}: {needs[name].get("result") or "no result"}' for name, why in JOBS.items()
            if needs[name].get('result') != 'success' and not (needs[name].get('result') == 'skipped' and why and said[why] == 'no')]


def parts(folder, number):
    """The names of the test files that unittest finds in a folder, each in one of so many parts that take about the same time."""
    folder, found = Path(folder), []
    for path in folder.rglob('test_*.py'):
        inside = path.relative_to(folder)
        if all((folder / parent / '__init__.py').is_file() for parent in inside.parents if parent != Path('.')):
            name = '.'.join(inside.with_suffix('').parts)
            found.append((SLOW.get(name, path.stat().st_size / 10_000), name))
    split = [[0, []] for _ in range(number)]
    for seconds, name in sorted(found, reverse=True):
        lightest = min(split, key=lambda part: part[0])
        lightest[0] += seconds
        lightest[1].append(name)
    return [names for _, names in split]


# As `python -m unittest discover -s FOLDER` runs them, but only the files of one part.
PART = ('import runpy, sys; sys.path.insert(0, sys.argv[1]); sys.argv = ["unittest", *sys.argv[2:]]; '
        'runpy.run_module("unittest", run_name="__main__", alter_sys=True)')


def run(folder, number):
    started = []
    for names in parts(folder, number):
        said = tempfile.TemporaryFile()
        started.append((said, names, subprocess.Popen([sys.executable, '-c', PART, str(Path(folder).resolve()), *names], stdout=said, stderr=said)))
    failed = False
    for place, (said, names, process) in enumerate(started, 1):
        failed |= process.wait() != 0
        said.seek(0)
        print(f'\n===== part {place} of {number}, {len(names)} files, exit code {process.returncode} =====', flush=True)
        sys.stdout.buffer.write(said.read())
        sys.stdout.flush()
        said.close()
    return int(failed)


def main(arguments):
    if arguments == ['scope']:
        against = base('.', os.environ.get('EVENT', ''), os.environ.get('BASE_SHA', ''))
        said = needed('.', against)
        print(f'Compared with {against or "nothing, so everything runs"}.')
        lines = [f'{name}={"yes" if need else "no"}' for name, need in said.items()]
        print('\n'.join(lines))
        if os.environ.get('GITHUB_OUTPUT'):
            with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as outputs:
                outputs.writelines(line + '\n' for line in lines)
        return 0
    if arguments == ['verdict']:
        try:
            needs = json.loads(os.environ.get('NEEDS', ''))
        except ValueError:
            needs = None
        problems = missing(needs) if isinstance(needs, dict) else ['GitHub gave no results.']
        print('\n'.join(problems) or 'Every job that this change needs has passed.')
        return int(bool(problems))
    if arguments[:1] == ['run'] and len(arguments) == 3 and arguments[2].isdigit() and int(arguments[2]):
        return run(arguments[1], int(arguments[2]))
    print(__doc__)
    return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
