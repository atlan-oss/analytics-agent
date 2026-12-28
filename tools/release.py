#!/usr/bin/env python3
"""Release the plugin. Standard library, git and the gh command line tool only.

    release.py check-pr BASE    what merging a pull request leads to, or why it can't merge
    release.py preview          what the button would prepare now
    release.py prepare          the button: make the pull request that sets the next version on main
    release.py due              which versions on main are not out yet, once their tests on main have passed
    release.py publish COMMIT   release the plugin version from the commit found by due

Each change to the plugin brings a note in changelog.d/. The button, "Prepare a release" on GitHub, turns the waiting notes into one
pull request that sets the version and the changelog. Merging it puts that commit on the stable branch, without what
is only for working on it, tags it and publishes the notes. People and Claude's directory follow stable, so main and stable never name a
version differently. Notes only lead to patch and minor versions: a major one is a release owner's decision.
"""
import json
import os
import re
import subprocess
import sys
import time
from urllib.parse import quote

import release_engine as engine

NAME = 'analytics-agent'
MANIFEST = '.claude-plugin/plugin.json'
MANIFESTS = (MANIFEST, *(f'{folder}plugin.json' for folder in ('', '.codex-plugin/', '.cursor-plugin/', '.cortex-plugin/')))
# What changes something for the person who uses the plugin. The rest of the repository needs no release.
PLUGIN = ('skills', 'hooks', 'assets', 'PRIVACY.md', '.mcp.json', *MANIFESTS)
CHANGELOG, NOTES = 'CHANGELOG.md', 'changelog.d/'
STABLE, BRANCH = 'stable', 'release/next'
# What the engine's own releases hold (tools/release_engine.py). Its tests and its notes for contributors are not in them.
ENGINE = (engine.FOLDER + 'src', engine.PROJECT)
# What stays on main. An install and a directory's scan get the rest.
NOT_FOR_PEOPLE = {'engine', 'tests', 'tools', 'changelog.d', 'Makefile', '.github/workflows'}
LEVELS = ('patch', 'minor')
LOOKS, PAUSE = 50, 30   # how often, and how many seconds apart, it looks whether the tests on main have finished
HOW = ('Add a note in changelog.d/ that says what changes for the people who use the plugin. '
       'changelog.d/README.md shows how.')


class Refused(Exception):
    """A pull request or a release that can't go ahead, with what to do about it."""


def git(root, *args):
    return subprocess.run(['git', *args], cwd=root, check=True, capture_output=True, encoding='utf-8').stdout.strip()


def github(path, method='GET', body=None):
    """One GitHub API call, as the workflow's own token. None when there is nothing at that address."""
    ran = subprocess.run(['gh', 'api', f'repos/{os.environ["GITHUB_REPOSITORY"]}/{path}', '--method', method,
                          *(['--input', '-'] if body else [])],
                         input=json.dumps(body) if body else None, capture_output=True, encoding='utf-8')
    if ran.returncode and method == 'GET' and 'HTTP 404' in ran.stderr:
        return None
    if ran.returncode:
        raise Refused(f'{method} {path}: {ran.stderr.strip()}')
    return json.loads(ran.stdout) if ran.stdout.strip() else {}


def version_at(root, ref):
    try:
        return json.loads(git(root, 'show', f'{ref}:{MANIFEST}'))['version']
    except subprocess.CalledProcessError:
        return None


def notes(root, ref):
    """(path, level, text) of each waiting note, the larger changes first."""
    found = []
    for path in git(root, 'ls-tree', '--name-only', ref, NOTES).splitlines():
        if path == NOTES + 'README.md':
            continue
        if not re.fullmatch(NOTES + r'[A-Za-z0-9._-]+\.md', path):
            raise Refused(f'{path}: name a note with letters, digits and dashes, ending in .md.')
        first, _, text = git(root, 'show', f'{ref}:{path}').partition('\n')
        level = first[len('release:'):].strip() if first.startswith('release:') else ''
        if level == 'major':
            raise Refused(f'{path}: a note can only lead to a patch or minor version. Ask a release owner whether this is a '
                          'major one. AGENTS.md says how that goes.')
        if level not in LEVELS or not text.strip():
            raise Refused(f'{path}: start with "release: patch" or "release: minor", then a blank line, then the note.')
        found.append((path, level, text.strip()))
    return sorted(found, key=lambda note: -LEVELS.index(note[1]))


