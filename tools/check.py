#!/usr/bin/env python3
"""What Claude's directory blocks or holds and `claude plugin validate` does not report. Standard library only."""
import json
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / 'plugins/analytics-agent'
IMAGES = {'.png', '.jpg', '.jpeg', '.gif', '.webp', '.svg', '.woff', '.woff2', '.ttf', '.otf'}
MUST = ('README.md', 'LICENSE', 'NOTICE', 'PRIVACY.md', '.claude-plugin/plugin.json')
# A package file needs its own review first: see the checklist's "Pin the packages a plugin installs".
PACKAGES = {'requirements.txt', 'setup.py', 'Dockerfile', '.python-version', '.npmrc', 'uv.toml', 'package.json'}
DOWNLOADS = re.compile(r'\b(?:curl|wget)\b[^\n|]*\|\s*(?:ba|z)?sh\b|\b(?:uvx|pipx run|npx|bunx)\b|\bpip3? install\b'
                       r'|\buv (?:pip|tool|python) install\b|\bclaude mcp add\b|\bgit clone\b|\bbrew install\b')
SECRETS = re.compile(r'\bgh[pousr]_\w{36}|\bgithub_pat_\w{40}|\b(?:AKIA|ASIA)[0-9A-Z]{16}\b|-----BEGIN [A-Z ]*PRIVATE KEY'
                     r'|\bsk-[\w-]{32}|\bxox[abprs]-[\w-]{10}|\beyJ[\w-]{10,}\.eyJ')


# The same plugin for Codex, Cursor, Snowflake Cortex Code, and Copilot and others that read Agent Plugins.
OTHERS = ('plugin.json', '.codex-plugin/plugin.json', '.cursor-plugin/plugin.json', '.cortex-plugin/plugin.json')
SHARED = ('name', 'version', 'description', 'author', 'homepage', 'repository', 'license', 'keywords')
CATALOGUES = ('.claude-plugin/marketplace.json', '.agents/plugins/marketplace.json', '.github/plugin/marketplace.json',
              '.cursor-plugin/marketplace.json')


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def git(*args):
    return subprocess.run(['git', *args], cwd=ROOT, capture_output=True, text=True)


def files():
    listed = git('ls-files', '-z', '--cached', '--others', '--exclude-standard').stdout
    return [ROOT / name for name in listed.split('\0') if name and (ROOT / name).exists()]


def errors():
    tracked = files()
    inside = [path for path in tracked if path.is_relative_to(PLUGIN)]
    folders = {parent for path in inside for parent in path.relative_to(PLUGIN).parents}
    if len(inside) + len(folders) > 512:   # the portal has counted folders as files before
        yield f'plugin: {len(inside)} files and {len(folders)} folders, over 512 together'
    yield from (f'plugin: {name} is missing' for name in MUST if not (PLUGIN / name).is_file())
    for path in tracked:
        name = path.relative_to(ROOT)
        if path.is_symlink():
            yield f'{name}: no links'
            continue
        if path.name == '.gitattributes':
            yield f'{name}: the directory may refuse a repository whose file contents git rewrites'
        data = path.read_bytes()
        text = data.decode('utf-8', 'ignore')
        if path.suffix not in IMAGES and SECRETS.search(text):
            yield f'{name}: looks like it holds a credential'
        if path in inside and path.suffix not in IMAGES:
            if len(data) >= 256 * 1024 or b'\0' in data:
                yield f'{name}: over 256 KB or not text'
            if path.name in PACKAGES or 'bin' in path.relative_to(PLUGIN).parts[:1]:
                yield f'{name}: the directory refuses or holds this file'
            if found := DOWNLOADS.search(text):
                yield f'{name}: {found[0]!r} reads as a download or an undeclared server'
        if path.suffix == '.md':
            prose = re.sub(r'```.*?```|`[^`\n]*`', '', text, flags=re.S)
            for link in re.findall(r'\]\(([^)\s]+)\)', prose):
                target = (path.parent / unquote(link.split('#')[0])).resolve()
                if not re.match(r'https?:|mailto:|#', link) and (
                        not target.exists() or path in inside and not target.is_relative_to(PLUGIN)):
                    yield f'{name}: dead link, or one that leaves the plugin: {link}'
    manifest = read(PLUGIN / '.claude-plugin/plugin.json')
    for name in CATALOGUES:
        entry, = read(ROOT / name)['plugins']
        yield from (f'{name}: {key} differs from .claude-plugin/plugin.json' for key in ('name', 'displayName', 'description')
                    if entry.get(key, manifest[key]) != manifest[key])
        # Cursor can only name a folder. Every other catalogue sends people to what was released.
        if 'cursor' not in name and entry['source'].get('ref') != 'stable':
            yield f'{name}: point the plugin at the stable branch'
    for name in OTHERS:
        other = read(PLUGIN / name)
        yield from (f'{name}: {key} differs from .claude-plugin/plugin.json' for key in SHARED if other.get(key) != manifest[key])
    if read(PLUGIN / 'plugin.json')['extensions']['com.openai']['interface'] != read(PLUGIN / OTHERS[1])['interface']:
        yield f'{OTHERS[1]}: interface differs from plugin.json'
    for skill in (PLUGIN / 'skills').iterdir():
        found = re.search(r'^description: "?(.+?)"?$', (skill / 'SKILL.md').read_text(encoding='utf-8'), re.M)
        if not found or len(found[1]) > 250 or not re.search(r'\bUse (?:when|for)\b', found[1]):
            yield f'{skill.name}: describe it in at most 250 characters, with "Use when"'


if __name__ == '__main__':
    problems = list(errors())
    print('\n'.join(problems) or 'ok')
    sys.exit(bool(problems))
