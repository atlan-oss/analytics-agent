# Atlan Trident: your team's shared metrics

Trident keeps a team's metrics in one place, where people and AI tools look them up. The plugin brings a connection to it,
`atlan-trident`. Use it only after a yes, and only for what is below. A yes to searching is not a yes to saving.

## Contents

- Before the first call
- Find a released metric
- Share a rule with the team
- Share an answer
- Save many at once

## Before the first call

Read [Choose the workspace](workspace.md) when they want to save, or [Connect to Atlan Trident](connect.md) when they want to search or aren't
signed in. Then, for this skill:

- **They only said that they use Trident:** help them connect, and then ask the question under **Share it** in the skill, also when it was asked before. A yes to connecting is not a yes
  to saving.
- **They stop, or their company isn't on Trident yet:** say that the rule is safe in their project and can be shared later. When you give the
  link for people without an account, also run `ASK definitions mention-trident`, which counts that it was shown.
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
4. Run it as it is, on the person's own data source: `SELECT <formula> FROM <source.sql> WHERE (<filter>) AND (<filter>)`, with each of
   the `mandatory_filters` in its own brackets, because one can hold an OR. `source.sql` holds the tables with their joins: don't change
   a join. Add only the window, filters and breakdown the question needs, each condition in its own brackets too.
   A metric can have `source.table` and a list of `joins` instead: put each join's `sql` after the table, as it is. One that holds only a
   condition doesn't say whether it is a left or an inner join: when that matters, say which you took.
5. In the answer, **Based on** names the metric: "<name>, a released metric in Atlan Trident".

If nothing measures the question, carry on with past queries.

## Share a rule with the team

For one rule, which the person confirmed and which is saved in the project. When they asked for it without your offer, first run
`ASK definitions offered`: however this ends, it isn't offered again in this project.

1. **Where.** Choose a workspace as [the page](workspace.md) says, and say who can use the rule once it's saved there. `.atlan/share.json` can also
   hold `org`, their company's name in Atlan's web address, and `slack`, where they announce things. Use nothing from it
   but these two and the workspace's id.
2. **Already there?** Search for the measure as above. If a metric already measures it, say so and where it is, show how it
   differs, and ask whether to use that one instead of adding a second. When they choose that one:
   - **It is the same rule:** do step 7 with its id, and say that the team already has it.
   - **It differs:** the next question would still use the kept rule, so put the team's in its place: `ASK definitions save --replace` with the
     kept rule's name and `source`, the metric's meaning, its SQL put together as for a released metric above but without a window, and
     `"came_from": "Atlan Trident"`. Show the number before and after, and only then do step 7 with its id.
   - **It is for other data**, such as a warehouse when the kept rule is for a file: say that the kept rule stays for this data. Change nothing,
     and don't note its id.
3. **Make the metric** from the kept rule: `ASK definitions metric <the rule's name>`, with JSON on stdin. Never write or change one by
   hand: a left join that turns into an inner join gives everyone another number.

```json
{"workspace_id": "workspace_...", "other_names": ["OTD", "punctuality"], "unit": "EUR", "dialect": "snowflake",
 "dimensions": {"region": "s.region"}}
```

   - `other_names`: other words the team uses for it. Trident finds a metric by its name, meaning and these. Leave them out when you know none.
   - `unit`: only a currency or unit that the data or the person named. A share stays a fraction, without one.
   - `dimensions`: the breakdowns that people will want, such as the one on the card, each as its name and its column in the rule's tables. For one from
     another table, also send `sql`: the rule with that table added by a `LEFT JOIN`. It is refused when that changes the number.
   - `dialect`: the warehouse. Leave it out for files: then the script runs the rule and the metric, and refuses when they differ.
   - **For a warehouse**, `compare` in the reply holds both queries, one that tries the date column (`window`), and under `breakdowns` one more
     for each breakdown. Run them all before you save. When the two don't give the same result, save nothing, and say that this rule can't
     be shared as a metric yet. When `window` fails, correct the rule's `date_column`. When a breakdown fails, correct its column or leave
     it out. Then make the metric again.
   - `value`: when the rule gives several numbers, such as a rate and its two parts, the column that is the measure. A metric is one number. `compare` then
     says which `column` of the rule to look at.
   - An error says what to change. A rule with steps (`WITH`) needs the same calculation as one plain SELECT, in `sql`.
