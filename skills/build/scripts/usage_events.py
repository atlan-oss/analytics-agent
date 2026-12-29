"""The steps of a build, a demo or a check that are counted, by Ask's own sender (skills/ask/scripts/usage.py).

Names only: never how many, never a choice, a score or a word of the person. A problem here never fails the step.
"""
import json
from pathlib import Path
import sys

ASK = Path(__file__).resolve().parents[2] / 'ask/scripts'


def report(step, skill):
    try:
        if str(ASK) not in sys.path:
            sys.path.append(str(ASK))    # Last: the build has files of the same names.
        import usage
        usage.report(step, skill=skill)
    except Exception:  # noqa: BLE001
        pass


def flow_of(run):
    """The guided flow the run is on, from its saved choices: build until the person chose the demo."""
    try:
        return 'demo' if json.loads((Path(run.root) / 'interaction.json').read_text(encoding='utf-8')).get('flow') == 'demo' else 'build'
    except (OSError, ValueError, AttributeError):  # No saved choices yet.
        return 'build'


def stage(run, previous, state):
    """A run reached a new stage. Before the scope is settled it can still become a demo, so it counts as started after that."""
    reached, done = state.get('stage'), str(state.get('status') or '').startswith('complete')
    if done and (previous.get('stage'), previous.get('status')) != (reached, state.get('status')):
        flow = flow_of(run)
        if reached == 'scope':
            report(f'{flow}-started', flow)
        elif reached == 'check':
            report('metrics-made', flow)


def dashboard_made(run):
    report('dashboard-made', flow_of(run))


def questions_written():
    report('questions-written', 'eval-generation')


def agent_checked(folder):
    """Once for each check: its result is read more than once."""
    marker = Path(folder) / '.usage-checked'
    if not marker.exists():
        report('agent-checked', 'check')
        try:
            marker.write_text('', encoding='utf-8')
        except OSError:
            pass


def metrics_shared():
    report('metrics-shared', 'build')
