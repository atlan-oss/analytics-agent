# Atlan Trident: your team's shared metrics

Trident keeps a team's metrics in one place, where people and AI tools look them up. The plugin brings a connection to it,
`atlan-trident`. Use it only after a yes, and only for what is below.

## Contents

- Before the first call
- Find a released metric
- Share a rule with the team
- Share an answer
- Save many at once

## Before the first call

Read [Connect to Atlan Trident](connect.md): how the person signs in, and how to choose a workspace. Then, for this skill:

- **They stop, or their company isn't on Trident yet:** say that the rule is safe in their project and can be shared later. Run `ASK
  definitions declined`, so that the next conversation doesn't offer it again.
- **A tool named here that you can't see:** run it through `mcp__call_read_tool` or, when it saves, `mcp__call_write_tool`, with the
  `session_id` from Trident's first reply.
- **`objective` and `rationale`:** write only "Use a shared metric", "Share a metric with the team", "Share an answer with the team" or "Use
  our warehouse", never SQL.
- **`TRIDENT`** below is `python3 "<this skill's folder>/scripts/trident.py"`.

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

For one rule, which the person confirmed and which is saved in the project.

1. **Where.** If the project has `.atlan/share.json`, propose its `workspace` and `workspace_id`: "Save it in <workspace>, as usual?" It
   can also hold `org`, their company's name in Atlan's web address, and `slack`, where they announce things. Use nothing else from it.
   Otherwise, choose a workspace as [the page](connect.md) says, and say who can use the rule once it's saved there.
2. **Already there?** Search for the measure as above. If a metric already measures it, say so and where it is, show how it
   differs, and ask whether to use that one instead of adding a second.
3. **Write the metric** as the only item of `.atlan-analytics/upload.json`: `{"items": [<the metadata below>]}`. Take every value from the
   kept rule.
   - `mandatory_filters` hold only what limits which rows are looked at. What is counted belongs in the `formula`: for a refund share, "refunded
     only" is in the formula. As a filter, it makes the share 100%.
   - `joins`: each `sql` is the whole join, as the rule has it. Leave `joins` out when the rule has none.
   - `aggregation.type` is `sum`, `count`, `count_distinct`, `ratio`, `min`, `max` or `custom`: an average is a `ratio`, a sum over a count.
   - `output`: `datatype` is `decimal` or `integer`. Add the `unit` when the data or the person names it, such as `EUR`. A
     share stays a fraction, without a unit.
   - `timeframe_column` is the date the rule uses, also when it is in a joined table. Leave it out when there is none.
   - `dimensions`: the breakdown on the card, when there was one.
   - `examples` hold the rule's whole SQL. `provenance.source` says where the rule came from, in the words of its `came_from`.
   - When the data is a file, `dialect` is `sqlite`, and the description ends with the file: "Calculated on tickets.sqlite."
4. **Check it.** `TRIDENT sql .atlan-analytics/upload.json 2026-09-01 2026-10-01`, with the days the card covered, prints the query that this
   metric stands for. The second day is not included. Run it the way you ran the answer. It must give the number the person confirmed. If it
   doesn't, the metric is wrong, not the number: correct it and run it again. Never save one that differs. If you can't get it right, say so.
5. **Save.** Call `registry__create_artifact` with the kind `metric` and the item as `metadata`:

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
    "joins": [{"name": "s", "to": "OPERATIONS.PUBLIC.SITES", "sql": "LEFT JOIN OPERATIONS.PUBLIC.SITES s ON s.site_id = j.site_id", "cardinality": "many_to_one", "origin": "analytics-agent"}],
    "mandatory_filters": ["j.status = 'complete'"], "exclusions": ["cancelled jobs"],
    "dimensions": [{"name": "region", "kind": "categorical", "sql": "s.region", "datatype": "string", "required_join": "s"}],
    "provenance": {"source": "past queries", "proposed_by": "analytics-agent"},
    "examples": [{"source": "analytics-agent", "question": "What is our on-time delivery rate?", "sql": "SELECT ..."}]}}}
```

   A refusal names the field to correct: correct it and send it once more. A `conflict`, or a
   refused `definition.version`, means that the workspace already has a metric with this name: go back to step 2.
