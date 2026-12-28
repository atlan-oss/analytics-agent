# Privacy in Analytics Agent

Your questions, your data and your answers never go to Atlan. The plugin sends anonymous usage events, so that we can see
whether it works for people, and you can [turn them off](#turn-usage-events-off).

## Your data

- **Your files:** opened on your computer, read only. It looks in your project folder and beside your data for a
  dashboard, dbt or LookML model, SQL or notes file that may say how the number is calculated, and opens it.
- **What it keeps:** working copies, and the rules you confirm, are kept with your project in a folder called
  `.atlan-analytics/`. In Claude Code that is on your computer, and you can delete it at any time. On
  claude.ai, Claude works in the cloud, so the folder is in that conversation's workspace unless you connected a folder of
  your own.
- **Your warehouse:** questions go from your AI tool to your warehouse through the connector or command line tool you already
  use, under your own sign-in. The plugin never asks for or stores a password, key or token.
- **Past queries:** read only after you agree. It reads the query text, when and how often it ran, and how many people ran it. To
  count people, your warehouse compares user names, and only the count comes back. The text comes as it was written, so it
  can hold a name or email that someone typed or a dashboard tool added.
- **Atlan Trident, only if you connected it and agree:** the search sends the name of what you want to measure, such as
  "on-time delivery rate", to your organization's Trident under your own sign-in. It never sends your data or the answer.
- **Your questions, data and answers** stay in your conversation, under your agreement with the maker of the tool you use:
  Anthropic for Claude, OpenAI for Codex, and so on.

## Usage events

An event is sent when the skill or one of its pages is loaded, a question starts, a file is opened or can't be, an answer
card is drawn, or a rule is kept. Two small scripts do that:

- **[One of the plugin's own scripts](skills/ask/scripts/usage.py)** sends an event when a step is done. In Cowork and in Claude
  Code's sandbox a script often can't reach the internet, so there it only names the step and leaves the sending to the hook.
- **[A hook](hooks/scripts/track-telemetry.sh),** in Claude Code, Cowork and other apps that run plugin hooks, sends an event when
  the skill or one of its pages is loaded, and for the steps left to it. It runs in every session, also when you don't use this
  plugin: after Claude loads a skill, reads a file or runs a command, when you type a slash command, and when a session ends.
  The app hands it what was just read, run or typed. That stays on your computer: the hook only looks in it for this plugin's
  own file names, and for a step from [a fixed list](hooks/usage-steps.txt). When it finds none, it stops and sends nothing. It runs
  outside Claude Code's sandbox, so events are sent when the sandbox is on, too.

Your computer's `curl` sends it, for a few seconds at most, and nothing waits for it. An event has these fields and no others:

| Field | Example | What it is |
|---|---|---|
| `doc` | `answered-snowflake-past-queries` | The step, the kind of data or file and where the rule came from, each from a fixed list, or the name of the plugin's page |
| `plugin`, `plugin_version`, `skill` | `analytics-agent`, `1.0.0`, `ask` | This plugin |
| `harness`, `os` | `claude-code`, `macos` | A coarse label for the app and the operating system |
| `session` | a random id | Made on your computer, and replaced after 30 minutes without use |
| `step`, `secs_since_prev` | `3`, `42` | The order and timing of events in that session |
| `v`, `event`, `trigger` | `1`, `skill_load`, `skill_tool` | The first two are the same in every event. The last says whether a tool, a page or a slash command caused it |

**Never sent:** questions, answers, numbers, SQL, the names of files, tables, columns or measures, paths, errors, your name
or email, or an id that lasts. The random id, the step and the time are kept in one small file in your computer's temporary
folder.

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

`CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1` works too. Nothing is sent from automated builds or where `curl` is missing.

## Questions

Ask, or request deletion, in [an issue](https://github.com/atlan-oss/analytics-agent/issues) without personal details, or
write to [privacy@atlan.com](mailto:privacy@atlan.com). Anthropic also shows publishers install and usage totals for a
listed plugin, and Atlan sees those totals. Atlan's general policy: [atlan.com/privacy-policy](https://atlan.com/privacy-policy/).

This page changes in the same release as any change to what the plugin sends.
