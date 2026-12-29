# Retrieve released context, then reach the data

## Which run is selected

For a person asking about the current folder or a named build, use [Ask's built definitions](../../ask/references/built-definitions.md).
A build or accuracy check can also pass a run explicitly. Keep its selected connection, local data or warehouse.
For an check helper, use the context variant it was given, execute fresh SQL and return the requested JSON.
The columns-only variant must not discover project definitions. The helper may read the selected run's checked definitions
when its variant gives it those definitions.

## Explicit local exploration

Use the run's saved definitions and its read-only `PROJECT execute -` with a JSON request containing `sql`, separate parameters,
`limit` and `"answer": {"question": "<the question>", "metrics": ["<definition name>"]}` when called from a build step
that asks for its own card. Preserve the formula, grain and filters, execute fresh SQL on the recorded connection, and apply
[explanation checks](answer-checks.md). For a person asking through Ask, show Ask's card in step 6.
Say when the run uses sample data on this machine. For a team answer, follow the released route below.

## Released answers

The current harness owns authenticated Atlan calls. Every team answer searches and reads fresh
released definitions; local drafts, search snippets and remembered setup answers are not
the definition source. No new agent or eval is required.

For a selected setup run, read `PROJECT status` for its workspace, release IDs and executor.
Search relevant metrics and saved queries in Atlan Trident by the measure's short name, first with `semantic: true`, then once more with `semantic: false`:
the first alone misses names that are there. Fetch complete `registry__get_artifact`
responses at a release, and retain the full definition and release metadata. Prioritize the
selected estate. Use saved queries for detail questions or when they already answer the request.

For a saved-query answer, run `PROJECT answer "<request.json>"`:

```json
{"readbacks": {"workspace_id": "workspace_example", "artifacts": ["complete MCP response objects"]},
 "artifact_id": "sql_query_example", "parameters": {}, "limit": 100,
 "answer": {"question": "<the person's question>", "metrics": ["<the saved query's name>"]}}
```

With `answer` and a selected run, the result hands over the answer card, as `PROJECT execute`
does; a plan for the warehouse names, in its `next`, the `visual answer` call that draws it once
its rows are back. A saved query's card leads with the column that query answers with, from its
own record. For an answer to a typed question whose result has several number columns, none named
for the metric, add `"column": "<the column that answers>"` to `answer`; without it the card is
not drawn and the result says so.

Replace the illustrative array with actual complete objects. The helper checks the released
revision against the setup receipt, uses its SQL, checks parameter names and selects execution:

- **SQLite or DuckDB:** converts Trident placeholders outside literals/comments into native
  bindings (`:name` or `$name`), executes read-only against the recorded database and returns
  fresh results.
- **Warehouse:** when the result says `execute_in_host`, dispatch the returned SQL through
  the recorded read-only tool. For `binding_mode: native`, pass separate parameters in the
  tool's syntax. For `binding_mode: typed_literal`, use its SQL as returned. The helper
  checks each value first. If the result says `held`, give its reason and send no query.

Do not rewrite the released formula or change its dialect to fit a different connection.
A changed release requires source/check review and refreshed MCP receipts. Withdrawn,
rejected, incomplete or mismatched releases stop this path, with no head or local-draft fallback.

For a metric without a suitable saved query, use `PROJECT retrieved "<readbacks.json>"`, construct
SQL preserving the retrieved formula, joins, population, grain and mandatory filters, then
use `PROJECT execute -` locally or `PROJECT warehouse-sql -` for the warehouse. Pass
`sql` with named placeholders and a separate `parameters` object on stdin. Use the
returned binding mode as above. Check denominators, join multiplication,
truncation and date basis before answering. Say what could not be measured.
For explanations, exclusions or comparisons, apply [explanation checks](answer-checks.md)
to both saved-query and metric answers. Check all formula components before claiming an
excluded population changes nothing; an unchanged ranking does not establish an unchanged total.

For an ordinary question with no setup run, follow the Ask skill's released-context discovery
and connection steps directly. Do not require setup, a local receipt, local files or DuckDB.
The pure `retrieval.validate(payload)` and `retrieval.query_plan(request, execution)` functions
also support this case without a receipt; callers must supply actual fresh MCP responses.
They do not contact or authenticate to Atlan themselves.

Lead with the result and cite each metric or saved query under **Based on**, by its display name. Use the page URL when the connected tool provides a verified one. Retain executed SQL and bounded results; show SQL when asked.
Never claim success from a query plan or failed execution. If no relevant release exists, say
"Nothing saved for your setup measures this." Follow Ask's next steps for what the person requests.
