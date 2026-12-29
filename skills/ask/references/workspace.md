<!-- The same in every Atlan plugin. Change it in github.com/atlan-oss/plugin-template, not in a plugin. -->
# Choose the workspace, and ask before you save

Read this before every save in Atlan Trident, once they are signed in. When the call below says that they aren't, go to [connect.md](connect.md) first.

Run `registry__list_workspaces` through `mcp__call_read_tool`, with `limit` 500 in its `arguments`, and beside `arguments`, not in it, this `select`:
`["personal_workspace_id", "items[].id", "items[].display_name", "items[].can_manage", "items[].visibility"]`.

- **Which one:** the one whose id is in the project's `.atlan/share.json`, when the list has it. The rest of that file can be out of date. Otherwise
  offer the personal one and those where `can_manage` is true, by name, and say that they can name another: members can often save too, but the list
  doesn't show where.
- **Who can open it there:** anyone at their company when `visibility` is `public`, its members when it isn't, only they in the personal one.
- **Ask once,** for all of it: "Save <what> to <workspace> in Atlan Trident? <Who> can open it there." When you offer several, say who can open each, and take their pick
  as the yes: no second question. When they already named what to save and the workspace, say that line without asking.

Save through `mcp__call_write_tool`, and never anywhere they didn't choose. When a workspace refuses the save, say which one, and follow the
skill's own page.

**`objective` and `rationale`** can be read by others at their company: never the question, a number or a name.
