# Analytics Engine

The Python code that Atlan's analytics plugins share. It reads a Power BI or Tableau dashboard, turns its formulas into SQL,
builds metrics from tables and past queries, and checks numbers.

It isn't installed on its own. A plugin downloads one version of it, after the person agrees, and runs it offline. The
instructions that an agent reads stay in each plugin: this package holds only code and the data files that the code reads.

| Folder | What it holds |
|---|---|
| `src/metrics_agent` | Building a metric, and translating a dashboard's formulas |
| `src/metrics_agent_powerbi`, `src/metrics_agent_tableau` | Reading a dashboard |
| `src/metrics_agent_snowflake`, `src/metrics_agent_databricks`, `src/metrics_agent_postgres` | Reading a warehouse |
| `src/eval_builder` | Test questions with checked answers |
| `tests/` | Its tests. They run the SQL that the engine writes, and compare the numbers |

## Start a plugin on this engine

Create a plugin folder with `tools/` and `skills/read-dashboard/scripts/`. Copy
`tools/shared.py` from Analytics Agent. Put this `pyproject.toml` at the root. Pin the engine to the
version you ship and include any engine extras your plugin needs in that pin.

```toml
[project]
name = "dashboard-example"
version = "0.1.0"
requires-python = ">=3.11,<3.14"
dependencies = ["analytics-engine==1.0.0"]
```

From the plugin root, run `uv lock --no-config` and ship the resulting `uv.lock` with the project.
With the pinned engine installed in your development environment, run
`python3 tools/shared.py update --scripts skills/read-dashboard/scripts`. Use the same option with
`check` to verify the copies. The helper uses the plugin's own `engine/src` if present. Otherwise it
reads the engine version in `uv.lock` and finds the matching installed package or source checkout.

The scripts folder receives `prepare.py`, `locked_runtime.py`, `runtime_check.py`, `metric.py`,
`trident.py`, `shown.py`, and `drawn.py`. Without `--scripts`, the helper uses `skills/migrate/scripts` when it
exists. Otherwise it puts the rule scripts in `skills/ask/scripts`. With `skills/setup/scripts`
present it also puts `prepare.py` there, `shown.py` and `drawn.py` in `skills/build/scripts`, and the two runtime
scripts at the root.

Add this `package_words.py` beside `prepare.py`. This example only reads local dashboards.

```python
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent  # Folder holding the runtime scripts.
ROOT = SCRIPTS.parents[2]  # Plugin root holding the project and lock.
PREPARE = SCRIPTS / "prepare.py"  # Setup entry point.
NAME = "Dashboard example"  # Name shown to the person.
SLUG = "dashboard-example"  # Folder name for the saved setup record.
ENV_PREFIX = "DASHBOARD_EXAMPLE"  # Prefix for the runtime's environment variables.
CORE = "read a dashboard"  # What everyone who sets up the plugin can do.
BASIC = {"dashboard"}  # Setup choices that need only the core packages.
FEATURES = {}  # Optional engine extras and the tasks each adds.
NEEDS = {}  # Other extras each choice needs.
STDLIB_FEATURES = set()  # Features that need no extra packages.
DEFAULT_FEATURE = None  # Extra to select by default.
ALLOW_ALL = False  # Whether setup offers all extras at once.
IMPORTS = {"core": ("metrics_agent.dashboard",)}  # Imports to verify by feature.
REPAIR = {"core": ("analytics-engine", "sqlglot", "pyyaml", "jsonschema")}  # Packages to clear from the cache when a feature can't load.
TRACK_HOST = False  # Whether the launched script needs the caller's path and directory.
SETUP = "python3 skills/read-dashboard/scripts/prepare.py"  # How to invoke setup.
SETUP_ACTION = "Run setup again."  # What to do after a setup problem.
START_ACTION = "Check the setup status."  # What to do when the tools fail to start.
MISSING_ACTION = "Run setup to prepare the tools."  # What to do when packages are missing.
STALE_APPROVED = "Run setup to check the updated packages."  # What to do when a prior approval covers an update.
REFRESH_NOTICE = None  # Message for an approved refresh, or None to ask again.

def report_ready(result, ready):  # Return the setup reply and a callback for any extra output.
    return result, lambda: None
```

