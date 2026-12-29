"""The engine runs natively on Windows, without WSL: what would break there is found in the source."""
import ast
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
SHIPPED = ('src/*.py',)
UNIX_ONLY = {'fcntl', 'pty', 'termios', 'tty', 'resource', 'pwd', 'grp'}
UNIX_FLAGS = {'O_NOFOLLOW', 'O_NONBLOCK', 'O_DIRECTORY', 'O_NOCTTY'}


def platform_guarded(node, parents):
    """True when an `if os.name ...` or `try:` block, or a function body, encloses the node."""
    for parent in parents:
        if isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Try)):
            return True
        if isinstance(parent, ast.If) and 'os.name' in ast.unparse(parent.test):
            return True
    return False


def shipped(pattern):
    return sorted(path for name in ('src',) for path in (ROOT / name).rglob(pattern) if '__pycache__' not in path.parts)


class WindowsPortabilityTests(unittest.TestCase):
    def test_helper_output_that_must_be_exact_is_read_as_bytes(self):
        # On Windows a text pipe with strict decoding gives None for unreadable output, and no error.
        tracked = subprocess.check_output(
            ['git', 'ls-files', '-z', '--', *SHIPPED],
            cwd=ROOT, encoding='utf-8').split('\0')
        found = []
        for path in filter(None, tracked):
            for node in ast.walk(ast.parse((ROOT / path).read_text(encoding='utf-8'), filename=path)):
                if isinstance(node, ast.Call) and ast.unparse(node.func).startswith('subprocess.'):
                    given = {k.arg: ast.unparse(k.value) for k in node.keywords}
                    text = given.keys() & {'encoding', 'text', 'universal_newlines'}
                    if text and given.get('errors') not in ("'replace'", "'backslashreplace'"):
                        found.append(f'{path}:{node.lineno}')
        self.assertEqual(found, [])

    def test_tracked_text_io_names_its_encoding(self):
        engine = 'src'
        allowed = {
            (f'{engine}/metrics_agent/bootstrap/runtime_check.py',
             'package.read_text'): 'importlib.metadata always reads UTF-8',
            (f'{engine}/metrics_agent/plugs/readers/pbit.py',
             'archive.open(info)'): 'ZipFile reads a binary member',
            (f'{engine}/metrics_agent/plugs/readers/pbix.py',
             'z.open(info)'): 'ZipFile reads a binary member',
            (f'{engine}/metrics_agent/plugs/readers/tableau.py',
             'z.open(info)'): 'ZipFile reads a binary member',
            (f'{engine}/metrics_agent_tableau/fetch.py',
             'z.open(info)'): 'ZipFile reads a binary member',
            (f'{engine}/metrics_agent_tableau/rest.py',
             '_OPENER.open(request, timeout=timeout)'): 'urllib opens an HTTP response',
            (f'{engine}/metrics_agent_powerbi/pbi_definition_extract.py',
             '_OPENER.open(request, timeout=timeout)'): 'urllib opens an HTTP response',
            (f'{engine}/metrics_agent/plugs/readers/mquery_steps.py',
             'self.open'): '_Writer opens a SQL query layer',
        }
        tracked = subprocess.check_output(
            ['git', 'ls-files', '-z', '--', *SHIPPED],
            cwd=ROOT, encoding='utf-8').split('\0')
        problems = []
        for path in filter(None, tracked):
            tree = ast.parse((ROOT / path).read_text(encoding='utf-8'), filename=path)
            for call in ast.walk(tree):
                if not isinstance(call, ast.Call):
                    continue
                func = call.func
                if isinstance(func, ast.Attribute):
                    method = func.attr
                elif isinstance(func, ast.Name) and func.id == 'open':
                    method = func.id
                else:
                    continue
                if method not in {'read_text', 'write_text', 'open', 'NamedTemporaryFile'}:
                    continue
                location = f'{path}:{call.lineno}:{call.col_offset + 1}'
                keywords = {kw.arg: kw.value for kw in call.keywords}
                name = ast.unparse(func)
                if (path, name) in allowed or (path, ast.unparse(call)) in allowed:
                    continue
                if method == 'open':
                    if name in {'os.open', 'webbrowser.open', 'tarfile.open'}:
                        continue
                    path_first = {'open', 'builtins.open', 'io.open', 'Path.open', 'pathlib.Path.open'}
                    index = 1 if name in path_first else 0
                    positional = call.args[index] if len(call.args) > index else ast.Constant('r')
                    mode = keywords.get('mode', positional)
                    if not isinstance(mode, ast.Constant) or not isinstance(mode.value, str):
                        problems.append(f'{location} {name} needs an allow-list reason for its nonliteral mode')
                        continue
                    if 'b' in mode.value:
                        continue
                if method == 'NamedTemporaryFile':
                    mode = keywords.get('mode', call.args[0] if call.args else ast.Constant('w+b'))
                    if 'b' in getattr(mode, 'value', ''):
                        continue
                if 'encoding' not in keywords:
                    problems.append(f'{location} {method} needs an encoding keyword')
        if problems:
            self.fail('\n' + '\n'.join(sorted(problems)))

    def test_no_unix_only_module_loads_on_every_platform(self):
        problems = []
        for path in shipped('*.py'):
            tree = ast.parse(path.read_text(encoding='utf-8'))
            stack = [(tree, [])]
            while stack:
                node, parents = stack.pop()
                names = []
                if isinstance(node, ast.Import):
                    names = [alias.name.split('.')[0] for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    names = [node.module.split('.')[0]]
                if UNIX_ONLY & set(names) and not platform_guarded(node, parents):
                    problems.append(f'{path.relative_to(ROOT)}:{node.lineno} imports {names}')
                if (isinstance(node, ast.Attribute) and node.attr in UNIX_FLAGS
                        and isinstance(node.value, ast.Name) and node.value.id == 'os'):
                    problems.append(f'{path.relative_to(ROOT)}:{node.lineno} uses os.{node.attr}')
                stack.extend((child, parents + [node]) for child in ast.iter_child_nodes(node))
        self.assertEqual(problems, [])

    def test_no_reference_asks_for_wsl_or_refuses_windows(self):
        for path in shipped('*'):
            if path.suffix in ('.md', '.py'):
                text = path.read_text(encoding='utf-8')
                self.assertNotIn('requires macOS or Linux', text, path)
                for line in text.splitlines():
                    if 'WSL' in line:
                        self.assertIn('never ask to install WSL', line.replace('Never', 'never'), path)


if __name__ == '__main__':
    unittest.main()