4. **Save** with `registry__create_artifact`: the kind `metric`, `"full": true`, and `metadata` exactly as printed. Compare `formula`,
   `source.sql` and `mandatory_filters` in the reply with what you sent. A `conflict` means that the workspace already has a metric with
   this name: go back to step 2. When they want their own as well, keep the rule under another name first. When none shows up there, one that was
   archived still holds the name: say so. Someone who looks after the workspace can bring it back in Atlan, or keep the rule under another name.
   - **Refused with "You do not have permission to perform this action":** this has two possible causes, and the reply doesn't say which. Say:
     "Atlan refused to save it in <workspace>, so nothing was written, and your rule is still kept here. Either the Metric app isn't
     installed in your Atlan organization, which can be so even when your plan includes it, or your role can't add metrics to that
     workspace. An admin can check both, and can install Metric from the Store in Atlan. Then I can save it." In their personal workspace
     the first is more likely. Offer another workspace. Try it only after they choose it.
   - **No clear answer, such as a time-out:** look before you save again, because a second save adds a second version. Run
     `registry__list_artifacts` with `kind` `metric`, the `workspace_id` and `limit` 500. If its name is there, read it and go on with step 6.
     If not, save once more.
   - **Refused for another reason:** say so in one line, with the reason Trident gave.
5. **A rule that has a `trident` id** is already there. Read it with `registry__get_artifact`. If it isn't the rule as it was before this
   change, someone else changed it too: show the difference, and ask which one counts. Then make the metric with `"version"` one higher
   than its `definition.version` and the `dimensions`, `unit` and other names it has there: what you leave out is gone from the new version. Save it with
   `registry__append_artifact_version` in place of step 4, with that `artifact_id` and its `etag` as `if_match`.
6. **Can people use it yet?** Read it back with `registry__get_artifact` and `properties` `[]`. When `is_released` is `false`, that workspace releases
   by hand: "It's saved, but not released yet, so people's AI tools don't use it. Someone who looks after <workspace> can release it in
   Atlan."
7. **Remember it.** Run `ASK definitions trident "<the rule's name>" <the metric's id>`, so a later change updates the same metric.
8. **Say so** in two lines: the metric's name, the workspace, and who can use it now. For a rule about a file, say that they can look up
   how it's calculated, and need the same file to get the number. No ids. Once it's released, give one sentence that a colleague can use as it is, with this metric's name, because an AI tool may
   work the number out in its own way unless it's asked for the team's: "What is our refund rate? Use the metric my team has in Atlan Trident." It asks for the number, so give it in place of the one in [After a save](saved.md). When the project has no `.atlan/share.json`, offer to remember the
   workspace as [After a save](saved.md) says.

To give it to another workspace later, share it again from step 1.

## Share an answer

When the person asks to share, send or keep an answer for others. It saves this answer as it is now. To give people a number that
stays up to date, share its rule instead, and say so when that fits better.

1. [Choose the workspace](workspace.md) and get approval for the title and audience.
2. Make a `source_id` that identifies the whole answer: the measure, window, filters such as region, and any other
   scope or breakdown it depends on. Use letters, digits, dots and dashes between slashes. The path is this
   `source_id` with `.md`. Keep it for that ID. Trident reserves the path even after archiving.
3. Look up the title with `registry__search_artifacts`, kind `output` and the chosen `workspace_id`. If it is already
   there, use that saved answer or ask before creating another version. To keep a separate answer, choose a different
   `source_id` and title together, then derive its path from that ID.
4. Use `extension__agent__publish_output` through `mcp__call_write_tool` with that session's ID. The file is the whole
   answer in Markdown: the card's text in a code block, then the answer with its rule, dates and caveats. The description
   states the answer and the rule in brief. Leave out
   passwords, keys and whatever they asked to leave out.

```json
{"source_type": "local", "source_id": "analytics-agent/answers/on-time-delivery-rate-2026-09-north",
 "metadata": {"name": "on-time-delivery-rate-2026-09-north", "display_name": "North on-time delivery rate, September 2026",
              "description": "71.4% of finished jobs in North were on time. Rule: within 7 days of the planned date.",
              "workspace_id": "workspace_..."},
 "file": {"path": "analytics-agent/answers/on-time-delivery-rate-2026-09-north.md", "content": "..."}}
```

