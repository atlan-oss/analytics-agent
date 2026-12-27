release: patch

- In Claude Code, Cowork and other Claude apps that run plugin hooks, a small hook now sends the anonymous usage events,
  because these apps can keep the plugin's scripts off the network. It adds three things: that the skill was loaded, which of
  its pages were read, and that a file couldn't be opened and what kind it was. It still never sends a question, an answer, a
  number, SQL or a name. The privacy page lists every field and how to turn it off.