def next_version(version, found):
    major, minor, patch = map(int, version.split('.'))
    return f'{major}.{minor + 1}.0' if any(level == 'minor' for _, level, _ in found) else f'{major}.{minor}.{patch + 1}'


def next_major(version):
    return f'{int(version.split(".")[0]) + 1}.0.0'


def with_version(manifest, version):
    return re.sub(r'("version": ")[^"]+', rf'\g<1>{version}', manifest, count=1)


def section(changelog, version):
    """What the changelog says about a version."""
    found = re.search(rf'^## {re.escape(version)}\n(.*?)(?=^## |\Z)', changelog, re.M | re.S)
    return found[1].strip() if found else ''


def owners(root, ref):
    """Who can decide a major version: the owners of the file that holds the version."""
    for line in git(root, 'show', f'{ref}:.github/CODEOWNERS').splitlines():
        if line.startswith('/' + MANIFEST):
            return [name.lstrip('@').casefold() for name in line.split()[1:]]
    raise Refused(f'.github/CODEOWNERS names nobody for /{MANIFEST}.')


def owner_only(root, ref, who):
    allowed = owners(root, ref)
    if who.casefold() not in allowed:
        raise Refused(f'Only {" or ".join("@" + name for name in allowed)} can decide on a major version.')


def check_release(root, base, before, after, author):
    """A pull request that changes the version is the one the button made, and holds nothing else."""
    major = after == next_major(before)
    if notes(root, 'HEAD') or not major and after != next_version(before, notes(root, base)):
        raise Refused('Only the "Prepare a release" button sets the version. If it made this pull request, something was merged since: '
                      'press it again to include that.')
    if major and author != 'github-actions[bot]':   # the button asked already
        owner_only(root, base, author)
    others = [name for name in git(root, 'diff', '--name-only', base, 'HEAD').splitlines()
              if name not in (*MANIFESTS, CHANGELOG) and not name.startswith(NOTES)]
    others += [path for path in MANIFESTS
               if with_version(git(root, 'show', f'{base}:{path}'), after) != git(root, 'show', f'HEAD:{path}')]
    if others:
        raise Refused(f'A release sets the version in every manifest and the changelog, and nothing else. See {", ".join(others)}')
    if not section(git(root, 'show', f'HEAD:{CHANGELOG}'), after):
        raise Refused(f'{CHANGELOG} says nothing about {after}.')
    return f'Merging this releases {after}{", a MAJOR version" if major else ""}.'


def check_engine(root, base):
    """Which engine merging this publishes, if it changes one."""
    if not git(root, 'diff', '--name-only', base, 'HEAD', '--', *ENGINE):
        return ''
    before, number = engine_at(root, base), engine_at(root, 'HEAD')
    if number is None or (before and tuple(map(int, number.split('.'))) <= tuple(map(int, before.split('.')))) or \
            git(root, 'tag', '--list', engine.TAG + number):
        raise Refused(f'This changes the engine. Raise the version in {engine.PROJECT}, then run '
                      '"uv lock --no-config" in engine/.')
    return f' It also publishes engine {number}, which reaches people when a plugin moves to it.'


def check_pr(base, root='.', author=''):
    base = git(root, 'merge-base', base, 'HEAD')
    return check_plugin(base, root, author) + check_engine(root, base)


def check_plugin(base, root, author):
    before, after = version_at(root, base), version_at(root, 'HEAD')
    if before is None:
        return f'Merging this releases {after}, the first version.'
    if before != after:
        return check_release(root, base, before, after, author)
    found = notes(root, 'HEAD')
    changed = git(root, 'diff', '--name-only', base, 'HEAD', '--', *PLUGIN)
    added = git(root, 'diff', '--name-only', '--diff-filter=A', base, 'HEAD', '--', NOTES)
    if changed and not [name for name in added.splitlines() if not name.endswith('README.md')]:
        if not git(root, 'tag', '--list', f'{NAME}--v{after}'):   # a fix that a release waits for
            return f'{after} is not out yet, so this becomes part of {after}.'
        raise Refused(f'This changes the plugin but has no note. {HOW}')
    return f'This goes out with the next release, {next_version(after, found)}.' if found else 'This adds nothing to release.'


