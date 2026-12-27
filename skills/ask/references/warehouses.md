# Reaching a warehouse

Read only the section for the warehouse in use. Every statement is a single SELECT, sent
through the tool the person chose: a connector already in this conversation, a command line tool already signed
in on their computer, or a warehouse their company connected in Atlan Trident. If none is there, say what is missing and offer
to write the SQL for them to run and paste back.

The connector may be able to change data. This skill never asks it to.

## Through Atlan Trident

When the person is signed in to Trident here and picks it, or has no other way to reach the warehouse and says yes.
[Connect to Atlan Trident](connect.md) covers signing in and how to call its tools.

1. Find the tool: `mcp__search_tools` with "read-only SQL query on Snowflake", or the product they use. Never put a table name or
   the question in it. If several fit, ask which, by title.
2. Run it with `mcp__call_read_tool` only, which refuses anything that can change data.
3. If it is listed under `connect`, the person hasn't signed in to that warehouse yet: ask, call `mcp__connect_server` for it, give
   them the link, and try once more when they are back.

Then follow the section for the product, with this tool in place of its command line.

## Snowflake

- **Through its command line tool**, with the SQL on stdin so that nothing in it is changed on the way:

  ```bash
  snow sql -c <connection> --format json --enable-templating NONE -i <<'SQL'
  <statement>
  SQL
  ```
- **Find tables:**

  ```sql
  select table_schema, table_name, row_count, left(comment, 120) as comment
  from <db>.information_schema.tables
  where table_schema <> 'INFORMATION_SCHEMA'
    and (table_name ilike any ('%<WORD_1>%', '%<WORD_2>%') or comment ilike any ('%<word_1>%', '%<word_2>%'))
  order by row_count desc nulls last limit 50
  ```
- **Columns:** `select column_name, data_type, comment from <db>.information_schema.columns where
  table_schema = '<SCHEMA>' and table_name = '<TABLE>'`
- **Past queries**, in this order, stopping at the first that answers:
  1. A view an admin has made of query texts without user names, if there is one: `select table_catalog,
     table_schema from <db>.information_schema.views where table_name = 'QUERY_SHAPES'`. It holds one row
     per query, so it is fast: search it as often as the question needs. Columns `sql`, `exec` (runs),
     `users` (how many people).
  2. `snowflake.account_usage.query_history`, when the role can read it. Text `query_text`, user
     `user_name`, start `start_time`. Filter `execution_status = 'SUCCESS' and query_type = 'SELECT'`
     and group by `query_parameterized_hash`.
  3. The same view in another database, when that history is refused: `select database_name from
     <db>.information_schema.databases`, then the search in 1 for each of them, in one statement joined with
     `union all`. Leave out `SNOWFLAKE` and `SNOWFLAKE_SAMPLE_DATA`.
  4. The person's own last seven days, which needs no grant:

     ```sql
     select left(mode(query_text), 4000) as sql, count(*) as runs, count(distinct query_text) as versions,
            max(start_time) as last_run, query_parameterized_hash as shape
     from table(<db>.information_schema.query_history_by_user(
            end_time_range_start => dateadd('hour', -167, current_timestamp()), result_limit => 10000))
     where execution_status = 'SUCCESS' and query_type = 'SELECT'
       and (query_text ilike '%<business word>%' or query_text ilike '%<likely table>%')
     group by query_parameterized_hash order by runs desc limit 20
     ```

     Seven full days is refused, so the window is 167 hours. Say that this covers only their own recent
     queries.

## Databricks

- **Through its command line tool:** write the request to a file in a temporary folder, so that nothing in the
  SQL is changed on the way: `{"warehouse_id": "<id>", "statement": "<statement>", "wait_timeout": "50s"}`. Send
  it with `databricks api post /api/2.0/sql/statements -p <profile> --json @<file>`, then delete the file. Ask
  for the warehouse id if it is missing. Read a `PENDING` one with `databricks api get
  /api/2.0/sql/statements/<statement_id> -p <profile>`.
- **Find tables:** the same search without `row_count` on `<catalog>.information_schema.tables`, with `ilike` on
  `table_name` and `comment`.
- **Columns:** `select column_name, data_type, comment from <catalog>.information_schema.columns where
  table_schema = '<schema>' and table_name = '<table>'`
- **Past queries:** first look for a view an admin has made of query texts without user names, in every catalog at
  once: `select table_catalog, table_schema from system.information_schema.views where table_name =
  'query_shapes'`. Its columns are `sql`, `exec` (runs) and `users` (how many people). Without one, use
  `system.query.history`, when the person can read system tables. If the text reads `<REDACTED>`, which it does
  unless an admin gave them access, treat the history as one you can't read. Text `statement_text`, user `executed_by_user_id`, start `start_time`. Filter `execution_status =
  'FINISHED' and statement_type = 'SELECT'`. A daily report has a new date in it each day, so group by the text
  without its values: `regexp_replace(statement_text, "'[^']*'|[0-9]+", '?')`. Use that as the `shape` too.

## Another warehouse or database

Use its `information_schema` for tables and columns, and its own documented query history for past
queries. If it has none you can read, ask whether someone can export past queries to a file.
