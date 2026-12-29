# Analytics Agent

Ask questions about your data in plain English, and see how each number is calculated. Build a dashboard, or your team's
metrics and KPIs from the dashboards and queries you already have, and test how well your agent answers. A plugin by Atlan for
the AI tool you already use: Claude, Codex, GitHub Copilot, Cursor, Snowflake Cortex Code and others.

```text
You    What's our on-time delivery rate?

Agent  On-time delivery rate: 71.4%  (5 of 7 finished jobs)
       Residential  ████████████████████████  100.0%  2 of 2
       Civic        ████████████████          66.7%  2 of 3
       Farm         ████████████              50.0%  1 of 2

       How it's calculated: a finished job is on time if it ended no more than 7 days after its planned date.
       Based on: a query your team ran 36 times in the last 30 days.
       Is this how you calculate it? I can keep the rule, so next time I use the same one.
```

## What you can do

| | |
|---|---|
| **Ask** `/analytics-agent:ask` | Get a number, how it's calculated and what it's based on |
| **Build** `/analytics-agent:build` | Make your team's metrics from a dashboard, your tables or past queries. Each metric is tested on your data before it answers a question or is shared |
| **Check** `/analytics-agent:check` | Score your agent on questions with known answers, and see the reason for each wrong one |
| **Try the demo** `/analytics-agent:demo` | Go the whole way with sample data. It needs nothing of yours |

The commands are for Claude Code. Everywhere you can say it in your own words: "build metrics from this dashboard", "how accurate is
my agent?"

## Why

Your AI tool can write the SQL. What it can't know is the rule behind a number: which orders count, which date, how late is
still "on time". That rule sits in people's heads, in dashboards, and in the queries a team runs every day. Analytics Agent
finds it first, so the number matches the one your team uses, and shows it, so you can check.

## How it works

1. **Finds the rule.** One you gave or confirmed before, one in a dashboard, model or SQL file in your project, or how your
   team's past queries calculate it, if you agree. If there is none, it uses the tables and says that the rule is its own.
2. **Checks the number.** It compares it with your team's own query, looks for double counting and unfinished periods, and
   points out what would make a file's total wrong.
3. **Answers the same way every time:** the number, the rule behind it, and what it is based on.
4. **Keeps the rule** once you confirm it, in your project. If you want, it also saves it to Atlan Trident, where your whole team
   can find it.

## Build your team's metrics

1. **Name a source:** a Power BI or Tableau file, a folder, your tables or, if you agree, your team's past queries.
2. **It writes the metrics and tests each one on your data.** A metric from a dashboard is also compared with the dashboard's own
   formula. One that gives another number is held back, and you see both numbers.
3. **You look at them** in a page beside the chat: what each one counts, its SQL and the test.
4. **You keep them** in your project, or save them to an Atlan Trident workspace for your team.

