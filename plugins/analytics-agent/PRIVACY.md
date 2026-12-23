# Privacy in Analytics Agent

Analytics Agent has no usage events and no server of its own. It sends nothing to Atlan, with one exception you
control: if you have connected Atlan Trident to Claude yourself, and you agree when asked, it searches your team's
metrics there.

- **Atlan Trident, only if you connected it and agree:** the search sends the name of what you want to measure, such as
  "on-time delivery rate", to your organization's Trident under your own sign-in. It never sends your data or the answer.
- **Kept with your project:** working copies of the files you open, and the rules you confirm, in a folder called
  `.atlan-analytics/`. In Claude Code that is on your computer, and you can delete it at any time. On claude.ai, Claude
  works in the cloud, so the folder is in that conversation's workspace unless you connected a folder of your own.
- **Your warehouse:** questions go from Claude to your warehouse through the connector or command line tool you already
  use, under your own sign-in. The plugin never asks for or stores a password, key or token.
- **Past queries:** read only after you agree. It reads the query text, when and how often it ran, and how many people ran it. To
  count people, your warehouse compares user names, and only the count comes back. The text comes as it was written, so it
  can hold a name or email that someone typed or a dashboard tool added.
- **Your questions, data and answers** stay in your Claude conversation, under your agreement with Anthropic.
- Anthropic shows publishers install and usage totals for a listed plugin. Atlan sees those totals.

This page changes in the same release as any change to what the plugin sends.

Atlan's general policy: [atlan.com/privacy-policy](https://atlan.com/privacy-policy/). Questions about this page:
[open an issue](https://github.com/atlan-oss/analytics-agent/issues). Security:
[Atlan's responsible disclosure program](https://atlan.com/responsible-disclosure-program/).
