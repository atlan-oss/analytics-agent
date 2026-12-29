# Release notes in waiting

A pull request that changes the plugin (`skills/`, `hooks/`, `assets/`, `PRIVACY.md` or a `plugin.json`) adds one file here. Nobody edits the version or `CHANGELOG.md`.

Name the file after the change, such as `reads-excel-files.md`:

```md
release: minor

- It opens Excel files.
```

The first line is how big the change is for someone using the plugin:

| Level | When |
|---|---|
| `patch` | A fix, clearer wording, or a change nobody has to notice |
| `minor` | Something new they can use, while everything that worked keeps working |

The rest is what they will read in the release notes: what changes for them, in plain words. Between two levels, take
the lower one. A note can't ask for a major version: if something people rely on goes away or behaves differently, ask a
release owner ([AGENTS.md](../AGENTS.md#releasing)). Changes to tests, tools and other documents need no note.

The "Prepare a release" button turns all waiting notes into one pull request. The highest level decides the version, the texts go into
`CHANGELOG.md`, and the used notes are removed.
