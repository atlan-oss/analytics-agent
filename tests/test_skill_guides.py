import re
import unittest
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ROOT / 'skills'


class SkillGuides(unittest.TestCase):
    def test_only_four_skills_are_user_invocable(self):
        visible = set()
        for path in SKILLS.glob('*/SKILL.md'):
            _, frontmatter, _ = path.read_text(encoding='utf-8').split('---', 2)
            fields = dict(line.split(': ', 1) for line in frontmatter.strip().splitlines())
            self.assertEqual(path.parent.name, fields['name'])
            if fields.get('user-invocable') != 'false':
                visible.add(fields['name'])
            else:
                self.assertNotEqual('true', fields.get('disable-model-invocation'))
        self.assertEqual({'ask', 'build', 'demo', 'check'}, visible)

    # A test of a text at the root belongs here: a change to one of them doesn't run the tests in tests/build (tools/ci.py).
    def test_the_readme_says_how_setup_begins_and_what_starts_helpers(self):
        readme = (ROOT / 'README.md').read_text(encoding='utf-8')
        self.assertIn('Say "set up Analytics Agent"', readme)
        self.assertNotIn('`core`', readme)
        self.assertIn('PyPI', readme)
        self.assertNotRegex(readme, r'/analytics-agent:setup\b')
        text = ' '.join(readme.split())
        self.assertIn('A build or a check can use helper agents in your chat: to read sources and write metrics', text)
        self.assertIn('It says so before the first one starts.', text)
        self.assertIn('After an update of the plugin, it can fetch the new versions of what you agreed to', text)

    def test_privacy_describes_what_sharing_a_scored_check_sends(self):
        guided = (ROOT / 'PRIVACY.md').read_text(encoding='utf-8').split('## Guided builds', 1)[1].split('## Usage events', 1)[0]
        self.assertIn('scored check', guided)
        for field in ('recorded answers', 'SQL', 'scores', 'context', 'workspace', 'access'):
            self.assertIn(field, guided)

    def test_links_and_script_paths_exist(self):
        guides = [ROOT / 'README.md', ROOT / 'CONTRIBUTING.md']
        for skill in SKILLS.iterdir():
            guides.extend([skill / 'SKILL.md', *skill.glob('references/**/*.md')])
        problems = []
        folders = {'ask-dir': 'ask', 'this skill\'s folder': 'ask', 'build-dir': 'build',
                   'check-dir': 'check', 'evals-dir': 'eval-generation', 'metrics-dir': 'metrics-generation'}
        for guide in guides:
            text = guide.read_text(encoding='utf-8')
            skill = next((folder for folder in guide.parents if folder.parent == SKILLS), None)
            for link in re.findall(r'\]\(([^)\s]+)\)', text):
                url = urlsplit(link)
                if not (url.scheme or url.netloc) and url.path:
                    if not (guide.parent / unquote(url.path)).exists():
                        problems.append(f'{guide.relative_to(ROOT)}: {link}')
            for path in re.findall(r'(?<![\w/])(?:<[^<>\n]+>/scripts/|skills/|(?:\.\.?/)*scripts/)[\w/.-]+\.py\b', text):
                if path.startswith('<'):
                    alias, _, rest = path[1:].partition('>/')
                    base = skill if alias == 'skill-dir' else SKILLS / folders.get(alias, alias)
                    target = base / rest
                elif path.startswith(('./', '../')):
                    target = guide.parent / path
                elif path.startswith('skills/'):
                    target = ROOT / path
                else:
                    # Bare helper names are relative to the skill that ships the script.
                    targets = [folder / path for folder in SKILLS.iterdir()]
                    target = next((candidate for candidate in targets if candidate.is_file()), ROOT / path)
                if not target.is_file():
                    problems.append(f'{guide.relative_to(ROOT)}: {path}')
        self.assertEqual([], problems)

    def test_no_instruction_asks_the_agent_to_hide_something(self):
        # Codex refuses such a skill and tells the person. Say what they read, and that they get the rest when they ask.
        hides = re.compile(r"say nothing|without a word|(?:don't|do not) (?:mention|tell (?:them|the person))|"
                           r"never (?:tell|mention|admit)|(?:not|never) (?:name|link|quote)[^.]* skill|(?:tool )?search silently", re.I)
        found = [f'{path.relative_to(ROOT)}: {line.strip()[:120]}' for path in sorted(SKILLS.rglob('*'))
                 if path.suffix in ('.md', '.py', '.json') and path.is_file() and 'engine' not in path.parts
                 for line in path.read_text(encoding='utf-8').splitlines()
                 if hides.search(line) and not line.lstrip().startswith('#')]
        self.assertEqual([], found)

    def test_a_whole_dashboard_goes_to_bi_migration(self):
        built = (SKILLS / 'ask/references/built-definitions.md').read_text(encoding='utf-8')
        found = re.search(r'- \*\*Move a whole dashboard:\*\*.*?(?=\n- \*\*|\Z)', built, re.S)[0]
        for words in ('move', 'migrate', 'replace', 'retire', 'leave', 'rebuild this dashboard', 'stop using Power BI', 'all the numbers on it',
                      'bi-migration:migrate', 'https://github.com/atlan-oss/bi-migration', 'a page with its tiles and charts',
                      'not a copy of the old layout'):
            self.assertIn(words, found)
        self.assertNotIn('neither plugin', found, 'BI Migration makes a new page of the dashboard')
        build = (SKILLS / 'build/SKILL.md').read_text(encoding='utf-8')
        self.assertRegex(build, r'description: .*replace or leave a dashboard')
        self.assertIn('built-definitions.md#when-asked', build)
        self.assertLess(build.index('built-definitions.md#when-asked'), build.index('references/setup.md'), 'before the first step of a build')
        self.assertIn('atlan-oss/bi-migration', (ROOT / 'README.md').read_text(encoding='utf-8'))

    def test_a_sandbox_that_asks_is_announced_and_never_pushed_open(self):
        """In Codex a small build asks ten times, seven times for the same command. Nobody should give up at the fourth, or be talked into allowing it for good."""
        text = ' '.join((SKILLS / 'build/references/conventions.md').read_text(encoding='utf-8').split())
        found = re.search(r"When a helper says that the app's sandbox.*?The helpers run natively", text)[0]
        for words in ('Before the first question', 'metrics-engine.md', 'only when they ask', 'in every later chat too'):
            self.assertIn(words, found)
        for guide in ('metrics-generation/references/metrics-engine.md', 'demo/SKILL.md'):   # beside the first command: read earlier, it was forgotten
            beside = ' '.join((SKILLS / guide).read_text(encoding='utf-8').split())
            for words in ('right before this command', 'about ten times', 'the same command, which continues the build'):
                self.assertIn(words, beside, guide)
        for guide in (text, (SKILLS / 'setup/SKILL.md').read_text(encoding='utf-8')):
            self.assertNotRegex(guide, r'(?i)(?:suggest|recommend|offer|tell them to|ask them to)[^.]{0,60}(?:always allow|allow[^.]{0,30}for good|turn off the sandbox)')

    def test_a_page_of_files_never_starts_with_setup(self):
        """Some tools open the build skill for "build me a dashboard from these files", which needs no packages."""
        text = (ROOT / 'skills/build/SKILL.md').read_text(encoding='utf-8')
        there = text.find('../ask/references/dashboard-page.md')
        self.assertGreater(there, 0, 'the build skill names the way without a build')
        self.assertLess(there, text.index('references/setup.md'), 'before the first step of a build')
