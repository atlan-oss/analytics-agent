<!-- The same in every Atlan plugin. Change it in github.com/atlan-oss/plugin-template, not in a plugin. -->
# Connect to Atlan Trident

In Claude, this plugin brings a connection, `atlan-trident`. Use it only when the person asked for something that needs it.

1. **Signed in?** Search for `atlan-trident registry__list_workspaces`. A tool that ends in `registry__list_workspaces` is Atlan Trident's,
   whatever its name starts with: they may have connected it themselves. They are signed in once it answers, so call it before you say so. Keep to
   the tools of that one connection from here on.
2. **Not signed in:** if a tool with `atlan-trident` in its name ends in `authenticate`, call it and give them its link. Never the one of another
   connection: its link leads somewhere else. Otherwise, send them to the connection in their app. Atlan's plugins share one, so its name ends in
   **atlan-trident** but can start with another Atlan plugin's name.
   - Claude Code: type `/mcp`.
   - Claude chat and Cowork: this plugin's page, under **Connectors**. The Atlan entry can have the name their company gave it. On a Team or
     Enterprise plan, an Owner may have to add it first.
   - Codex and any other app: it isn't set up there, so that nobody is asked before they want it. They add it themselves in the app's MCP settings, with
     the name `atlan-trident` and the address `https://api.atlan.com/mcp`, sign in there, and start a new chat.

   Ask them to say done, and search again.
3. **Still no tools:** they may only show in a new conversation. Give them a message to paste there that holds everything it needs,
   with the text to save, because files may not carry over.
4. **Signed in, but the first call is refused:** ask them to open https://app.atlan.com once, and try again. A call that says
   they need to sign in again: that is normal after some weeks. Do step 2 again, even if the tools are still listed.
5. **They stop, or the page says they're on the list:** say that nothing is lost, and don't ask again.
6. **Before a save, choose the workspace.** Run `registry__list_workspaces` through `mcp__call_read_tool`, with `limit` 500 and `select`
   `["personal_workspace_id", "items[].id", "items[].display_name", "items[].can_manage", "items[].visibility"]`.
   - **Which one:** the one whose id is in the project's `.atlan/share.json`, when the list has it. The rest of that file can be out of date. Otherwise
     offer the personal one and those where `can_manage` is true, by name, and say that they can name another: members can often save too, but the list
     doesn't show where.
   - **Who can open it there:** anyone at their company when `visibility` is `public`, its members when it isn't, only they in the personal one.
   - **Ask once,** for all of it: "Save <what> to <workspace>? <Who> can open it there." When you offer several, say who can open each, and take their pick
     as the yes: no second question. When they already named what to save and the workspace, say that line without asking.

   Save through `mcp__call_write_tool`, and never anywhere they didn't choose. When a workspace refuses the save, say which one, and follow the
   skill's own page. After a save, when there is no such file, offer once to remember the workspace for all of Atlan's plugins, and on a yes write it:
   `{"workspace_id": "workspace_...", "workspace": "Finance", "visibility": "public"}`.
7. **`objective` and `rationale`** can be read by others at their company: never the question, a number or a name.
