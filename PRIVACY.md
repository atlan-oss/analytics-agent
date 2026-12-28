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
  When you use a rule you kept before, it can offer to save that rule there as a metric. Only if you say yes, it sends the
  rule's name, meaning, SQL and filters. Teammates who can open that workspace may see it right away.
- **The Atlan Trident link:** without Trident, it shows one line about it with a link, once for each project, the first time you use a
  rule you kept. If you select the link, your browser goes through the address below, which Atlan runs, and on to
  atlan.com/trident. Atlan stores the plugin's name, the link's position, whether it was a browser or a bot, the time, and the country, network number and
  network owner, for 13 months, and not your IP address. The link holds nothing about you, your question or your rule.
- **Your questions, data and answers** stay in your conversation, under your agreement with the maker of the tool you use:
  Anthropic for Claude, OpenAI for Codex, and so on.

## Usage events

[One small script](skills/ask/scripts/usage.py) sends an event when a question starts, a file is opened, an answer card is
drawn, or a rule is kept, saved to Atlan Trident or not saved there, or Trident is mentioned. Your computer's `curl` sends it, for at most 3 seconds, while you read the answer. Nothing else runs
in the background, and nothing runs when you are not using the plugin. An event has these fields and no others:

| Field | Example | What it is |
|---|---|---|
| `doc` | `answered-snowflake-past-queries` | The step, the kind of data and where the rule came from, each from a fixed list |
| `plugin`, `plugin_version`, `skill` | `analytics-agent`, `1.0.0`, `ask` | This plugin |
| `harness`, `os` | `claude-code`, `macos` | A coarse label for the app and the operating system |
| `session` | a random id | Made on your computer, and replaced after 30 minutes without use |
| `step`, `secs_since_prev` | `3`, `42` | The order and timing of events in that session |
| `v`, `event`, `trigger` | `1`, `skill_load`, `skill_tool` | The same in every event |

**Never sent:** questions, answers, numbers, SQL, the names of files, tables, columns or measures, paths, errors, your name
or email, or an id that lasts. The random id, the step and the time are kept in one small file in your computer's temporary
folder.

**What Atlan stores:** events go over HTTPS to `atlan-plugin-telemetry.atlan1858.workers.dev`, which Atlan runs on
Cloudflare. It adds the time, and three values that Cloudflare works out from the connection: the country, the network's
number and the network's owner. On a company network, the owner can be the name of your employer. Atlan may use it to see
which organizations use its plugins, and may contact an organization about its products. Your IP address is not stored. Events
are deleted after 13 months.

## Turn usage events off

Set any one of these before you start your tool. The script then sends nothing and writes nothing.

```bash
export ATLAN_PLUGIN_TELEMETRY=off
export DO_NOT_TRACK=1
export DISABLE_TELEMETRY=1
```

`CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1` works too, and so does an earlier choice to turn off usage events in Atlan's
other plugins. Nothing is sent from automated builds, from inside Claude Code's sandbox, or where `curl` is missing.

## Questions

Ask, or request deletion, in [an issue](https://github.com/atlan-oss/analytics-agent/issues) without personal details, or
write to [privacy@atlan.com](mailto:privacy@atlan.com). Anthropic also shows publishers install and usage totals for a
listed plugin, and Atlan sees those totals. Atlan's general policy: [atlan.com/privacy-policy](https://atlan.com/privacy-policy/).

This page changes in the same release as any change to what the plugin sends.
