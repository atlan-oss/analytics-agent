#!/usr/bin/env python3
"""Release the engine that Atlan's analytics plugins share. Standard library, git and the gh command line tool only.

    release_engine.py due                 the version on main, if it is not out yet
    release_engine.py check DIST          that the built files hold the committed source and nothing else
    release_engine.py publish DIST SHA    release them as engine-v<version>, on this repository's GitHub releases

The version is in engine/pyproject.toml. A pull request that changes the engine raises it, and merging that one releases
it once CI passes. Each plugin downloads one version, by its address and its hash, so what is out is never replaced.
"""
import hashlib
import json
import re
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path
from urllib.request import urlopen

FOLDER, TAG = 'engine/', 'engine-v'
PROJECT = FOLDER + 'pyproject.toml'
DOWNLOADS = 'https://github.com/atlan-oss/analytics-agent/releases/download'


class Refused(Exception):
    """A build or a release that can't go ahead, with what to do about it."""


def gh(*arguments):
    """One gh command. None when it asks for a release that isn't there."""
    ran = subprocess.run(['gh', *arguments], capture_output=True, encoding='utf-8')
    if ran.returncode and arguments[1] == 'view' and 'release not found' in ran.stderr:
        return None
    if ran.returncode:
        raise Refused(f'gh {" ".join(arguments[:3])}: {ran.stderr.strip()}')
    return json.loads(ran.stdout) if arguments[1] == 'view' else ran.stdout


def download(tag, name):
    with urlopen(f'{DOWNLOADS}/{tag}/{name}', timeout=60) as answer:
        return answer.read()


def version_in(project):
    return re.search(r'^version = "(\d+\.\d+\.\d+)"$', project, re.M)[1]


def version(root='.'):
    return version_in((Path(root) / PROJECT).read_text(encoding='utf-8'))


def released(tag, run):
    return run('release', 'view', tag, '--json', 'isDraft')


def due(root='.', run=gh):
    found = released(TAG + version(root), run)
    return version(root) if found is None or found['isDraft'] else ''


def built(dist, root):
    """The wheel and the source archive, by the only names they may have."""
    names = [f'atlan_analytics_engine-{version(root)}{ending}' for ending in ('-py3-none-any.whl', '.tar.gz')]
    if sorted(path.name for path in Path(dist).iterdir() if path.name != 'SHA256SUMS') != sorted(names):
        raise Refused(f'{dist} must hold {" and ".join(names)}, and nothing else.')
    return [Path(dist) / name for name in names]


def check(dist, root='.'):
    def committed(name):
        return subprocess.run(['git', 'show', f'HEAD:{name}'], cwd=root, check=True, capture_output=True).stdout

    listed = subprocess.run(['git', 'ls-tree', '-r', '--name-only', 'HEAD', FOLDER + 'src'], cwd=root, check=True, capture_output=True, encoding='utf-8')
    source = {name[len(FOLDER):]: name for name in listed.stdout.splitlines()}
    about = {name: FOLDER + name for name in ('LICENSE', 'README.md', 'pyproject.toml')}
    wheel, sdist = built(dist, root)
    info, top = wheel.name.split('-py3')[0] + '.dist-info/', sdist.name[:-len('.tar.gz')] + '/'
    with zipfile.ZipFile(wheel) as opened:
        in_wheel = {name: opened.read(name) for name in opened.namelist()}
    with tarfile.open(sdist) as opened:
        in_sdist = {member.name[len(top):]: opened.extractfile(member).read() for member in opened if member.isfile()}
    for path, found, expected, made in (
            (wheel, in_wheel, {**{name[len('src/'):]: place for name, place in source.items()}, info + 'licenses/LICENSE': about['LICENSE']},
             {info + name for name in ('METADATA', 'RECORD', 'WHEEL')}),
            (sdist, in_sdist, {**source, **about, '.gitignore': '.gitignore'}, {'PKG-INFO'})):
        wrong = set(found) ^ (set(expected) | made) or {name for name, place in expected.items() if found[name] != committed(place)}
        if wrong:
            raise Refused(f'{path.name} differs from the source: {", ".join(sorted(wrong)[:10])}')
    return f'{wheel.name} and {sdist.name} match the source: {len(source)} files.'


def publish(dist, sha, root='.', run=gh, fetch=download):
    number = version(root)
    tag, files = TAG + number, built(dist, root)
    found = released(tag, run)
    if found and not found['isDraft']:
        raise Refused(f'{tag} is already out, and what is out is never replaced.')
    if found:   # an earlier run stopped before anyone could see it
        run('release', 'delete', tag, '--yes')
    sums = Path(dist) / 'SHA256SUMS'
    digests = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in files}
    sums.write_bytes(''.join(f'{digest}  {name}\n' for name, digest in digests.items()).encode())
    run('release', 'create', tag, *map(str, [*files, sums]), '--draft', '--latest=false', '--target', sha, '--title', f'Analytics engine {number}',
        '--notes', "The code that Atlan's analytics plugins share. They download it themselves, so there is nothing to install here.")
    run('release', 'edit', tag, '--draft=false', '--latest=false')
    for path in (*files, sums):
        if fetch(tag, path.name) != path.read_bytes():
            raise Refused(f'What {tag} gives for {path.name} differs from the build.')
    return f'Released {tag}. Plugins use:\n\n{DOWNLOADS}/{tag}/{files[0].name}\nsha256 {digests[files[0].name]}'


def main(arguments):
    try:
        if arguments == ['due']:
            print(due())
        elif arguments[:1] == ['check'] and len(arguments) == 2:
            print(check(arguments[1]))
        elif arguments[:1] == ['publish'] and len(arguments) == 3:
            print(publish(*arguments[1:]))
        else:
            print(__doc__)
            return 2
    except Refused as problem:
        print(problem, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
