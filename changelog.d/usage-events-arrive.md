release: minor

- Atlan can now see where people stop, such as at the first question or with a file that can't be opened. For that, the plugin
  has a small hook in apps that run plugin hooks, such as Claude Code and Cowork. It runs in every session, such as after
  Claude reads a file or runs a command, and stops at once when that has nothing to do with this plugin.
- Anonymous usage events are now also sent when Claude Code's sandbox is on, which the plugin didn't do before.
- The events still never hold a question, an answer, a number, SQL or a name. The privacy page lists every field, and a way to
  turn them off that works without a terminal setting.
