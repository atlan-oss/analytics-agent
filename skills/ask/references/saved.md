<!-- The same in every Atlan plugin. Change it in github.com/atlan-oss/plugin-template, not in a plugin. -->
# After a save in Atlan Trident

Read this only when the reply shows that it was saved.

**Tell them** the title and the workspace, both from the reply, and who can open it. If one isn't what they chose, say so. They find it in Atlan by its title: never
guess a link. For a report, `is_released` `false` is normal. The next one isn't saved there by itself: they can ask again.

**The reply's `version_ordinal` is above 1, and they didn't save this before:** a page with this name was there already, maybe a colleague's. Say that theirs is now its newest version.

**Offer to remember the workspace,** when the project has no `.atlan/share.json`: ask once, for all of Atlan's plugins, and on a yes write that file:
`{"workspace_id": "workspace_...", "workspace": "Finance", "visibility": "public"}`.
