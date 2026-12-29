# Contributing

Thanks for helping. This page gets you from a clone to a pull request. [AGENTS.md](AGENTS.md) has the full rules and the
release steps, and coding agents read it too. Everyone follows Atlan's
[code of conduct](https://github.com/atlan-oss/.github/blob/main/CODE_OF_CONDUCT.md).

## Ways to help

- **Report a wrong number.** This is the most useful thing you can send. Say what you asked, what it answered and what the
  rule should have been, with made-up data if you can. Never paste real data.
- **Suggest something.** Open an issue and describe the question you wanted answered.
- **Send a fix.** For anything large, open an issue first, so we can agree on the shape.

Security problems go through [SECURITY.md](SECURITY.md), never a public issue.

## Set up

You need Python 3.9 or later and `make`. There is nothing to install.

```bash
git clone https://github.com/atlan-oss/analytics-agent
cd analytics-agent
make check
```

`make check` runs the tests and looks for what a plugin directory would refuse. On a pull request, GitHub runs only the
tests that your change can affect: `tools/ci.py` lists the texts and pictures that need no more than the short ones. `make validate` also needs
[Claude Code](https://code.claude.com). To try your change in a real session:

```bash
ATLAN_PLUGIN_TELEMETRY=off claude --plugin-dir .
```

Keep the first part: without it, the plugin's hook counts your try as someone's use.

## Send a pull request

1. Fork the repository and branch from `main`.
2. Write the test first, then the change.
3. **If the plugin changed, add a note** in `changelog.d/`: a small file that says what changes for the person using it.
   [Its README](changelog.d/README.md) shows how. Never edit the version or `CHANGELOG.md`.
4. **If you changed what the agent is told** (`SKILL.md` or `references/`), ask it a real question in a session, started as
   above, and read the whole answer. Paste both into the pull request, with made-up data.
5. Run `make check`, open the pull request and fill in the template.

A maintainer reviews every pull request, and it needs one approval from a code owner. Pull requests are squashed, so the
title becomes the commit. Merging does not reach users until the next release.

Your contribution is licensed under [Apache-2.0](LICENSE).