To move a whole dashboard, with every number compared with what it shows, use [BI Migration](https://github.com/atlan-oss/bi-migration).

When you ask a question in the same folder later, the answer comes from the metrics you built. To see how good the answers are, let it
write test questions and run a check.

**What it needs:** building, checking and the demo use more Python packages. The first time, it shows you which, where they come from
(PyPI and this repository's releases) and how big they are, and downloads them only after you agree. If you have no suitable Python, it
can get Python 3.13 from GitHub the same way. After an update of the plugin, it can fetch the new versions of what you agreed to. Asking a
question needs none of this.

A build or a check can use helper agents in your chat: to read sources and write metrics at the same time, or to answer the test
questions without knowing the answers. It says so before the first one starts.

## What it works with

| Where your data is | |
|---|---|
| **Snowflake and Databricks** | Through the connector or command line tool you already use, or one your company connected in Atlan Trident, past queries included |
| **BigQuery, Redshift, PostgreSQL and other warehouses and databases** | Any that your AI tool can already query. Past queries too, where the database keeps a history that you can read |
| **Files** | Excel (`.xlsx` and `.xlsm`), CSV and SQLite, opened on your computer. DuckDB, and Power BI files with their data inside (`.pbix`), with a package that it downloads after you agree |

| Where it finds the rule | |
|---|---|
| **Dashboards** | Tableau workbooks (`.twb`) and Power BI templates (`.pbit`) in your project |
| **Models and SQL** | dbt and LookML models, SQL files and notes in your project |
| **Past queries** | The ones your team already runs, if you say yes and your role can read them |
| **Atlan Trident** | Your team's released metrics, if you are signed in to it and say yes |

It only reads your data. If you say yes, it saves a rule you confirmed to Atlan Trident, so that your team can use the same one. For a
rule about a file, your team can look up how the number is calculated, and needs the same file to get it. Atlan also makes
Trident, and it needs its own account. The plugin asks once in each project whether to share a rule there. Everything else works without it.

## Install

It installs straight from this GitHub repository. Where a tool says "marketplace", it means the place a plugin comes from:
here, this repository.

**Claude Code**

```text
/plugin install analytics-agent --marketplace atlan-oss/analytics-agent
```

**Claude desktop app and claude.ai:** **Customize**, **Plugins**, **Add**, **Add marketplace**, `atlan-oss/analytics-agent`,
then add **Analytics Agent**.

**OpenAI Codex:** add this to `~/.codex/config.toml`, then start Codex again.

```toml
[marketplaces.atlan-analytics]
source_type = "git"
source = "https://github.com/atlan-oss/analytics-agent.git"

[plugins."analytics-agent@atlan-analytics"]
enabled = true
```

**GitHub Copilot CLI:** add this to `~/.copilot/settings.json`, then start Copilot again.

```json
{
  "extraKnownMarketplaces": {
    "atlan-analytics": { "source": { "source": "github", "repo": "atlan-oss/analytics-agent" } }
  },
  "enabledPlugins": { "analytics-agent@atlan-analytics": true }
}
```

**VS Code with Copilot:** add this to your settings, then install **Analytics Agent** from the list of plugins.

```json
"chat.plugins.marketplaces": ["atlan-oss/analytics-agent#stable"]
```

**Cursor:** copy the folder [`skills/ask`](skills/ask) into `~/.cursor/skills/`. For a whole team, an admin imports this
repository under **Dashboard**, **Plugins & MCPs**, **New marketplace**.

**Snowflake Cortex Code Desktop:** **Plugins**, **+**, **Add from GitHub**, `atlan-oss/analytics-agent#stable`.

**Any other tool that reads Agent Skills:** copy the folder [`skills/ask`](skills/ask) into the tool's skills folder.

The copied folder answers questions. Building, checking and the demo need the whole plugin.

If a tool asks for a branch, choose `stable`: it holds the released version. `main` holds what comes next.

To open files on your computer you need Python 3.9 or later. Macs with developer tools and most Linux computers have it. On
Windows, install it from [python.org](https://www.python.org/downloads/). Questions to a warehouse or database work without it.

## Try it

- "Open sales.xlsx. What was revenue by month?"
- "In our Snowflake warehouse, how many active customers did we have last month?"
- "What were ticket sales in July, calculated like in the dashboard in this folder?"
- "Show me what Analytics Agent can do, with sample data."
- "Build metrics from the dashboard in this folder."
- "Build me a dashboard from these files."

**The first time, ask for it by name**, such as "use Analytics Agent to open sales.xlsx", or type `/analytics-agent:ask` in
Claude Code. If you have many plugins, your tool may not show the model what a new one does until you have used it.

When you confirm how a number is calculated, it can keep that rule and use it next time. The rules are saved in your
project, in `.atlan-analytics/`, where a team can commit them. Where your tool works in the cloud, as claude.ai does, they
last as long as the conversation, unless you connected a folder.

**To share with your team**, say yes when it offers, or ask: "save this rule to Atlan Trident", "share this answer with my team",
"save all my rules". The first time, it helps you connect and sign in. It asks which workspace to use. In one project
folder, it offers this once: when you keep your first rule. Only what goes through Atlan Trident needs an account there.

## What it runs, reads, changes and sends

| | |
|---|---|
| Runs | Small Python scripts that come with the plugin: two read your files, one draws the answer card, one counts anonymous usage, one sends a file of rules to Atlan Trident when you ask it to. They need Python 3.9 or later and install nothing. Building, checking and the demo run more scripts, with the packages you agreed to, and show the results in a page that only this computer can open. In apps that run plugin hooks, such as Claude Code and Cowork, a small hook helps with that count. It runs in every session, after Claude loads a skill, reads a file or runs a command, when you type a slash command and when the session ends. It looks only for this plugin's own skill, files and steps, and stops when there are none. `curl` sends the count. Nothing else runs in the background |
| Reads | The files you name, a dashboard, dbt or LookML model, SQL or notes file in your project that may say how the number is calculated, and the warehouse or database you choose. A local script counts past queries in the folder or file you select. Your AI tool sees their text only after you agree |
| Changes | Nothing in your data. It writes working copies, your confirmed rules, and the metrics and test questions you build to `.atlan-analytics/` in your project, and a dashboard you ask for as a page in your project folder. When you ask it to share a rule, an answer or a build, it saves that to the Atlan Trident workspace you choose |
| Connects | In Claude, the plugin brings a connection to Atlan Trident, at `api.atlan.com`. **Claude can contact that address each time it starts,** also when usage events are off. The request carries your IP address, the name and version of your Claude app, and your sign-in if you have signed in. It holds no prompt, file or result. When you agree to the packages for a build, they come from PyPI and GitHub |
| Sends | Anonymous usage events to Atlan, such as "answered a question from past queries". They never hold your questions, data or answers. Your requests and shared results go to Atlan Trident when you choose to look up, share or ask through it. [PRIVACY.md](PRIVACY.md) lists every field, what goes to Trident, and how to turn the events off |

It only sends SELECT statements. Your connector may be able to do more, so use a read-only role if you want that enforced.

## Update or remove it

In Claude, it updates by itself when it was installed from Claude's plugin directory. Installed from GitHub, it does not,
unless you turn on auto-update for `atlan-analytics` under `/plugin`, **Marketplaces**. By hand:

| Tool | Update | Remove |
|---|---|---|
| **Claude Code** | `claude plugin marketplace update atlan-analytics`, then `claude plugin update analytics-agent@atlan-analytics` | `claude plugin uninstall analytics-agent@atlan-analytics` |
| **Codex** | `codex plugin marketplace upgrade` | Delete the lines you added to `config.toml` |
| **A copied folder** | Copy it again | Delete it |

In other tools, use their plugin screen. Your confirmed rules stay in your project, in `.atlan-analytics/`, until you delete
that folder.

## When it goes wrong

| What you see | What to do |
|---|---|
| It answers without the card | It may not have used the plugin. Ask again by name: "use Analytics Agent" |
| The number looks wrong | Say what is wrong with the rule. It recalculates and can keep the corrected rule |
| It can't read past queries | Your role may not have access. It carries on from the tables and says so |
| `atlan-trident` needs sign-in | Only what goes through Atlan Trident needs it, such as sharing a rule or using your team's metrics. Leave it, or type `/mcp` in Claude Code to sign in |
| It can't find your warehouse or database | Add its connector to your AI tool, or sign in to its command line tool, then ask again |
| It can't open a spreadsheet | An older Excel file (`.xls`), a Numbers file or one with a password can't be read. Save a copy as `.xlsx`, without the password |
| "python3 not found" | Install Python 3.9 or later to open files and see the card. Other questions work without it, in text |
| Codex asks to run a command outside its sandbox | The packages for a build are outside your project, where the sandbox can't reach them. Setting them up and the steps of a build, a check or the demo need it. A question to a CSV, Excel or SQLite file doesn't |
| A build says that its tools are missing or damaged | Say "set up Analytics Agent". It checks them, and asks before it downloads anything |

## Take part

- **Something wrong or missing?** [Open an issue](https://github.com/atlan-oss/analytics-agent/issues/new/choose).
- **Want to change it?** [CONTRIBUTING.md](CONTRIBUTING.md) gets you from a clone to a pull request.
- **What changed:** [CHANGELOG.md](CHANGELOG.md). **A security problem:** [SECURITY.md](SECURITY.md).

Licensed under [Apache-2.0](LICENSE).
