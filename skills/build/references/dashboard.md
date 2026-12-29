# Build a dashboard

The last step of both guided flows, and a follow-up to any answer here. Reached from the
demo's next-action choice, the own-data follow-up in
[ready for questions](setup/ready.md), or a request after an
answer. For a demo, take the file name from `dashboard_file` in the facts file the toolkit's
`job state` names (`facts`). For own data, name it after the
business focus, such as `<focus>-dashboard.html`.

Record `PROJECT journey dashboard --answer built` once a dashboard is built, or `--answer declined`
when the person picks "I'm done" without one; nothing else ticks this step, and the closing
message names the dashboard only after `built`. Both moments follow
[text before a native question](conventions.md#text-before-a-native-question-is-lost).

## Build the dashboard

A request for a dashboard is the go-ahead: build it in this turn, with no layout to approve
and no questions first. Only when the person asks to see a plan before anything is built,
give the layout in words and stop. Keep it real and small:

- `PROJECT dashboard-page -` builds it: a tile for each of the context's metrics with what it counts, each the metric's own statement
  run by the command, and its charts. When the context came from a dashboard, **all of that dashboard's charts are on the page by themselves.** Send the request on
  stdin (a heredoc): `{"title": "<firm's> <focus>", "file": "<name above>", "breakdowns": [{"metric": "<metric>", "by": "<one of its dimensions>",
  "order": "asc"|"desc", "title": "<what it shows>"}], "links": {"<metric>": "<its page in Atlan Trident>"}}`. Leave `breakdowns` out when the dashboard's own charts
  are enough. Name every breakdown that the person asked for or that their questions so far say matters, and without a dashboard at least one: by a name rather than its number
  where the metric has both (a refusal lists the dimensions a metric has). A title says what the bars are: gross is not "net". Links: only pages the ask route has resolved.
- The command writes the page into the working folder, self-contained and readable in light
  and dark, and keeps every query's rows in the run. Write no script, data file or page of your
  own for it, anywhere, and type no number in: what the page shows is what the command ran. A
  metric in `failed` is drawn as not available; name it and why in one line. Do the same for each chart in `not_drawn`: the person
  knows it from their dashboard and would look for it.
- In Claude, where the `Artifact` tool is available, send the request without `file`, run the
  tool's quickstart with intent `other` and fill the Dashboard type it names with the tiles and
  charts the command returns, each number as its `shown` and with what it counts; where it names none, publish the
  page the command writes with that tool.
- On a warehouse the command returns `run_on_warehouse` with its statements: run each once with
  the recorded read-only tool, then send the same request again with their rows as `results`.
- Do not publish it anywhere. Then say where it is in one line: "[Open your dashboard](<the
  command's url>) in your browser. It's in this folder." for a file, as a link, never its path written
  out, or "Your dashboard is the page beside this chat." for a Claude dashboard, and one line
  on what it shows ("Gross margin for the latest quarter, by job type, with every quarter in a
  table below.").
- **What comes after.** In own-data setup the dashboard is the last step: record `PROJECT
  journey dashboard --answer built`, then end with [the closing message](setup/ready.md)
  (`PROJECT question close`), printed as it is, as the last thing in the reply. In a demo,
  end on the demo's "What would you like to do next?" question instead, as
  [the demo](../../demo/SKILL.md) says. Outside a guided flow, end on the two lines
  above. Nothing else in that reply: no headings, no list of what the page can do, no "before
  you share it" notes. A caveat the person must know goes in the closing message's "Good to
  know", once. Outside the demo, no native question in that turn.
