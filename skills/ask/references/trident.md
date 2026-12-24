# Atlan Trident: your team's shared metrics

Trident keeps a team's metrics in one place, where people and AI tools look them up. The plugin brings a connection to it,
`atlan-trident`. Use it only after a yes, and only for what is below. Everything runs under the person's own sign-in.

## Contents

- Sign in
- Find a released metric
- Share a rule with the team
- Share an answer
- Save many at once

## Sign in

The person is signed in when a tool whose name ends in `registry__list_workspaces` can be called here. It may belong to
`atlan-trident` or to another Atlan Trident connection they already have: use whichever works, and go by the end of a tool's
name, since the start differs in each app.

Not signed in: help them once, then carry on with what they asked. Take the first of these that fits:

- **`atlan-trident` offers an `authenticate` tool:** call it, and give them the link it returns.
- **Claude Code or the Claude desktop app's Code tab, with a shell:** ask "Shall I open Atlan's sign-in page in your browser?" On a yes,
  run `python3 "<this skill's folder>/scripts/trident.py" signin <server>` in the background, where `<server>` is the full name in
  the list of servers that need sign-in, such as `plugin:analytics-agent:atlan-trident`. Don't run `claude mcp login` yourself: from
  an AI tool's shell it fails, and can sign them out. The page opens by itself, and the command ends when they have signed in. Then
  search for the tools by the server's name, or reconnect it if the app has a tool for that. Try `registry__list_workspaces`, and
  carry on without waiting for a word from them. If the command fails, or the tools still don't show, use the next line.
- **Claude Code or the Code tab, without one:** "Type `/mcp`, choose **atlan-trident** and sign in in your browser. Then come back
  here and say done."
- **Claude chat and Cowork:** "Open this plugin's page, and under **Connectors** connect **atlan-trident**. Then say done." On a
  Team or Enterprise plan, an Owner adds it first.
- **Codex:** "Run `codex mcp login atlan-trident` in a terminal, then start Codex again."
- **Another tool:** its page for MCP servers.

If they stop, or the sign-in page says their company isn't on Trident yet, say that the rule is safe in their project and can be
shared later. Don't ask again in this conversation.

**Calls:** make the first one through `mcp__call_read_tool`, with the tool's name, its `arguments` and an `objective`, or with
`mcp__search_tools`. Send the `session_id` it returns, and a `rationale`, with every call after it. Other people at their company can
read both texts, so write only "Use a shared metric", "Share a metric with the team", "Share an answer with the team" or "Use our
warehouse", never the question, a number or SQL. A tool below that isn't listed here
runs through `mcp__call_read_tool` or, when it writes, `mcp__call_write_tool`. `TRIDENT` below is
`python3 "<this skill's folder>/scripts/trident.py"`.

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
   Otherwise, ask which workspace, by display name. Call `registry__list_workspaces` with `kind` `default` and `limit` 500, and `select`
   `["personal_workspace_id", "items[].id", "items[].display_name", "items[].can_manage", "items[].visibility"]` beside the arguments.
   Offer up to three where `can_manage` is true, and the personal one. If they manage none, or none fits, ask what their team's
   workspace is called and find it in the list. Say who can use it once it's saved: "anyone at your company who
   opens that workspace" when its `visibility` is `public`, "its members" when it isn't, and "only you" for the personal one. If they
   wanted their team to have it and choose the personal one, say that the team won't see it there.
2. **Already there?** Search for the measure as above. If a metric already measures it, say so and where it is, show how it
   differs, and ask whether to use that one instead of adding a second.
3. **Save.** Call `registry__create_artifact` with the kind `metric`. Take every value from the kept rule. Its whole SQL goes in
   `examples`. `aggregation.type` is `sum`, `count`, `count_distinct`, `ratio`, `min`, `max` or `custom`: an average is a `ratio`, a sum over
   a count. `output.datatype` is `decimal` or `integer`. `timeframe_column` is the date the rule uses, also when it is in a joined table:
   leave it out when there is none. When the data is a file, `dialect` is `sqlite`, and the description ends with the file it belongs
   to: "Calculated on tickets.sqlite."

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

   Leave `joins` out when the SQL has none. A refusal names the field to correct: correct it and send it once more. A `conflict`, or a
   refused `definition.version`, means that the workspace already has a metric with this name: go back to step 2.
4. **A rule that has a `trident` id** is already there. Read it with `registry__get_artifact`, then send the changed definition with
   `registry__append_artifact_version`, that `artifact_id` and its `etag` as `if_match`. Raise `version` by one.
5. **Remember it.** Run `ASK definitions shared <the metric's id> <the rule's name>`, so a later change updates the same metric.
6. **Say so** in two lines: the metric's name, the workspace, and who can use it now. No ids.

To give it to another workspace later, share it again from step 1. If a call is refused because of access, say which workspace
refused and offer another. Never save anywhere they didn't choose.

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
3. For a list from another tool, run each formula once on the data in use, with its filter. Leave out what fails, and say why. If you can't
   reach that data, say that the formulas aren't checked.
4. Show the names and the count, and wait for a yes. Name the ones the workspace already has, and leave them out unless the person wants
   to update them: that is step 4 for one rule.
5. `TRIDENT prepare <file> <workspace id>`, then call `registry__request_file_upload` with exactly the `request` it prints.
6. `TRIDENT send <upload> <token_upload_url>`, with the link as Trident returned it. It works once, for 15 minutes.
7. Call `registry__create_artifacts` with the kind `metric` and the `upload_key` as `items_upload_key`.
8. Each item has its own result. Say how many were saved, and name each one that wasn't with its reason. Correct and send only those.
   If the reply was lost, go through steps 5 to 7 again with the same file: it makes no copies. For a kept rule, run
   `ASK definitions shared` with its id. Then delete `upload.json`.

Without a shell or `curl`, call `registry__create_artifacts` with `items` instead, ten at a time.