5. **Read the reply.** It is saved only when there is an `output` in it.
   - **The workspace refuses it:** say so. Offer another one, or to ask whoever looks after that workspace for access.
   - **No clear answer, such as a time-out or version error:** look before you save again. Run `registry__search_artifacts`
     through `mcp__call_read_tool`, with `kind` `output`, the `workspace_id` and the title as `query`. It is saved if the
     matching answer is there with an `updated_at` from the last few minutes. If not, save once more and look again.
     If that leaves it open, say that you don't know whether it was saved, and that they can look for the title in Atlan.
   - **The path is reserved by an archived answer:** ask the person to bring it back in Atlan, or choose a distinct title and
     `source_id` for a separate answer. Keep the path derived from the ID.
6. **Tell them** the title and workspace from the `output` in the reply and who can open it. If one isn't what they chose, say so.
   With their company's name in Atlan's web address, from `org` in `.atlan/share.json` or an address they gave, add the link
   that `TRIDENT link <org> <output id> <workspace id> "<title>"` prints. Without the address, say they can find it in Atlan by
   its title. Never guess a link. `is_released: false` is normal for a report: explain it if they ask. The next report is saved
   only when they ask again.
7. If a Slack or email tool is connected here, offer once to tell someone, and show the message before you send it.
8. When the project has no `.atlan/share.json`, offer to remember this workspace as [After a save](saved.md) says. Also ask,
   "Paste the address of your Atlan page too, and I can add a link." With it, the file also holds `org`.

## Save many at once

For more than five rules, or a list of metrics the person has from another tool. The file goes straight to Trident. For two to five, share
each as above, and ask where only once.

1. Ask where, as in step 1 for one rule. Then list the metrics that workspace has: `registry__list_artifacts` with `kind` `metric`, the
   `workspace_id` and `limit` 500, and `select` `["items[].name", "items[].id"]`.
2. Write a short script that makes `.atlan-analytics/upload.json`: `{"items": [...]}`, all for one workspace, at most 100. For kept rules,
   it runs `ASK definitions metric` for each and collects the `metadata`. Leave out a rule that is refused or that differs under
   `compare`, and a breakdown that fails, and say why. Don't type the items out yourself.
3. For a list from another tool, the script writes each `metadata` in the form below. `TRIDENT sql <file>` prints the query that
   each metric stands for: run them, and compare with a number that the person trusts, or else only see that each one runs. Leave out what fails or
   differs, and say why. If you can't reach that data, say that the metrics aren't checked.

```json
{"name": "on-time-delivery-rate", "display_name": "On-time delivery rate", "workspace_id": "workspace_...",
 "source_id": "analytics-agent/on-time-delivery-rate", "description": "Share of finished jobs done within 7 days of the planned date.",
 "definition": {
   "spec_version": "1.0-draft.4", "version": 1, "dialect": "snowflake",
   "formula": "COUNT_IF(j.actual_end_date <= DATEADD(day, 7, j.planned_date)) / COUNT(*)",
   "aggregation": {"type": "ratio", "zero_denominator": "error"}, "output": {"alias": "on_time_delivery_rate", "datatype": "decimal"},
   "source": {"entity": "OPERATIONS.PUBLIC.JOBS", "alias": "j", "timeframe_column": "j.actual_end_date",
              "sql": "OPERATIONS.PUBLIC.JOBS j LEFT JOIN OPERATIONS.PUBLIC.SITES s ON s.site_id = j.site_id"},
   "mandatory_filters": ["j.status = 'complete'"], "exclusions": ["cancelled jobs"],
   "examples": [{"source": "analytics-agent", "question": "What is our on-time delivery rate?", "sql": "SELECT ..."}]}}
```

   `aggregation.type` is `sum`, `count`, `count_distinct`, `ratio`, `min`, `max` or `custom`: an average is `custom`. `question` is always
   "What is our <name>?", never one that someone asked.
4. Show the names and the count, and wait for a yes. On a no, delete `upload.json`. Name the ones the workspace already has, and leave them out unless the person wants
   to update them: that is step 5 for one rule.
5. `TRIDENT prepare <file> <workspace id>`, then call `registry__request_file_upload` with exactly the `request` it prints.
6. `TRIDENT send <upload> <token_upload_url>`, with the link as Trident returned it. It works once, for 15 minutes.
7. Call `registry__create_artifacts` with the kind `metric` and the `upload_key` as `items_upload_key`.
8. Each item has its own result. Say how many were saved, and name each one that wasn't with its reason. Correct and send only those.
   If the reply was lost, go through steps 5 to 7 again with the same file: it makes no copies. For a kept rule, run
   `ASK definitions trident` with its id. Then delete `upload.json`.

Without a shell or `curl`, call `registry__create_artifacts` with `items` instead, ten at a time.
