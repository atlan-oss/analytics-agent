# Analytics Agent

Ask a question about your data in plain English. You get a card with the number, then how it was calculated and what it is
based on, so you can check it. Made by Atlan.

The hard part of a data question is not the SQL. It is the rule behind the number: which orders count, which date,
which customers to leave out. Analytics Agent looks for how your team already calculates it before writing anything new.

## Install

In a Claude Code terminal:

```text
/plugin install analytics-agent --marketplace atlan-oss/analytics-agent
```

In the Claude desktop app or claude.ai: **Customize**, **Plugins**, **Add**, **Add marketplace**,
`atlan-oss/analytics-agent`, then add **Analytics Agent**.

For Codex, Copilot, Cursor and others, see [the repository](https://github.com/atlan-oss/analytics-agent#install).

To open files in Claude Code you need Python 3.9 or later. Macs with developer tools and most Linux computers have it. On
Windows, install it from [python.org](https://www.python.org/downloads/). Warehouse questions work without it.

## Try it

- "Open sales.csv. What was revenue by month?"
- "Which region grew fastest in this folder of CSV files?"
- "In our Snowflake warehouse, how many active customers did we have last month?"

You can also type `/analytics-agent:ask`.

## Where answers come from

| Your data | How it finds the rule |
|---|---|
| **CSV and SQLite files** | The columns and values in your files, and any rule you have confirmed |
| **Snowflake and Databricks**, through a connector or command line tool you already use | The queries your team already runs, if you say yes and your role can read them, then the tables |
| **Atlan Trident**, if you have already connected it | Your team's released metrics first, if you say yes |

When you confirm how a number is calculated, it can keep that rule and use it next time. The rules are saved in your
project, in `.atlan-analytics/`, where a team can commit them. On claude.ai they last as long as the conversation, unless
you connected a folder, so use Claude Code for rules you want to keep.

## What it runs, reads and changes

| | |
|---|---|
| Runs | Small Python scripts that come with the plugin: one reads your files, one draws the answer card, one counts anonymous usage. They need Python 3.9 or later and install nothing. `curl` sends that count. Nothing else runs in the background |
| Reads | The files you name, a dashboard, dbt or LookML model, SQL or notes file in your project that may say how the number is calculated, and the warehouse you choose. Past queries only after you agree: their text, how often they ran and by how many people. It doesn't look up who, though the text can contain names |
| Changes | Nothing in your data. It writes working copies and your confirmed rules to `.atlan-analytics/` in your project |
| Sends | Anonymous usage events to Atlan, such as "answered a question from past queries". Never your questions, data or answers. [PRIVACY.md](PRIVACY.md) lists every field and how to turn it off |

It only sends SELECT statements to your warehouse. Your connector may be able to do more, so use a read-only role if you
want that enforced.

## Update or remove it

Installed from Claude's plugin directory, it updates by itself. Added from GitHub, it does not, unless you turn on
auto-update for the `atlan-analytics` marketplace under `/plugin`, **Marketplaces**. To update by hand:

```text
claude plugin marketplace update atlan-analytics
claude plugin update analytics-agent@atlan-analytics
```

To remove it, run `claude plugin uninstall analytics-agent@atlan-analytics`. Your confirmed rules stay in your project, in
`.atlan-analytics/`, until you delete that folder.

## When it goes wrong

| What you see | What to do |
|---|---|
| The number looks wrong | Say what is wrong with the rule. It recalculates and can keep the corrected rule |
| It can't read past queries | Your role may not have access. It carries on from the tables and says so |
| It can't find your warehouse | Add your warehouse's connector to Claude, or sign in to its command line tool, then ask again |
| "python3 not found" | Install Python 3.9 or later to open files and see the card. Warehouse questions work without it, in text |

## Help

Questions and problems: [issues](https://github.com/atlan-oss/analytics-agent/issues). Security:
[Atlan's responsible disclosure program](https://atlan.com/responsible-disclosure-program/). Licensed under
[Apache-2.0](LICENSE).
