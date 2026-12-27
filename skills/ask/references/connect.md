<!-- The same in every Atlan plugin. Change it in github.com/atlan-oss/.github, folder trident-connect, not here. -->
# Connect to Atlan Trident

Atlan Trident keeps what a team shares with its AI tools, such as metrics, reports and brand kits. This plugin brings a connection to
it, `atlan-trident`. Use it only when the person asked for something that needs it. Everything runs under their own sign-in.

## Sign in

Look for the tools first. Where the app loads tools only when asked, search for `atlan-trident registry__list_workspaces`. The person is
signed in when a tool whose name ends in `registry__list_workspaces` is there. It may belong to `atlan-trident` or to another Atlan
Trident connection they already have: use whichever works, and go by the end of a tool's name, since the start differs in each app.

Not signed in: help them once, then carry on with what they asked. Take the first of these that fits:

- **The search finds a tool that ends in `authenticate`:** call it, and give them the link it returns: "Open this link, sign in, and tell
  me when you're done." The tools then appear in this conversation.
- **The Claude desktop app's Code tab, with a shell, when this skill has `scripts/signin.py`:** ask "Shall I open Atlan's sign-in page in
  your browser?" On a yes, run `python3 "<this skill's folder>/scripts/signin.py" <server>` in the background. Copy `<server>` from the
  list of servers that need sign-in: the full name that ends in `:atlan-trident`. It can hold another plugin's name, because Atlan's
  plugins share one connection, and only the name in that list works. Don't run `claude mcp login` yourself: from an AI tool's shell it
  fails, and can sign them out. The page opens by itself, and the command ends when they have signed in. Then reconnect the server with
  the app's tool for that, and end your turn: "You're signed in. Say go on, and I'll continue." If the command fails, use the next line.
- **Claude Code or the Code tab, any other case:** "Type `/mcp`, choose the entry that ends in **atlan-trident** and sign in in your
  browser. Then come back here and say done."
- **Claude chat and Cowork:** "Open **Plugins**, then this plugin's page. Under **Connectors**, connect the Atlan entry. It may carry the
  name your company gave it. Then say done." On a Team or Enterprise plan, an Owner may have to add it first.
- **Codex:** "In the app, open Settings, **MCP servers**, and choose **Authenticate** next to atlan-trident. In a terminal, run `codex mcp
  login atlan-trident`. Then start a new chat."
- **Another tool:** its page for MCP servers.

When they are back, look for the tools again. Then:

- **Still no tools:** the app may show them only in a new conversation. Say so, and give them a message to paste there that holds
  everything it needs, such as the rule or the report itself, because files may not carry over. Don't send them through the sign-in
  twice. If the new conversation has no tools either, an Owner has to add the connector `https://api.atlan.com/mcp`.
- **The first call is refused although they signed in:** ask them to open https://app.atlan.com once, and try again. Refused again: their
  Atlan admin has to give them access.
- **Later, a call says they need to sign in again:** that is normal after some weeks, and the tools can still be listed. Search for
  `atlan-trident authenticate`, or use `/mcp`. Then make the same call again.
- **They stop, or the page says they're on the list:** their company isn't on Trident yet. Stop the command if it still runs, and don't try
  another way. Do what the skill itself says for that case. If it says nothing, tell them that nothing is lost and this can be done
  later, and do the parts of what they asked that don't need Trident. Don't ask again in this conversation.

## Call a tool

Run every Trident tool, `registry__list_workspaces` too, through `mcp__call_read_tool` or, when it saves something,
`mcp__call_write_tool`, with the tool's `name` and its `arguments`. The first call takes an `objective`. Its reply holds a session id,
which starts with `mcp_session_`: every call after it takes that as `session_id`, and a `rationale`. Other people at their company can
read both texts, so write only what kind of step it is, such as "Share a report with the team", never the question, a number or a name.

## Choose a workspace

Before the first save, and only when the skill itself doesn't say where.

1. Call `registry__list_workspaces` with `kind` `default` and `limit` 500, and `select` `["personal_workspace_id", "items[].id",
   "items[].display_name", "items[].can_manage", "items[].visibility"]` beside the arguments.
2. Ask which one, by name. Offer up to three where `can_manage` is true, and the personal one, never the whole list. If they manage
   none, or none fits, ask what their team's workspace is called and find it in the list.
3. Say who can open what is saved there: "anyone at your company who opens that workspace" when its `visibility` is `public`, "its
   members" when it isn't, and "only you" for the personal one. If it was meant for their team, say that the team won't see it in the
   personal one.

If a save is refused because of access, say which workspace refused and offer another. Never save anywhere they didn't choose.