6. **A rule that has a `trident` id** is already there. Read it with `registry__get_artifact`, check the changed one as in step 4, then send
   it with `registry__append_artifact_version`, that `artifact_id` and its `etag` as `if_match`. Raise `version` by one.
7. **Remember it.** Run `ASK definitions shared <the metric's id> <the rule's name>`, so a later change updates the same metric.
8. **Say so** in two lines: the metric's name, the workspace, and who can use it now. No ids. First read it back with
   `registry__get_artifact` and `properties` `[]`: when `is_released` is `false`, that workspace releases by hand, so say that someone who
   manages it has to release the metric before their team's tools find it.

To give it to another workspace later, share it again from step 1.

## Share an answer

When the person asks to share, send or keep an answer for others. It saves this answer as it is now. To give people a number that
stays up to date, share its rule instead, and say so when that fits better.

1. Ask where, as in step 1 above.
2. Show the title and where it goes, in one line, and wait for a yes unless they already named both.
3. Call `extension__agent__publish_output`. The file is the whole answer in Markdown: the card's `text` in a code block, then the
   text of the answer, with its window, its rule and what it is based on. Leave out anything that looks like a password or a key.

```json
{"source_type": "local", "source_id": "analytics-agent/answers/on-time-delivery-rate-2026-09",
 "metadata": {"name": "on-time-delivery-rate-2026-09", "display_name": "On-time delivery rate, September 2026",
              "description": "71.4% of finished jobs were on time. Rule: within 7 days of the planned date.",
              "workspace_id": "workspace_..."},
 "file": {"path": "on-time-delivery-rate-2026-09.md", "content": "..."}}
```

   The same `source_id` again makes a new version of the same answer.
4. Say its title, the workspace and who can open it. With their company's name in Atlan's web address, from `org` in
   `.atlan/share.json` or an address they gave, add the link that `TRIDENT link <org> <output id> <workspace id> "<title>"` prints.
   Without it, say that they find it in Atlan by its title. Never guess it.
5. If a Slack or email tool is connected here, offer once to tell someone, and show the message before you send it.
6. Without a `.atlan/share.json`, offer once: "Shall I remember this workspace for next time? Paste the address of your Atlan page too,
   and I can add a link." On a yes, write it: `{"org": "acme", "workspace_id": "workspace_...", "workspace": "Operations"}`.

## Save many at once

For more than five rules, or a list of metrics the person has from another tool. The file goes straight to Trident.

1. Ask where, as in step 1 for one rule. Then list the metrics that workspace has: `registry__list_artifacts` with `kind` `metric`, the
   `workspace_id` and `limit` 500, and `select` `["items[].name", "items[].id"]`.
2. Write a short script that reads the kept rules, or the person's file, and writes `.atlan-analytics/upload.json`: `{"items": [...]}`,
   each one the `metadata` of the save above, all for one workspace, at most 100. Don't type the items out yourself.
3. Check them all with `TRIDENT sql <file>`, as in step 4 for one rule. For a list from another tool, compare with a number that the person
   trusts, or else only see that each one runs. Leave out what fails or differs, and say why. If you can't reach that data, say that the
   metrics aren't checked.
4. Show the names and the count, and wait for a yes. Name the ones the workspace already has, and leave them out unless the person wants
   to update them: that is step 6 for one rule.
5. `TRIDENT prepare <file> <workspace id>`, then call `registry__request_file_upload` with exactly the `request` it prints.
6. `TRIDENT send <upload> <token_upload_url>`, with the link as Trident returned it. It works once, for 15 minutes.
7. Call `registry__create_artifacts` with the kind `metric` and the `upload_key` as `items_upload_key`.
8. Each item has its own result. Say how many were saved, and name each one that wasn't with its reason. Correct and send only those.
   If the reply was lost, go through steps 5 to 7 again with the same file: it makes no copies. For a kept rule, run
   `ASK definitions shared` with its id. Then delete `upload.json`.

Without a shell or `curl`, call `registry__create_artifacts` with `items` instead, ten at a time.
