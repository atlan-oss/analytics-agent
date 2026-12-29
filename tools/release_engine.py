#!/usr/bin/env python3
"""Release the engine that Atlan's analytics plugins share. Standard library, git and the gh command line tool only.

    release_engine.py check DIST          that the built files hold the committed source and nothing else
    release_engine.py publish DIST SHA    release them as engine-v<version>, on this repository's GitHub releases

The version is in engine/pyproject.toml. A pull request that changes the engine raises it, and merging that one releases
it once CI passes: release.py due says when. Each plugin downloads one version, by its address and its hash, so what is out is never replaced.
"""
import hashlib
import json
import re
import stat
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from ast import literal_eval
from email.parser import BytesParser
from pathlib import Path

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


def version_in(project):
    return re.search(r'^version = "(\d+\.\d+\.\d+)"$', project, re.M)[1]


def version(root='.'):
    return version_in((Path(root) / PROJECT).read_text(encoding='utf-8'))


def released(tag, run):
    return run('release', 'view', tag, '--json', 'isDraft')


def built(dist, root):
    """The wheel and the source archive, by the only names they may have."""
    names = [f'atlan_analytics_engine-{version(root)}{ending}' for ending in ('-py3-none-any.whl', '.tar.gz')]
    if sorted(path.name for path in Path(dist).iterdir() if path.name != 'SHA256SUMS') != sorted(names):
        raise Refused(f'{dist} must hold {" and ".join(names)}, and nothing else.')
    return [Path(dist) / name for name in names]


def project_metadata(project):
    """Read the quoted strings and string arrays used for package metadata in pyproject.toml."""
    def fields(section):
        found = re.search(rf'^\[{re.escape(section)}\]\n(.*?)(?=^\[|\Z)', project, re.M | re.S)
        if not found:
            return {}
        fields = re.findall(r'^([\w-]+)\s*=\s*(.*?)(?=^[ \t]*[\w-]+\s*=|\Z)', found[1], re.M | re.S)
        return dict(fields)

    main, extras = fields('project'), fields('project.optional-dependencies')
    required = literal_eval(main['dependencies'].strip())
    return {
        'Name': [literal_eval(main['name'].strip())],
        'Version': [literal_eval(main['version'].strip())],
        'Requires-Python': [literal_eval(main['requires-python'].strip())],
        'Provides-Extra': list(extras),
        'Requires-Dist': required + [f"{item}; extra == '{extra}'" for extra, items in extras.items() for item in literal_eval(items.strip())],
    }


def package_name(name):
    return re.sub(r'[-_.]+', '-', name).lower()


def specifiers(value):
    return sorted(part.strip() for part in value.split(','))


def requirement(value):
    name = re.fullmatch(r'''([\w.-]+)(?:\[([\w., -]+)\])?\s*([^;]*?)(?:;\s*extra\s*==\s*(['"])([\w.-]+)\4)?''', value)
    if not name:
        raise Refused('Cannot read Requires-Dist in the wheel METADATA.')
    package, extras, pins, _, marker = name.groups()
    return package_name(package), sorted(package_name(extra.strip()) for extra in extras.split(',')) if extras else [], specifiers(pins), marker or ''


