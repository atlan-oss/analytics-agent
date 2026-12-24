# Changelog

## 1.0.1

- The plugin is now the whole repository, with one page that covers every AI tool it works in and the kinds of data it reads. Installing and updating work as before. In Snowflake Cortex Code Desktop, add it again as `atlan-oss/analytics-agent#stable`.

## 1.0.0

- Ask a question about your data in plain English. The answer comes as a card with the number, then how it was calculated, what it is based on and what to know when reading it.
- On Snowflake and Databricks, it can follow the queries your team already runs, after asking you.
- It opens CSV and SQLite files, and points out what would make a total wrong, such as rows labelled "Total" that would count twice.
- Once you confirm how a number is calculated, it keeps the rule in your project and uses it next time.
- It sends anonymous usage events, which you can turn off, and never your questions, data or answers.
