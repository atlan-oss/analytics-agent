# Atlan Trident: your team's shared metrics

Trident keeps a team's metrics in one place, where people and AI tools look them up. The plugin brings a connection to it,
`atlan-trident`. Use it only after a yes, and only for the two things below. Everything runs under the person's own sign-in.

## Contents

- Sign in
- Find a released metric
- Share a rule with the team

## Sign in

The person is signed in when a tool whose name ends in `registry__list_workspaces` can be called here. It may belong to
`atlan-trident` or to another Atlan Trident connection they already have: use whichever works, and go by the end of a tool's
name, since the start differs in each app.

Not signed in: help them once, then carry on with what they asked.

- `atlan-trident` offers an `authenticate` tool: call it, and give them the link it returns.
- **Claude Code and the Claude desktop app's Code tab:** "Type `/mcp`, choose **atlan-trident** and sign in in your browser. Then
  come back here and say done."
- **Claude chat and Cowork:** "Open this plugin's page, and under **Connectors** connect **atlan-trident**. Then say done." On a
  Team or Enterprise plan, an Owner adds it first.
- **Codex:** "Run `codex mcp login atlan-trident` in a terminal, then start Codex again."
- **Another tool:** its page for MCP servers.

If they stop, or the sign-in page says their company isn't on Trident yet, say that the rule is safe in their project and can be
shared later. Don't ask again in this conversation.

**Calls:** make the first one through `mcp__call_read_tool`, with the tool's name, its `arguments` and an `objective`. Send the
`session_id` it returns, and a `rationale`, with every call after it. Other people at their company can read both texts, so write
"Use a shared metric" or "Share a metric with the team", never the question, a number or SQL. A tool below that isn't listed here
runs through `mcp__call_read_tool` or, when it writes, `mcp__call_write_tool`.

## Find a released metric

1. Search with `extension__metric__search_metrics`: `semantic: true`, `include_definition: true`, `definition_limit: 2`, and as
   `query` the measure's short name, such as "average ticket price". The person's whole question finds much less.
2. Keep a metric only if its name or formula measures what was asked. An empty search does not prove
   there is none: try once more with `semantic: false`.
3. Use a released version only. Skip a rejected or withdrawn one.
4. Run the metric's formula, filters and level of detail as they are, on the person's own data source.
   Add only the filters the question needs.
5. In the answer, **Based on** names the metric: "<name>, a released metric in Atlan Trident".

If nothing measures the question, carry on with past queries.

## Share a rule with the team

Only a rule that the person confirmed and that is saved in the project.

1. **Where.** Ask which workspace, by display name. From `registry__list_workspaces`, offer up to three where `can_manage` is true,
   and the personal one. If they name another, find it with `query`. Say who can use it once it's saved: "anyone at your company who
   opens that workspace" when its `visibility` is `public`, "its members" when it isn't, and "only you" for the personal one. If they
   wanted their team to have it and choose the personal one, say that the team won't see it there.
2. **Already there?** Search for the measure as above. If a metric already measures it, say so and where it is, show how it
   differs, and ask whether to use that one instead of adding a second.
3. **Save.** Call `registry__create_artifact` with the kind `metric`. Take every value from the kept rule. Its whole SQL goes in
   `examples`. `aggregation.type` is `sum`, `count`, `count_distinct`, `ratio`, `min`, `max` or `custom`: an average is a `ratio`, a sum over
   a count. `output.datatype` is `decimal` or `integer`. When the data is a file, `dialect` is `sqlite`, and the description ends with the file it belongs to: "Calculated on tickets.sqlite."

```json
{"kind": "metric", "metadata": {
  "name": "on-time-delivery-rate", "display_name": "On-time delivery rate", "workspace_id": "workspace_...",
  "source_id": "analytics-agent/on-time-delivery-rate",
  "description": "Share of finished jobs done within 7 days of the planned date.",
  "definition": {
    "spec_version": "1.0-draft.4", "version": 1, "dialect": "snowflake",
    "formula": "COUNT_IF(j.actual_end_date <= DATEADD(day, 7, j.planned_date)) / COUNT(*)",
    "aggregation": {"type": "ratio", "zero_denominator": "null"},
    "output": {"alias": "on_time_delivery_rate", "datatype": "decimal"},
    "source": {"entity": "jobs", "alias": "j", "table": "OPERATIONS.PUBLIC.JOBS", "timeframe_column": "j.actual_end_date"},
    "joins": [{"name": "s", "to": "OPERATIONS.PUBLIC.SITES", "sql": "s.site_id = j.site_id", "cardinality": "many_to_one", "origin": "analytics-agent"}],
    "mandatory_filters": ["j.status = 'complete'"], "exclusions": ["cancelled jobs"],
    "examples": [{"source": "analytics-agent", "question": "What is our on-time delivery rate?", "sql": "SELECT ..."}]}}}
```

   Leave `joins` out when the SQL has none. A refusal names the field to correct: correct it and send it once more.
4. **A rule that has a `trident` id** is already there. Read it with `registry__get_artifact`, then send the changed definition with
   `registry__append_artifact_version`, that `artifact_id` and its `etag` as `if_match`. Raise `version` by one.
5. **Remember it.** Run `ASK definitions shared <the metric's id> <the rule's name>`, so a later change updates the same metric.
6. **Say so** in two lines: the metric's name, the workspace, and who can use it now. No ids.

To give it to another workspace later, share it again from step 1. If a call is refused because of access, say which workspace
refused and offer another. Never save anywhere they didn't choose.
