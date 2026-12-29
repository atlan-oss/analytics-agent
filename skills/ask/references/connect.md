<!-- The same in every Atlan plugin. Change it in github.com/atlan-oss/plugin-template, not in a plugin. -->
# Connect to Atlan Trident

In Claude, this plugin brings a connection, `atlan-trident`. Use it only when the person asked for something that needs it.

1. **Signed in?** Search for `atlan-trident registry__list_workspaces`. A tool that ends in `registry__list_workspaces` is Atlan Trident's,
   whatever its name starts with: they may have connected it themselves. They are signed in once it answers, so call it before you say so. Keep to
   the tools of that one connection from here on, and go to [workspace.md](workspace.md).
2. **Not signed in:** first say, in one or two sentences, that they sign in with a work email and that it only works when their company already uses
   Atlan Trident. Then give both ways in the same message.

   **They have an account.** If a tool with `atlan-trident` in its name ends in `authenticate`, call it and give them its link. Never the one of another
   connection: its link leads somewhere else. Otherwise, send them to the connection in their app. Atlan's plugins share one, so its name ends in
   **atlan-trident** but can start with another Atlan plugin's name.
   - Claude Code: type `/mcp`.
   - Claude chat and Cowork: this plugin's page, under **Connectors**. The Atlan entry can have the name their company gave it. On a Team or
     Enterprise plan, an Owner may have to add it first.
   - Codex and any other app: it isn't set up there, so that nobody is asked before they want it. They add it themselves in the app's MCP settings, with
     the name `atlan-trident` and the address `https://api.atlan.com/mcp`, sign in there, and start a new chat.

   Ask them to say done, and search again.

   **They have none:** "Atlan Trident is opening to a few companies first. You can request access: that puts you on a waitlist, and the Atlan team gets in touch." Give the link and leave
   opening it to them:
   - In Claude: https://atlan-plugin-telemetry.atlan1858.workers.dev/r/analytics-agent/share. Say that it counts the visit for Atlan and then opens atlan.com/trident. This plugin's `PRIVACY.md`
     says what it counts.
   - In any other app: https://atlan.com/trident
3. **Still no tools:** they may only show in a new conversation. Give them a message to paste there that holds everything it needs,
   with the text to save, because files may not carry over.
4. **Signed in, but the first call is refused:** ask them to open https://app.atlan.com once, and try again. A call that says
   they need to sign in again: that is normal after some weeks. Do step 2 again, even if the tools are still listed.
5. **They stop, have no account, or the page says they're on the list:** say plainly that they can't save there yet, and that nothing is lost. Offer what
   needs no account: to keep it in their project, the text, or a file to send. Don't bring Atlan Trident up again.
