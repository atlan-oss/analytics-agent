# Analytics engine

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

## Read a dashboard and compare totals

Each command prints one JSON object on standard output. A successful command includes `"ok": true` and exits with
code 0. A command that cannot run prints `{"ok": false, "error": "A sentence explaining why."}` and exits with code 1.
From Python, call `translate`, `totals`, or `judge` from `metrics_agent.dashboard` for the results without the CLI's `ok` field.

### Read a dashboard

Run `python -m metrics_agent.dashboard request.json` with a Power BI or Tableau request like this.

```json
{"tool":"powerbi","path":"/reports/Sales.rdl","folder":"/work/sales-read","dialect":"sqlite"}
```

The run folder must be empty. The engine creates it if needed. Keep the request file and the dashboard outside that
folder. Give the dialect when the dashboard names several warehouses or gives no warehouse.
The reply has a `read` object with the numbers, tiles, lists, tables, and parameters. Each number has SQL or a reason.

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
