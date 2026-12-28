# Save a rule to Atlan Trident

Only after the person said yes to saving this one rule. A yes to searching Trident is not a yes to saving. Use the
tools that are already connected: never add a connection, sign in, or ask for a key.

1. **Look first.** Search `extension__metric__search_metrics` for the measure. If a metric already calculates it, don't make
   a second one: name it, say where the two rules differ, and go to step 5 only if they are the same.
2. **Pick the workspace** with `registry__list_workspaces`. Take the one the person named, or the one that holds
   the team's other metrics. When neither is clear, ask which one, by name. A personal workspace is not seen by the team.
3. **Create it** with `registry__create_artifact`, once with `dry_run: true`, then without. When Trident lists
   `mcp__call_write_tool`, call it through that. Send the rule as the person confirmed it, with only SQL that ran here, and nothing else: no
   result, no row, no value from the data beyond the rule's own filters, no question, path or name of a person.

```json
{"kind": "metric", "metadata": {"name": "on-time-delivery-rate", "display_name": "On-time delivery rate",
 "description": "Share of finished jobs done within 7 days of the planned date.", "workspace_id": "workspace_...",
 "definition": {"spec_version": "1.0-draft.4", "version": 1, "dialect": "snowflake",
  "formula": "1.0 * SUM(on_time) / COUNT(*)", "aggregation": {"type": "ratio", "zero_denominator": "null"},
  "output": {"alias": "on_time_delivery_rate", "datatype": "number"},
  "source": {"entity": "OPERATIONS.PUBLIC.JOBS", "alias": "jobs", "sql": "SELECT ..."},
  "filters": ["status = 'complete'"], "exclusions": ["cancelled"],
  "provenance": {"source": "analytics-agent", "proposed_by": "a person, in their project"}}}}
```

   `source` takes `table` or `sql`, never both: `sql` when the rule joins or prepares rows first. Read the
   kind's current fields with `registry__get_kind_schema` when it refuses these.
4. **If it is refused**, say so in one line, with the reason Trident gave. The rule is still kept in the project. Don't try
   another way in, and don't run step 5.
5. **Note it** with `ASK definitions trident "<name>" <the metric's id>`, so nobody is asked again. Then say in one line
   that it is saved, under which name and in which workspace.
