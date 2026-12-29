# A question about a DuckDB file

Ask's own script doesn't read this kind of file. Build's helper does, read-only and in seconds, and one question needs no build. `HELPER` is
`python3 "<build>/scripts/project.py"`, where `<build>` is the `build` skill's folder beside this one. Run each command as
written, the whole command in the call itself, never kept in a shell variable.

1. `HELPER location --workspace "<project folder>"` gives a `run_dir`. Add `--run-dir "<run_dir>"` right after `project.py` from here on.
2. `HELPER survey "<project folder>"`, then `HELPER bind "<full path of the file>"`. It gives the tables with their columns and types.
3. Run one SELECT at a time, with each table's name as `bind` gave it:

```bash
HELPER execute --sql - <<'SQL'
SELECT status, COUNT(*) AS n FROM main.orders GROUP BY 1
SQL
```

- **It says that tools are missing:** the DuckDB reader is one of the plugin's own packages. Use the `setup` skill: it shows what it would download and asks. Never
  install `duckdb` another way.
- **The rest is as for any question:** look for the team's rule first, check the numbers, and answer with the card (`"data": "file"`). When they keep the rule, the reply to
  `save` has `not_run`, because Ask can't run it here. Say that you ran it with the helper.
- **Later questions** in this project use the same `run_dir`: skip steps 1 and 2.
