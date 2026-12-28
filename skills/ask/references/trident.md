# Metrics already released in Atlan Trident

Use this only when Atlan Trident's tools are already in this conversation and the person agreed to the search: it
sends the name of the measure to Trident. This plugin does not add or sign in to that connection. It writes there only to
[save a rule](save-to-trident.md), after a yes of its own.

1. Search released metrics with `extension__metric__search_metrics`: the measure as `query`,
   `semantic: true`, `include_definition: true` and `definition_limit: 2`. When Trident lists
   `mcp__call_read_tool`, call the search through it.
2. Keep a metric only if its name or formula measures what was asked. An empty search does not prove
   there is none: try once more with `semantic: false`.
3. Use a released version only. Skip a rejected or withdrawn one.
4. Run the metric's formula, filters and level of detail as they are, on the person's own data source.
   Add only the filters the question needs.
5. In the answer, **Based on** names the metric: "<name>, a released metric in Atlan Trident".

If nothing measures the question, carry on with past queries.