def joined(found):
    return '\n'.join(text for _, _, text in found)


def preview(root='.'):
    version, found = version_at(root, 'HEAD'), notes(root, 'HEAD')
    if not found:
        return f'Nothing to release since {version}.'
    return f'The next release is {next_version(version, found)}:\n\n{joined(found)}'


def is_out(version, api):
    return bool(api(f'releases/tags/{NAME}--v{version}'))


def point(branch, commit, api, force=False):
    if api(f'git/ref/heads/{branch}'):
        api(f'git/refs/heads/{branch}', 'PATCH', {'sha': commit, 'force': force})
    else:
        api('git/refs', 'POST', {'ref': f'refs/heads/{branch}', 'sha': commit})


def prepare(root='.', api=github, breaks='', who=''):
    head, before, found = git(root, 'rev-parse', 'HEAD'), version_at(root, 'HEAD'), notes(root, 'HEAD')
    if not is_out(before, api):
        raise Refused(f'{before} is not out yet. Wait until its release has finished.')
    breaks = ' '.join(breaks.split())
    if breaks:
        owner_only(root, 'HEAD', who)
    elif not found:
        raise Refused(preview(root))
    after = next_major(before) if breaks else next_version(before, found)
    said = '\n\n'.join(filter(None, [breaks and f'**Major: {breaks}**', joined(found)]))
    title, _, older = git(root, 'show', f'HEAD:{CHANGELOG}').partition('\n\n')
    files = {**{path: with_version(git(root, 'show', f'HEAD:{path}'), after) + '\n' for path in MANIFESTS},
             CHANGELOG: f'{title}\n\n## {after}\n\n{said}\n\n{older}\n'}
    tree = api('git/trees', 'POST', {'base_tree': git(root, 'rev-parse', 'HEAD^{tree}'), 'tree': [
        *({'path': path, 'mode': '100644', 'type': 'blob', 'content': text} for path, text in files.items()),
        *({'path': path, 'mode': '100644', 'type': 'blob', 'sha': None} for path, _, _ in found)]})['sha']
    # GitHub signs a commit that a workflow's token makes without naming an author.
    commit = api('git/commits', 'POST', {'message': f'Release {after}', 'tree': tree, 'parents': [head]})['sha']
    point(BRANCH, commit, api, force=True)
    return ask_to_merge(f'Release {after}{" (major)" if breaks else ""}', after, said, api)


def ask_to_merge(title, version, said, api):
    """Open the release pull request, bring the open one up to date, or give a link that opens it."""
    repository = os.environ.get('GITHUB_REPOSITORY', '')
    about = {'title': title, 'body': f'Merging this releases Analytics Agent {version} to everyone who uses it.\n\n{said}'}
    pull = next(iter(api(f'pulls?state=open&base=main&head={repository.split("/")[0]}:{BRANCH}') or []), None)
    try:
        made = api(f'pulls/{pull["number"]}', 'PATCH', about) if pull else \
            api('pulls', 'POST', {**about, 'head': BRANCH, 'base': 'main'})
    except Refused:   # the organization may not let a workflow open one
        return (f'{title} is ready. Open this and click "Create pull request": https://github.com/{repository}/compare/'
                f'main...{BRANCH}?expand=1&title={quote(title)}&body={quote(about["body"][:3000])}')
    return f'{title} is ready to approve and merge: {made["html_url"]}'


def for_people(root, commit, version, api):
    """The commit that people get: the one on main without what is for working on the plugin, on top of what was released before."""
    def tree(folder, left_out):
        listed = [line.split('\t') for line in git(root, 'ls-tree', f'{commit}:{folder}').splitlines()]
        kept = [{'path': path, **dict(zip(('mode', 'type', 'sha'), about.split()))} for about, path in listed if path not in left_out]
        for item in kept:
            inside = {path[len(item['path']) + 1:] for path in left_out if path.startswith(item['path'] + '/')}
            if inside:
                item['sha'] = tree(folder + item['path'] + '/', inside)
        return api('git/trees', 'POST', {'tree': kept})['sha']

    tree = tree('', NOT_FOR_PEOPLE)
    before = git(root, 'for-each-ref', '--format=%(objectname) %(tree)', f'refs/remotes/origin/{STABLE}').split()
    if before[1:] == [tree]:   # an earlier run stopped after this step
        return before[0]
    return api('git/commits', 'POST', {'message': f'Analytics Agent {version}\n\nFrom {commit} on main.', 'tree': tree,
                                       'parents': before[:1]})['sha']