In the plugin's skill instructions, run
`python3 skills/read-dashboard/scripts/prepare.py --plan dashboard` before the first download.
Show the person the package sources, packages, and download size the plan lists, along with any
Python download it needs. Ask for their agreement before using `--apply dashboard` or the
`python_setup` command printed by the plan. Use `--check dashboard` to check an existing setup offline.

Save the dashboard request described below and run it from the plugin root. Both the request
filename and its dashboard path should be absolute.

```bash
uv run --frozen --isolated --no-dev --no-build --no-config --no-python-downloads --offline   python -m metrics_agent.dashboard /work/request.json
```

The engine does not ship instructions for an agent. Write your own skill instructions for consent,
reading a dashboard, and explaining the results. If your plugin builds metric cards, supply the
agent-facing instructions for the stages that call them. Analytics Agent keeps these at
`gates/propose-metrics/GATE.md`, `gates/merge-metrics/GATE.md`, and
`gates/author-metric-card/GATE.md` alongside its build skill.

For an engine update, change the pin, regenerate `uv.lock`, refresh the bootstrap copies from the
new version, and rerun your plugin's tests. Ship the pin, lock, and copies together.

## Read a dashboard and compare totals

Each command prints one JSON object on standard output. A successful command includes `"ok": true` and exits with
code 0. A command that cannot run prints `{"ok": false, "error": "A sentence explaining why."}` and exits with code 1.
From Python, call `translate`, `totals`, or `judge` from `metrics_agent.dashboard` for the results without the CLI's `ok` field.

### Read a dashboard

Run `python -m metrics_agent.dashboard request.json` with a Power BI or Tableau request like this.

```json
{"tool":"powerbi","path":"/reports/Sales.rdl","folder":"/work/sales-read","dialect":"sqlite"}
```

Give the dashboard an absolute path. The run folder must be empty. The engine creates it if needed. Keep the request file and the dashboard outside that
folder. Give the dialect when the dashboard names several warehouses or gives no warehouse.
The reply has a `read` object with the numbers, tiles, lists, tables, and parameters. Each number has SQL or a reason.
A tile names the kind of chart as the dashboard's file does, `visual`, and its `subtitle` when there is one.

To read a published report, give its link to the same command.

```json
{"tool":"powerbi","link":"https://app.powerbi.com/groups/11111111-1111-1111-1111-111111111111/reports/22222222-2222-2222-2222-222222222222","folder":"/work/linked-read","dialect":"tsql"}
```

The reader uses your Power BI sign-in. Follow any sign-in instructions on standard error. For Tableau Cloud,
configure your server, site, and sign-in in the environment before running the command.

### Plan totals

Run `python -m metrics_agent.dashboard totals --run /work/finished-build` on a completed metric build.
The reply has `pairs` and `unpaired` beside `ok`. Each entry has a `source_id`. A pair includes the metric's
canonical total SQL, the dashboard number's SQL at the same grain and filter scope, and the originating
question unit IDs. An unpaired entry gives a reason. Planning runs offline and leaves the finished run intact.

### Judge two results

Run `python -m metrics_agent.dashboard judge results.json` with both query results.

```json
{"metric":{"rows":[[7]]},"dashboard":{"rows":[[7]]}}
```

The reply is `{"ok":true,"status":"same"}`. Other comparisons return `different` with both values, or
`can't be compared` with a reason, such as a query result with an `error`. Whole numbers compare exactly
and decimals use a relative tolerance of 1e-9. The judge runs offline.

## Changing it

1. Write the test first, and see it fail. The tests need [uv](https://docs.astral.sh/uv/):

   ```bash
   uv sync --frozen --no-config --all-extras
   uv run --frozen --no-config --all-extras python -m unittest discover -s tests
   ```

2. Raise `version` in `pyproject.toml`, then run `uv lock --no-config`. Without `--no-config` the lock file names the package
   index of your own computer.
3. When it is merged and CI passes, GitHub Actions builds the package, checks it against the source, and tries the installed
   wheel. It checks the draft's downloads before publishing `engine-v<version>` on this repository's
   [releases](https://github.com/atlan-oss/analytics-agent/releases).
4. A plugin moves to it in a pull request of its own, with that plugin's tests. A version that is out never changes.

**A wrong number is worse than a missing one.** What the engine can't translate exactly, it refuses with a reason. Never loosen
a refusal without a test that runs the SQL and compares the number.

Licensed under [Apache-2.0](LICENSE).
