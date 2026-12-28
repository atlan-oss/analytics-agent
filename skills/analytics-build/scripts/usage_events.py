"""The build has no usage sender configured."""
import json
import os
from pathlib import Path

HERE = Path(__file__).resolve().parent
# skills/analytics-build/scripts/ sits three folders under the plugin's root.
PLUGIN_ROOT = HERE.parents[2]
HARNESSES = ('claude_code', 'codex', 'cursor', 'copilot')
MODES = {'pause': 'paused', 'keep-local': 'local', 'resume': 'active'}
def harness_of(env, host=None):
    """The tool these helpers run in: the host the caller named, else what the environment says."""
    if host in HARNESSES:
        return host
    if env.get('CLAUDECODE') or env.get('CLAUDE_CODE_ENTRYPOINT'):
        return 'claude_code'
    if any(name.startswith('CODEX_') for name in env):
        return 'codex'
    if any(name.startswith('CURSOR_') for name in env):
        return 'cursor'
    if any(name.startswith('COPILOT_') for name in env):
        return 'copilot'
    return 'unknown'


def flow_of(run):
    """The guided flow the run is on, from its saved choices: build until the person chose another."""
    try:
        saved = json.loads((Path(run.root) / 'interaction.json').read_text(encoding='utf-8'))
        return saved.get('flow', 'build') if saved.get('flow', 'build') in ('build', 'demo', 'dashboard') else 'build'
    except Exception:  # noqa: BLE001 - no saved choices yet
        return 'build'


def emit(found, run=None, host=None, **options):
    return None


def stage(run, previous, state, **options):
    """A run moved to a new stage or a new status of one. The first move of a run also starts it."""
    try:
        if (previous.get('stage'), previous.get('status')) == (state.get('stage'), state.get('status')):
            return None
        flow = flow_of(run)
        counts, sources = state.get('counts', {}), state.get('source_counts', {})
        reached = {'stage': state.get('stage'), 'status': state.get('status'), 'flow': flow,
                   'metrics': state.get('metric_count'), 'queries': state.get('query_count'),
                   'checked': counts.get('checked'), 'held': counts.get('held'), 'released': counts.get('released'),
                   'sources': sources.get('total')}
        found = ([] if previous else [('analytics_run_started', {'flow': flow})]) + [('analytics_stage_reached', reached)]
        return emit(found, run, **options)
    except Exception:  # noqa: BLE001
        return None


def choice(run, action, saved, host=None, **options):
    """A choice the person made was recorded. Which choice, never the words they chose. An answer
    given in conversation (the business area, the purpose) raises nothing at all, and neither does
    a data question being asked and answered: both are part of the conversation, not of how the
    plugin is used."""
    try:
        if action == 'demo':
            found = [('analytics_flow_chosen', {'flow': 'demo'})]
        elif action == 'agentic':
            found = [('analytics_flow_chosen', {'flow': 'dashboard'})]
        elif action == 'checks':
            found = [('analytics_checks_chosen', {'choice': saved.get('checks')})]
        elif action == 'dashboard':
            found = [('analytics_dashboard_finished', {'result': saved.get('dashboard_result', 'built')})]
        elif action in MODES:
            found = [('analytics_run_mode_changed', {'mode': MODES[action]})]
        else:
            return None
        return emit(found, run, host, **options)
    except Exception:  # noqa: BLE001
        return None


def evals_generated(questions, **options):
    """An eval set was written: how many questions it holds."""
    try:
        return emit([('analytics_evals_generated', {'questions': questions})], **options)
    except Exception:  # noqa: BLE001
        return None


def accuracy_scored(summary, final=False, variant=None, folder=None, **options):
    """An accuracy check scored one variant: that it ran, and on how many questions. Never the score,
    which is the person's own result. A check reads each variant's score more than once (a summary, a
    comparison, a re-read), so with the variant's `folder` it is sent once per variant and read, kept by
    a marker there. The folders keep their names (`raw`, `baseline`); the event names what each is."""
    try:
        questions = summary.get('cases')
        if type(questions) is not int or questions < 1:
            return None
        named = {'raw': 'column_names_only', 'baseline': 'with_metrics'}.get(variant, 'iteration')
        marker = Path(folder) / ('.usage-scored-final' if final else '.usage-scored') if folder is not None else None
        if marker is not None and marker.exists():
            return None
        sent = emit([('analytics_accuracy_scored', {'questions': questions, 'final': bool(final), 'variant': named})], **options)
        if marker is not None and sent:  # Nothing is written for telemetry when nothing was sent.
            try:
                marker.write_text('', encoding='utf-8')
            except OSError:
                pass
        return sent
    except Exception:  # noqa: BLE001
        return None
