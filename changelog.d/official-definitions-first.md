release: minor

- For a warehouse, it first looks for a definition your team has made official: a semantic view in Snowflake, a metric view in
  Databricks, or a metric or certified query that a connected tool lists. It uses that one as it is, and says so.
- When the rule behind a number is only its own reading of the tables, the card says "Rule not confirmed yet".
- It knows its way around BigQuery, Redshift and PostgreSQL too: how to find tables and past queries, and what each one can't
  show. In BigQuery it caps how much one query may read.
