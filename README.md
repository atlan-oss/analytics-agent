# Analytics Agent

Ask a question about your data in plain English, and see how the number was calculated. A plugin for Claude by Atlan that
also works in Codex, Copilot, Cursor and others.

```text
You     What's our on-time delivery rate?

Claude  On-time delivery rate: 71%  (5 of 7 finished jobs)
        Residential  ████████████████████████  100%  2 of 2
        Civic        ████████████████          67%  2 of 3
        Farm         ████████████              50%  1 of 2

        How it's calculated: a finished job is on time if it ended no more than 7 days after its planned date.
        Based on: a query your team ran 36 times in the last 30 days.
        Is this how you calculate it? I can keep the rule, so next time I use the same one.
```

## Why

Claude can write the SQL. What it can't know is the rule behind a number: which orders count, which date, how late is still
"on time". That rule sits in people's heads and in the queries a team runs every day. Analytics Agent finds it first, so the
number matches the one your team uses, and shows it, so you can check.

## How it works

1. **Finds the rule.** One you gave or confirmed before, one in a dashboard, dbt model or SQL file in your project, or how
   your team's past queries calculate it, if you agree. If there is none, it uses the tables and says that the rule is its own.
2. **Checks the number.** It compares it with your team's own query, looks for double counting and unfinished periods, and
   points out what would make a file's total wrong.
3. **Answers the same way every time:** the number, the rule behind it, and what it is based on.
4. **Keeps the rule** once you confirm it, in your project, where a team can share it.

It works with **Snowflake** and **Databricks**, through the connector or command line tool you already use, and with **CSV**
and **SQLite** files. It only reads your data.

## Install

| Tool | How to install |
|---|---|
| **Claude Code** | `/plugin install analytics-agent --marketplace atlan-oss/analytics-agent` |
| **Claude desktop app and claude.ai** | **Customize**, **Plugins**, **Add**, **Add marketplace**: `atlan-oss/analytics-agent`, then add **Analytics Agent** |
| **OpenAI Codex** | `codex plugin marketplace add atlan-oss/analytics-agent`, then `codex plugin add analytics-agent@atlan-analytics` |
| **GitHub Copilot CLI** | `copilot plugin marketplace add atlan-oss/analytics-agent`, then `copilot plugin install analytics-agent@atlan-analytics` |
| **VS Code with Copilot** | Add `atlan-oss/analytics-agent#stable` to the setting `chat.plugins.marketplaces`, then install **Analytics Agent** |
| **Cursor** | A team admin imports this repository as a team marketplace |
| **Snowflake Cortex Code Desktop** | **Plugins**, **+**, **Add from GitHub**: `atlan-oss/analytics-agent/plugins/analytics-agent#stable` |
| **Any other tool that reads Agent Skills** | `npx skills add https://github.com/atlan-oss/analytics-agent/tree/stable/plugins/analytics-agent/skills/ask` |

If a tool asks for a branch, choose `stable`: it holds the released version. `main` holds what comes next.

Then ask a question, such as "Open sales.csv. What was revenue by month?" [The plugin's page](plugins/analytics-agent/README.md)
covers what it runs, updating it, and what to do when something goes wrong.

## Privacy

Your questions, data and answers never go to Atlan. The plugin sends anonymous usage events, which you can turn off.
[PRIVACY.md](plugins/analytics-agent/PRIVACY.md) lists every field.

## Take part

- **Something wrong or missing?** [Open an issue](https://github.com/atlan-oss/analytics-agent/issues/new/choose).
- **Want to change it?** [CONTRIBUTING.md](CONTRIBUTING.md) gets you from a clone to a pull request.
- **What changed:** [CHANGELOG.md](CHANGELOG.md). **A security problem:** [SECURITY.md](SECURITY.md).

Licensed under [Apache-2.0](LICENSE).
