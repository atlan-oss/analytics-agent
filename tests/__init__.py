"""Set the test environment before a page or a child process can start."""
import os

BROWSER = os.environ['BROWSER'] = 'true'
os.environ.pop('CODEX_THREAD_ID', None)
os.environ.pop('CLAUDE_CODE_ENTRYPOINT', None)
