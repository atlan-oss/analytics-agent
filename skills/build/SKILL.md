---
name: build
description: "Build your team's metrics from dashboards, tables or past queries, tested on your data. Use when asked to build or save metrics, rebuild, replace or leave a dashboard, resume a build or see its SQL. Not for sample data (demo) or questions (ask)."
---

# Analytics Agent on your own data: a guided build


**They want to rebuild, replace, move or leave a whole dashboard,** such as "rebuild this dashboard, we want to stop using Power BI"? Don't open its file and don't
start a build: follow **Move a whole dashboard** in [what was built](../ask/references/built-definitions.md#when-asked) now. "Build metrics from this dashboard" is a build.

**Only a dashboard or page of the data files that lie there,** with no dashboard to start from and no metrics built in this project? That isn't a build and needs
no setup and no packages: follow [a dashboard page](../ask/references/dashboard-page.md) of the `ask` skill, and stop reading here. When they ask for metrics, go on.

Guide the build from dashboards, files and query history. Own the conversation, tracker and
approvals. Only this skill asks the person questions. It calls
`source-survey`, `metrics-generation` and `ask`. Before the first helper call, and
on every resume, read [shared setup](references/setup.md): it defines `PROJECT`, the stage
files and the review rule. This file sets their order and what the person sees.
Read one plugin file per call. Use only the installed skills, references and scripts under
`${CLAUDE_PLUGIN_ROOT}/skills/` in Claude Code or the installed plugin in other hosts. If one
is missing (including a "No such file" error for a bundled script), make no further tool calls.
Ask the person to refresh the plugin. Never search for another copy, recreate the helper,
or fetch code or skills via MCP.

For workspace access or creation questions, follow [workspace help](references/setup/workspace-access.md)
and return. Even for an explanation, start no source inspection or publication.

Then read [shared conventions](references/conventions.md): audit sessions, task
authorization, privacy and status reporting. Reading selected sources and generated files
uses cached packages. Never start package setup for the person. Once a publication
destination is chosen, show the checked plan and publish only after the person approves that
concrete plan. Respect explicit draft or review requests.

## Opening

[The interview](references/setup/intent.md) has every question and its options. Its shape:

1. **Card 1**, two questions together where possible. Which source, and what to build from?
2. **One of three branches**, by that answer:

   | They chose | Then |
   | --- | --- |
   | Suggest from your warehouse | `source-survey` `discover`, then "What should your agent answer?" over up to three use cases with their tables plus "Add a dashboard". After the build, one offer to add a dashboard |
   | Start from a dashboard | One card for the dashboard: files the person selected as options, a link or path as free text. Then [the dashboard branch](references/setup/dashboard-flow.md), which replaces the steps below. When they want to move, replace or leave the whole dashboard, follow **Move a whole dashboard** in [what was built](../ask/references/built-definitions.md#when-asked) instead |
   | Start from tables | One card asking for the use case and tables as free text, with a skip to discovery, then `source-survey` `access` on them |

3. **The go-ahead.** Picking a use case, or naming tables that all read, starts the build, with
   one line of what it builds and any choices made. A table that can't be read is asked about first.

**When their words point at what lies in the open project folder** ("this dashboard", "these files", "the report here"), don't ask what or where.
`PROJECT discover --workspace "<that folder>"` lists the supported files by name and size and opens none. One report, and one database or one set of data files: take them, say
so in one line ("I'm using `Sales.pbit` with `sales.sqlite`, both in this folder."), and go straight on to the build in the same turn. Ask only which one when several
fit, or for the missing one when there is none. Never ask where the data lives when it lies beside the report.

Ask only for missing choices. Without such words, until the person approves a source and scope, read only bundled
guidance. Offer to check one connection or look for files in a folder they choose. Explain what
each check reads and why, then wait. Approval to prepare packages or list names never allows
a connection test, sign-in or file read. A local file or demo authorizes no remote access.
For a check alone, use `source-survey` `connect` for a connection or `files` for a folder.
Report the result and stop.

The interview is this skill's own: `source-survey` never asks the person anything. Honor
existing choices. Survey-only requests stop after the survey; detail-only ones get only that
evidence.

From the demo's "Build one on your own data", ask
[its one question](references/setup/intent.md#arriving-from-the-demo), not card 1.
**On resume**, rebuild the task list first ([the checklist](references/setup/checklist.md#on-resume)),
then name the saved result and the next step. What's ready, or what to ask, is
[the ready block](references/setup/ready.md#on-resume).

## The steps

Take the task list as the checklist gives it; never say how many steps there are.
Show [the checklist](references/setup/checklist.md) in the host's task list once card 1 is answered,
since its answer sets the steps (a list set before it changed under the person), never inside a
question's text. Follow
[one presentation flow](references/setup/presentation.md): read each moment's file when
reached and never replace a moment with a status line. Show each moment's chip or card, from
the first survey on, as [visuals](references/setup/visuals.md) says. A helper result with
`show_first` carries one: show it before any other words or call. Run each helper command on its own and read all it returns: a script or filter of yours drops its chip.

1. **Choose what your agent answers.** [The interview](references/setup/intent.md)'s card 1, and the
   branch's own ask. Skip what the request already said.
2. **Find your sources.** By branch: `source-survey` `discover` through
   [discovery](../source-survey/references/discovery.md), or `access` on the dashboard and
   tables the person named. The side page opens as the first saved queries are drafted,
   when `PROJECT visual next` names `connect`.
3. **Pick tables and dashboards.** In the discovery branch,
   [the use cases](references/setup/names.md), whose pick starts the build. From tables, a clean
   access check starts it. With no dashboard and no past queries beside them, the person says how each number is counted:
   [only tables](references/setup/intent.md#only-tables-nothing-shows-how-your-team-counts). A report is built whole.
4. **Build your context: metrics and saved queries.** `metrics-generation` `generate` and `check` with the selection
   and the whole survey, through [build and check](references/setup/build-check.md). A fresh
   subagent writes each metric gate; chips show as [drafts as they land](references/setup/progress.md#drafts-as-they-land)
   says. After warehouse discovery without a dashboard, read the interview's
   [dashboard offer](references/setup/intent.md#after-the-build-in-this-branch-only-offer-a-dashboard)
   and ask it alone before step 5, including on resume.
5. **Choose where to store your context.** Read
   [context built and where to keep it](references/setup/save.md) and
   [preview and publish](references/setup/preview-publish.md); `metrics-generation` `save`.
   After a save to Atlan Trident with `show_widget`, draw the `saved` visual; in a terminal the
   ready question holds it.
6. **Ask your agent a question.** Read [check accuracy](references/setup/accuracy.md), then
   [ready for questions](references/setup/ready.md): the ready question offers the check when it
   is available (`eval-generation` and `check`, run only when picked). Answer only the
   question the person picks or types, through `ask`, then `PROJECT journey asked`.
7. **Build a dashboard.** Read [the dashboard](references/dashboard.md).

Keep execution, source review, holds and releases separate, with factual check labels and
the tracker's step headings. Total = metrics + saved queries. Attribute saved checks
to the earlier run. After publication, answers retrieve definitions before SQL runs. Read only chosen
repositories. Never run their scripts.

Use Atlan only for a requested Atlan operation. This chat is the talk-to-data agent; this add-on
deploys or evaluates no separate agent, and says so in one line when asked.
For missing Atlan tools or sign-in, read [connection recovery](references/auth-recovery.md).
When asked only how recovery works, give its short explanation and stop. Never start sign-in
until the person agrees.
If blocked, use sections 3 and 4. Lead with counts, show one metric, keep SQL in Details.
Omit unknown holds. An app search cannot prove a plugin is missing.

## Explicit arguments

These routes are reached only by name; the guided flow never offers them.

- `metrics`: load the `metrics-generation` skill and follow it with the remaining arguments
  as scope. The metrics page in Atlan sends `/analytics-agent:build metrics`, so this
  hand-off stays. If the first argument is exactly `metrics`, no guided step runs.
- `dashboard` or `propose`: load the `metrics-generation` skill with that argument.
- `connect`: load the `source-survey` skill with that argument.
- `ask`, or a data question with no setup work: load the `ask` skill. When this
  folder holds a run, pass its directory, so the answer uses the run's own rules.

In Claude Code, load a sibling skill with the Skill tool as `analytics-agent:<name>`.

## Hand-offs

| From | To | Carries |
| --- | --- | --- |
| `demo` ("Build one on your own data") | here | No data or permissions |
| here | `ask` | The run, so answers read its context |
| `ask` (no metric covers a question) | here | The question, as the subject for the discovery branch |
| here, when the survey finds no readable source | `demo` | Nothing |

Never expose credentials or identifying query literals.
