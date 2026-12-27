release: minor

- In Claude Code, Cowork and other Claude apps that run plugin hooks, a small hook now sends the anonymous usage events,
  because these apps can keep the plugin's scripts off the network. The hook runs in every session, after Claude reads a file or
  runs a command, and stops at once when that has nothing to do with this plugin. It also sends events when Claude Code's sandbox is
  on, which the plugin didn't do before.
- The events now also say that the skill was loaded, which of its pages were read, and that a file couldn't be opened and what
  kind it was. They still never hold a question, an answer, a number, SQL or a name.
- The privacy page lists every field, and a way to turn the events off that works in every app.