def check(dist, root='.'):
    def committed(name):
        return subprocess.run(['git', 'show', f'HEAD:{name}'], cwd=root, check=True, capture_output=True).stdout

    listed = subprocess.run(['git', 'ls-tree', '-r', '--name-only', 'HEAD', FOLDER + 'src'], cwd=root, check=True, capture_output=True, encoding='utf-8')
    source = {name[len(FOLDER):]: name for name in listed.stdout.splitlines()}
    about = {name: FOLDER + name for name in ('LICENSE', 'README.md', 'pyproject.toml')}
    wheel, sdist = built(dist, root)
    info, top = wheel.name.split('-py3')[0] + '.dist-info/', sdist.name[:-len('.tar.gz')] + '/'
    in_wheel, in_sdist = {}, {}
    with zipfile.ZipFile(wheel) as opened:
        for member in opened.infolist():
            kind = stat.S_IFMT(member.external_attr >> 16)
            if kind not in (0, stat.S_IFDIR if member.is_dir() else stat.S_IFREG):
                raise Refused(f'{member.filename} in {wheel.name} is not a file or folder.')
            if not member.is_dir():
                if member.filename in in_wheel:
                    raise Refused(f'{member.filename} occurs twice in {wheel.name}.')
                in_wheel[member.filename] = opened.read(member)
    with tarfile.open(sdist) as opened:
        for member in opened:
            if member.isdir():
                continue
            if not member.isfile():
                raise Refused(f'{member.name} in {sdist.name} is not a file or folder.')
            name = member.name[len(top):]
            if not member.name.startswith(top) or name in in_sdist:
                raise Refused(f'Unexpected archive path {member.name} in {sdist.name}.')
            in_sdist[name] = opened.extractfile(member).read()
    for path, found, expected, made in (
            (wheel, in_wheel, {**{name[len('src/'):]: place for name, place in source.items()}, info + 'licenses/LICENSE': about['LICENSE']},
             {info + name for name in ('METADATA', 'RECORD', 'WHEEL')}),
            (sdist, in_sdist, {**source, **about, '.gitignore': '.gitignore'}, {'PKG-INFO'})):
        wrong = set(found) ^ (set(expected) | made) or {name for name, place in expected.items() if found[name] != committed(place)}
        if wrong:
            raise Refused(f'{path.name} differs from the source: {", ".join(sorted(wrong)[:10])}')
    metadata = BytesParser().parsebytes(in_wheel[info + 'METADATA'], headersonly=True)
    normalize = {'Name': package_name, 'Requires-Python': specifiers, 'Provides-Extra': package_name, 'Requires-Dist': requirement}
    for header, expected in project_metadata(committed(PROJECT).decode()).items():
        value = normalize.get(header, str)
        if sorted(map(value, metadata.get_all(header, []))) != sorted(map(value, expected)):
            raise Refused(f'{wheel.name} METADATA {header} differs from {PROJECT}.')
    return f'{wheel.name} and {sdist.name} match the source: {len(source)} files.'


def publish(dist, sha, root='.', run=gh):
    number = version(root)
    tag, files = TAG + number, built(dist, root)
    found = released(tag, run)
    public = found and not found['isDraft']
    sums = Path(dist) / 'SHA256SUMS'
    digests = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in files}
    receipt = ''.join(f'{digest}  {name}\n' for name, digest in digests.items()).encode()
    if not public:
        if found:   # an earlier run stopped before anyone could see it
            run('release', 'delete', tag, '--yes')
        sums.write_bytes(receipt)
        run('release', 'create', tag, *map(str, [*files, sums]), '--draft', '--latest=false', '--target', sha, '--title', f'Analytics engine {number}',
            '--notes', "The code that Atlan's analytics plugins share. They download it themselves, so there is nothing to install here.")
    with tempfile.TemporaryDirectory() as folder:
        run('release', 'download', tag, '--dir', folder, *(word for path in (*files, sums) for word in ('--pattern', path.name)))
        for path in (*files, sums):
            downloaded = Path(folder) / path.name
            if not downloaded.is_file() or downloaded.read_bytes() != (receipt if path == sums else path.read_bytes()):
                if public:
                    raise Refused(f'{tag} is already out. Its {path.name} differs from the build, and what is out is never replaced.')
                raise Refused(f'What {tag} gives for {path.name} differs from the build.')
    if not public:
        run('release', 'edit', tag, '--draft=false', '--latest=false')
    said = f'Checked {tag} against the build.' if public else f'Released {tag}.'
    return f'{said} Plugins use:\n\n{DOWNLOADS}/{tag}/{files[0].name}\nsha256 {digests[files[0].name]}'


def main(arguments):
    try:
        if arguments[:1] == ['check'] and len(arguments) == 2:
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
