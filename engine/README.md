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

## Changing it

1. Write the test first, and see it fail. The tests need [uv](https://docs.astral.sh/uv/):

   ```bash
   uv sync --frozen --no-config --all-extras
   uv run --frozen --no-config --all-extras python -m unittest discover -s tests
   ```

2. Raise `version` in `pyproject.toml`, then run `uv lock --no-config`. Without `--no-config` the lock file names the package
   index of your own computer.
3. When it is merged and CI passes, GitHub Actions builds the package, checks it against the source and publishes it as
   `engine-v<version>` on this repository's [releases](https://github.com/atlan-oss/analytics-agent/releases).
4. A plugin moves to it in a pull request of its own, with that plugin's tests. A version that is out never changes.

**A wrong number is worse than a missing one.** What the engine can't translate exactly, it refuses with a reason. Never loosen
a refusal without a test that runs the SQL and compares the number.

Licensed under [Apache-2.0](LICENSE).
