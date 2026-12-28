# Changelog

## 1.1.0

- A rule that you share with your team becomes a metric in Atlan Trident with the same tables, joins and filters. Before it is saved,
  Analytics Agent checks that the metric gives the same number as your rule, and saves nothing when it doesn't.
- Keeping a rule for your files runs it first, so a rule that can't work is never kept. When you change one, you see the number
  before and after.
- If you aren't signed in to Atlan Trident, it mentions it once for each project, the first time you use a rule you kept, with a link to request access.
- For a warehouse, it first looks for a definition your team has made official: a semantic view in Snowflake, a metric view in
  Databricks, or a metric or certified query that a connected tool lists. It uses that one as it is, and says so.
- When the rule behind a number is only its own reading of the tables, the card says "Rule not confirmed yet".
- It knows its way around BigQuery, Redshift and PostgreSQL too: how to find tables and past queries, and what each one can't
  show. In BigQuery it caps how much one query may read.
- It opens Excel files (`.xlsx` and `.xlsm`), so you can ask a question of the workbook you already have. Each sheet
  becomes a table, and a title above it, merged headers and empty rows and columns are taken care of.
- It tells you what could make a number from a workbook wrong: hidden sheets and rows, error cells, two currencies in one
  column, and formulas whose result was never stored, which it leaves out and never counts as zero.
- When it can't read a spreadsheet, such as an older `.xls`, a Numbers file or one with a password, it says what to do.
- Share a rule with your team. Once you confirmed how a number is calculated, Analytics Agent can save that rule to Atlan Trident, where
  your team can find it. For a rule about a file, they need the same file to get the number. It asks first, at most once in 30 days for
  each project, and you choose who sees it. Changing the rule can update it there too. If your team already has that metric, you can use theirs instead.
- Share an answer, or save many rules at once.
- Ask about a warehouse that your company connected in Atlan Trident, without setting it up again.
- In Claude, the plugin now brings the connection to Atlan Trident. Claude's terminal can say once that a server needs
  authentication. You can ignore that: everything else works without signing in.
- Atlan can now see where people stop, such as at the first question or with a file that can't be opened. For that, the plugin
  has a small hook in apps that run plugin hooks, such as Claude Code and Cowork. It runs in every session, such as after
  Claude reads a file or runs a command, and stops at once when that has nothing to do with this plugin.
- Anonymous usage events are now also sent when Claude Code's sandbox is on, which the plugin didn't do before. In Claude
  Code and Cowork, the random id in them now lasts for one conversation, and no longer ends after 30 minutes without use.
- The events still never hold a question, an answer, SQL, or a name or number from your data. The privacy page lists every field, and a
  way to turn them off that works without a terminal setting.
- The card shows the same number as the answer below it. An average of 111.30 no longer reads 111, a share of 44.9% no
  longer reads 45%, and the rows of a card all have the same number of decimals.
- A card for up to 12 months names every month and its number, when they fit.
- Trends get the card too, even when another chart tool is available, and an answer no longer repeats the card in a table.

## 1.0.1

- The plugin is now the whole repository, with one page that covers every AI tool it works in and the kinds of data it reads. Installing and updating work as before. In Snowflake Cortex Code Desktop, add it again as `atlan-oss/analytics-agent#stable`.

## 1.0.0

- Ask a question about your data in plain English. The answer comes as a card with the number, then how it was calculated, what it is based on and what to know when reading it.
- On Snowflake and Databricks, it can follow the queries your team already runs, after asking you.
- It opens CSV and SQLite files, and points out what would make a total wrong, such as rows labelled "Total" that would count twice.
- Once you confirm how a number is calculated, it keeps the rule in your project and uses it next time.
- It sends anonymous usage events, which you can turn off, and never your questions, data or answers.
