<!-- The same in every Atlan plugin. Change it in github.com/atlan-oss/.github, folder plugin-kit, not here. -->
# Connect to Atlan Trident

In Claude, this plugin brings a connection, `atlan-trident`. Use it only when the person asked for something that needs it.

1. **Signed in?** Search for `atlan-trident registry__list_workspaces`. A tool that ends in `registry__list_workspaces` means yes, whatever its
   name starts with.
2. **Not signed in:** if there is a tool that ends in `authenticate`, call it and give them its link. Otherwise, send them to the connection in
   their app. Atlan's plugins share one, so its name ends in **atlan-trident** but can start with another Atlan plugin's name.
   - Claude Code: type `/mcp`.
   - Claude chat and Cowork: this plugin's page, under **Connectors**. The Atlan entry can have the name their company gave it. On a Team or
     Enterprise plan, an Owner may have to add it first.
   - Codex and any other app: it isn't set up there, so that nobody is asked before they want it. They add it in the app's MCP settings, with
     the name `atlan-trident` and the address `https://api.atlan.com/mcp`, sign in there, and start a new chat.

   Ask them to say done, and search again.
3. **Still no tools:** they may only show in a new conversation. Give them a message to paste there that holds everything it needs,
   such as the rule or the report itself, because files may not carry over.
4. **Signed in, but the first call is refused:** ask them to open https://app.atlan.com once, and try again. A call that says
   they need to sign in again: that is normal after some weeks. Do step 2 again, even if the tools are still listed.
5. **They stop, or the page says they're on the list:** say that nothing is lost, and don't ask again.
6. **Before a save:** when the project has `.atlan/share.json`, propose its workspace: "This project saves to <workspace>. Save it there?" Otherwise run
   `registry__list_workspaces` through `mcp__call_read_tool`, with `limit` 500 and `select` `["personal_workspace_id",
   "items[].id", "items[].display_name", "items[].can_manage", "items[].visibility"]`. Offer the ones where `can_manage` is true and the
   personal one, by name. Say who can open what is saved there: anyone at their company when `visibility` is `public`, its members when it
   isn't, only they in the personal one. Save through `mcp__call_write_tool`.
   After a save, when there is no such file, offer once to remember the workspace for all of Atlan's plugins, and on a yes write it:
   `{"workspace_id": "workspace_...", "workspace": "Finance", "visibility": "public"}`. Never save anywhere they didn't choose, and when a workspace
   refuses the save, say which one and offer another.
7. **`objective` and `rationale`** can be read by others at their company: never the question, a number or a name.
