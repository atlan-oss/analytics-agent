# Privacy in Analytics Agent

Unless you choose to use Atlan Trident, your questions, your data and your answers never go to Atlan. The plugin sends anonymous
usage events, so that we can see whether it works for people, and you can [turn them off](#turn-usage-events-off).

## Your data

- **Your files:** opened on your computer, read only. It looks in your project folder and beside your data for a
  dashboard, dbt or LookML model, SQL or notes file that may say how the number is calculated, and opens it.
- **What it keeps:** working copies, also of the tables inside a Power BI file that you ask about, and the rules you confirm, are kept with your project in a folder called
  `.atlan-analytics/`. When it offers to share a rule, it notes the day there, so that it doesn't offer again in that project. It also
  notes there if you said no for a rule, and which metric in Atlan Trident a rule belongs to.
  If you ask it to remember where you share things, it writes the workspace to `.atlan/share.json`.
  When you save many rules at once, a copy of them waits in your computer's temporary folder, where only you can open it, and is
  removed once it is sent. One that was never sent is removed the next time you save many rules, if it is over an hour old by then.
  In Claude Code all of this is on your computer, and you can delete it at any time. On
  claude.ai, Claude works in the cloud, so the folders are in that conversation's workspace unless you connected a folder of
  your own.
- **Your warehouse:** questions go from your AI tool to your warehouse through the connector or command line tool you already
  use, under your own sign-in. The plugin never asks for or stores a password, key or token.
- **Past queries:** when you point it at a folder or file, a script on your computer looks through the files and only counts
  the past queries it finds. Your AI tool sees their text only after you agree. It can then read when and how often they ran,
  and how many people ran them. To count people, your warehouse compares user names, and only the count comes back.
  The text comes as it was written, so it
  can hold a name or email that someone typed or a dashboard tool added.
- **Atlan Trident:** in Claude, the plugin brings a connection to Atlan Trident, at `api.atlan.com`. **Claude can contact that address each time it starts,** also when
  you never share anything and when the usage events are off. These are normal web requests: they carry your IP address, and the name and
  version of your Claude app. Once you signed in, they carry your sign-in too. They hold no prompt, file or result. To stop them in a project, type
  `/mcp` in Claude Code and disable `atlan-trident`. Nothing else happens until you ask to use Atlan Trident and sign in yourself.
  A search sends the name of what you want to measure, such as "on-time delivery rate", or the title of an answer you want to share, to
  your organization's Trident.
  When you choose to share a rule with your team, it sends that rule: its name and other names for it, its meaning, its SQL with the
  names of the tables and columns it uses, the kind of database, its unit and breakdowns, what it leaves out, and where it came from,
  such as "past queries". For a rule about a file, it also sends the file's name. It adds an example question made from the rule's name,
  such as "What is our on-time delivery rate?", not the one you asked. When you choose to share an answer, it sends that answer as you
  see it, with a title and a short description. It sends neither unless you ask for it or say yes, and teammates who can open that
  workspace may see it right away.
  If you choose a warehouse that your company connected in Trident, the queries for your questions go through Trident, and so do the
  rows that come back. Trident keeps a record of each visit that others in your organization may see, with a general purpose such as
  "Share a metric with the team". The record holds neither the queries nor the rows.
- **The Atlan Trident link:** when you want to share something and have no Trident account, it shows a link to request
  access. If you select it, your browser goes through the address below, which Atlan runs, and on to atlan.com/trident. Atlan stores the plugin's name, the link's position, whether it was a browser or a bot, the time, and the country, network number and
  network owner, for 13 months, and not your IP address. The link holds nothing about you, your question or your rule.
- **Your questions, data and answers** stay in your conversation, under your agreement with the maker of the tool you use:
  Anthropic for Claude, OpenAI for Codex, and so on. Only what you choose to send to Atlan Trident, as described above, goes there too.

## Guided builds

Setup shows the packages that a build needs, or a question about a DuckDB or Power BI file, where they come from and their size. With your
approval it downloads them to the tool cache from PyPI and the Analytics Agent release on
GitHub. If Python is needed and you agree, uv downloads Python 3.13 from GitHub.
After an update, an approved tool can fetch its pinned version from the same sources.
Package requests carry no questions, project paths or source data.

The build stores its checked metrics, saved queries and test questions in the project.
Its side page runs on this computer and serves the selected local run on loopback. It sends
build definitions and test questions to Atlan Trident only when you choose to save them there
and approve the checked plan. A definition holds its name and meaning, its formula and SQL, the names of tables, columns, the dashboard
and its charts, and the values that a rule or a breakdown names, such as "cancelled" or a region. It holds no rows of your data. For a batch upload, the same temporary file procedure
described above applies. The project keeps checked batches and save results so a later
conversation can resume the save.

When you agree to share a scored check, it sends the questions, recorded answers, the SQL your AI tool wrote, the scores
and the context and versions behind them to the Atlan Trident workspace you choose. Only you can see them in your
personal workspace. In a shared workspace, anyone with access can see them.

## Usage events

The shared hook counts when Analytics Agent skills or listed reference pages are loaded, including the guided skills.
Ask also counts when a question starts, a file is opened or can't be, an answer
card is drawn, a rule is kept, sharing one comes up, it is saved to Atlan Trident or found there, you decline to share it, or the
link to Trident is shown. A build, a demo or a check counts seven steps by name only: a build started, a demo started, metrics
were made, a dashboard was made, test questions were written, an agent was checked, and metrics were saved to Trident. It never sends how many, or
a score. In Cowork and in Claude Code's sandbox those seven aren't counted. Two small scripts do that:

- **[One of the plugin's own scripts](skills/ask/scripts/usage.py)** sends an event when a step is done. In Cowork and in Claude
  Code's sandbox a script often can't reach the internet, so there it only names the step and leaves the sending to the hook.
- **[A hook](hooks/scripts/track-telemetry.sh),** in Claude Code, Cowork and other apps that run plugin hooks, sends an event when
  the skill or one of its pages is loaded, and for the steps left to it. It runs in every session, also when you don't use this
  plugin: after Claude loads a skill, reads a file or runs a command, when you type a slash command, and when a session ends.
  The app hands it what was just read, run or typed. That stays on your computer: the hook only looks in it for this plugin's
  own skill, files and steps. When it finds none, it stops and sends nothing. It runs outside Claude Code's sandbox, so events
  are sent when the sandbox is on, too.

The names that can be sent, of this plugin, its skill, its pages and its steps, are all on [one list](hooks/usage-words.txt). The name
of a file that someone adds to the plugin isn't, so it is never sent.

Your computer's `curl` sends an event, for a few seconds at most, and nothing waits for it. It has these fields and no others:

| Field | Example | What it is |
|---|---|---|
| `doc` | `answered-snowflake-past-queries` | The step, the kind of data or file and where the rule came from. When the skill or a page is loaded, `skill` or the page's name |
| `plugin`, `plugin_version`, `skill` | `analytics-agent`, `1.0.0`, `ask` | This plugin |
| `harness`, `os` | `claude-code`, `macos` | A coarse label for the app and the operating system |
| `session` | a random id | Made on your computer. The hook makes a new one for each conversation, and in Claude Code the script uses it too. Otherwise the script makes its own, and replaces it after 30 minutes without use |
| `step`, `secs_since_prev` | `3`, `42` | The order and timing of events in that session |
| `v`, `event`, `trigger` | `1`, `skill_load`, `skill_tool` | The first two are the same in every event. The last says whether a tool, a page or a slash command caused it |

**Never in an event:** questions, answers or a number from them, SQL, the names of your files, tables, columns or measures, paths,
errors, your name or email, or an id that lasts. The random id, the step and the time are kept in a small file in your computer's
temporary folder.

**What Atlan stores:** events go over HTTPS to `atlan-plugin-telemetry.atlan1858.workers.dev`, which Atlan runs on
Cloudflare. It adds the time, and three values that Cloudflare works out from the connection: the country, the network's
number and the network's owner. On a company network, the owner can be the name of your employer. Atlan may use it to see
which organizations use its plugins, and may contact an organization about its products. Your IP address is not stored. Events
are deleted after 13 months.

## Turn usage events off

Make this empty file on your computer. It turns this plugin's usage events off in every app that runs there, and nothing is
sent or written. Atlan's other plugins look for it too, in the folder that `XDG_CONFIG_HOME` names when you set one.

```bash
mkdir -p ~/.config/atlan-plugin && touch ~/.config/atlan-plugin/telemetry-off
```

In PowerShell on Windows: `New-Item -Force ~/.config/atlan-plugin/telemetry-off`

Or set any one of these before you start your tool from a terminal, or under `env` in Claude Code's `~/.claude/settings.json`:

```bash
export ATLAN_PLUGIN_TELEMETRY=off
export DO_NOT_TRACK=1
export DISABLE_TELEMETRY=1
```

`CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1` works too. Nothing is sent where the variable `CI` is set, as most build systems do, or
where `curl` is missing.

## Questions

Ask, or request deletion, in [an issue](https://github.com/atlan-oss/analytics-agent/issues) without personal details, or
write to [privacy@atlan.com](mailto:privacy@atlan.com). Anthropic also shows publishers install and usage totals for a
listed plugin, and Atlan sees those totals. Atlan's general policy: [atlan.com/privacy-policy](https://atlan.com/privacy-policy/).

This page changes in the same release as any change to what the plugin sends.