def engine_at(root, commit):
    project = git(root, 'ls-tree', commit, '--', engine.PROJECT) and git(root, 'show', f'{commit}:{engine.PROJECT}')
    return engine.version_in(project) if project else None


def since(root, named):
    """The commits of main that have the version it has now, newest first."""
    now, commits = named(root, 'HEAD'), []
    for commit in git(root, 'rev-list', '--first-parent', 'HEAD').splitlines():
        if named(root, commit) != now:
            break
        commits.append(commit)
    return commits


def for_the_plugin(root):
    """Those that belong to the version. Later changes to the plugin bring a new note, and wait for the next one."""
    commits = since(root, version_at)
    waiting = notes(root, commits[-1])
    return [commit for commit in commits if notes(root, commit) == waiting]


def tested(commits, api):
    """The first commit that passed CI on main, after any earlier runs finish."""
    for commit in reversed(commits):
        runs = api(f'actions/workflows/ci.yml/runs?branch=main&event=push&head_sha={commit}')['workflow_runs']
        if any(run['conclusion'] == 'success' for run in runs):
            return commit, False
        if not runs or any(run['status'] != 'completed' for run in runs):
            return None, True
    return None, False


def due(root='.', api=github, sleep=time.sleep):
    """The commit to release for each version that is not out yet, and a line for a person. Waits for tests that are still running."""
    version, number, found = version_at(root, 'HEAD'), engine_at(root, 'HEAD'), {}
    asked = {}
    if not is_out(version, api):
        asked['plugin'] = for_the_plugin(root)
    if number and not api(f'releases/tags/{engine.TAG}{number}'):
        asked['engine'] = since(root, engine_at)
    for _ in range(LOOKS):
        looked = {name: tested(commits, api) for name, commits in asked.items() if name not in found}
        found.update({name: commit for name, (commit, _) in looked.items() if commit})
        if set(found) == set(asked):
            break
        if not any(running for commit, running in looked.values() if not commit):
            raise Refused('The tests on main failed, so nothing is released. Re-run them. If the plugin is at fault, merge the fix '
                          'before anything else, without a note. Then re-run this job.')
        sleep(PAUSE)
    else:
        raise Refused('The tests on main are still running. Re-run this job when they have finished.')
    names = {'plugin': f'Analytics Agent {version}', 'engine': f'the engine {number}'}
    return found, f'To release now: {" and ".join(names[name] for name in found)}.' if found else 'No new version on main, so there is nothing to release.'


def publish(root='.', api=github, *, commit=None):
    version = version_at(root, commit or 'HEAD')
    if is_out(version, api):
        return f'{version} is already out.'
    if commit is None:
        commit, _ = tested(for_the_plugin(root), api)
    if not commit:
        raise Refused(f'CI has not passed on {version} yet.')
    said = section(git(root, 'show', f'{commit}:{CHANGELOG}'), version)
    given = for_people(root, commit, version, api)
    point(STABLE, given, api)
    made = api('releases', 'POST', {'tag_name': f'{NAME}--v{version}', 'target_commitish': given,
                                    'name': f'Analytics Agent {version}', 'body': said})
    return f'Released {version}: {made["html_url"]}'


def main(arguments):
    try:
        if arguments[:1] == ['check-pr'] and len(arguments) == 2:
            print(check_pr(arguments[1], author=os.environ.get('PR_AUTHOR', '')))
        elif arguments == ['preview']:
            print(preview())
        elif arguments == ['prepare']:
            print(prepare(breaks=os.environ.get('BREAKS', ''), who=os.environ.get('WHO', '')))
        elif arguments == ['due']:
            found, said = due()
            print(said)
            if os.environ.get('GITHUB_OUTPUT'):
                with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as outputs:
                    outputs.writelines(f'{name}={commit}\n' for name, commit in found.items())
        elif arguments[:1] == ['publish'] and len(arguments) == 2:
            print(publish(commit=arguments[1]))
        else:
            print(__doc__)
            return 2
    except Refused as problem:
        print(problem)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
