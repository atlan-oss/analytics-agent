# Reaching a warehouse

Read only the section for the warehouse in use. Every statement is a single SELECT, sent
through the tool the person chose: a connector already in this conversation, a command line tool already signed
in on their computer or, if they are signed in to Atlan Trident here, a warehouse their company connected in it. If none is there, say
what is missing and offer to write the SQL for them to run and paste back.

The connector may be able to change data. This skill never asks it to.

## Through Atlan Trident

When the person is signed in to Trident here and picks it, or asks for it themselves. Don't bring it up otherwise.
[Connect to Atlan Trident](connect.md) covers signing in.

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
- **Official metrics**, in semantic views. Look here before past queries:

  ```sql
  select semantic_view_schema, semantic_view_name, table_name, name, expression, synonyms, comment
  from <db>.information_schema.semantic_metrics
  where name ilike any ('%<WORD_1>%', '%<WORD_2>%') or comment ilike any ('%<word_1>%', '%<word_2>%')
     or array_to_string(synonyms, ' ') ilike any ('%<word_1>%', '%<word_2>%') limit 50
  ```

  To use one, name its view: `select <dimension>, agg(<metric>) from <db>.<schema>.<semantic view> group by 1`. Its
  dimensions are in `information_schema.semantic_dimensions`. The metric already holds its own filters.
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
- **Official metrics**, in metric views. Look here before past queries: `select table_catalog, table_schema, table_name,
  view_definition from system.information_schema.views where view_definition ilike '%measures:%' and (table_name ilike
  '%<word>%' or view_definition ilike '%<word>%') limit 50`. A definition can be empty when someone else owns the view. If a
  view found by its name looks right, try `select measure(<column>) from <view>`: it works only on a metric view. To use one:
  `select <dimension>, measure(<measure>) from <view> group by all`.
- **Past queries:** first look for a view an admin has made of query texts without user names, in every catalog at
  once: `select table_catalog, table_schema from system.information_schema.views where table_name =
  'query_shapes'`. Its columns are `sql`, `exec` (runs) and `users` (how many people). Without one, use
  `system.query.history`, when the person can read system tables. If the text reads `<REDACTED>`, which it does
  unless an admin gave them access, treat the history as one you can't read. Text `statement_text`, user `executed_by_user_id`, start `start_time`. Filter `execution_status =
  'FINISHED' and statement_type = 'SELECT'`. A daily report has a new date in it each day, so group by the text
  without its values: `regexp_replace(statement_text, "'[^']*'|[0-9]+", '?')`. Use that as the `shape` too.

## BigQuery

- **Cost:** a query is billed by what it reads, and LIMIT doesn't lower that. Name the columns you need, filter on the
  partition column, and cap each query. When the cap stops one, say how much it would read and ask.
- **Through its command line tool**, with the SQL on stdin:

  ```bash
  bq query --use_legacy_sql=false --format=json --max_rows=1000 --maximum_bytes_billed=100000000000 <<'SQL'
  <statement>
  SQL
  ```
- **Find tables:** `select t.table_name, o.option_value as description from <project>.<dataset>.INFORMATION_SCHEMA.TABLES t
  left join <project>.<dataset>.INFORMATION_SCHEMA.TABLE_OPTIONS o on o.table_name = t.table_name and o.option_name =
  'description'`, for each dataset in `<project>.INFORMATION_SCHEMA.SCHEMATA`.
- **Columns**, nested ones too: `select field_path, data_type, description from
  <project>.<dataset>.INFORMATION_SCHEMA.COLUMN_FIELD_PATHS where table_name = '<table>'`
- **Past queries:** `` `<project>`.`region-<region>`.INFORMATION_SCHEMA.JOBS_BY_PROJECT ``, or `JOBS_BY_USER` for the person's
  own when that is refused. Text `query`, user `user_email`, start `creation_time`, which must be filtered. Filter
  `state = 'DONE' and error_result is null and statement_type = 'SELECT'`, and group by
  `query_info.query_hashes.normalized_literals`. It has no `ilike` and no `mode`: use `lower(query) like` and
  `any_value(query)`.

## Redshift

- **Tables and columns:** `svv_all_tables` (`remarks` is the comment) and `svv_all_columns`.
- **Past queries:** `sys_query_history`. Text `query_text`, which holds the first 4,000 characters, user `user_id`, start
  `start_time`. Filter `status = 'success' and query_type = 'SELECT'`, group by `generic_query_hash`, and use
  `max(query_text)` where the search says `mode`. Unless the person is an admin they see only their own queries: say so.

## PostgreSQL

- **Through its command line tool**, in a session that can only read:

  ```bash
  PGOPTIONS='-c default_transaction_read_only=on' psql -X --csv -v ON_ERROR_STOP=1 "<connection name>" <<'SQL'
  <statement>
  SQL
  ```
- **Find tables:** `information_schema.tables`, with `obj_description((quote_ident(table_schema) || '.' ||
  quote_ident(table_name))::regclass)` for the comment.
- **Past queries:** `pg_stat_statements`, when it is installed. Text `query`, runs `calls`, one row per query and person, so
  `count(distinct userid)` gives the people. Keep the ones that start with `select` or `with`. **It has no dates** and covers
  everything since its last reset, which can be years. So change the question before the yes: "the queries your team ran since the
  database's list of queries was last reset, which can be years ago" in place of "in the last 30 days", and say the same under
  **Based on**. **The values are gone:** the text says `status = $1`. Take the tables, joins and
  columns from it, and settle which values count with the data and the person.

## Another warehouse or database

Use its `information_schema` for tables and columns, and its own documented query history for past
queries, such as `system.query_log` in ClickHouse. If it has none you can read, ask whether someone can export past queries
to a file.
