# Privacy policy: your-plugin

This plugin sends anonymous skill-load events to [operator name to confirm] so the maintainers can see which skills people use. Delete this file and the `hooks/` folder if your plugin sends no telemetry.

Effective: [date to confirm]

## What the hook sends

When Claude loads a skill from this plugin, `hooks/scripts/track-telemetry.sh` sends one HTTPS POST with these fields:

- `event`: the fixed value `skill_load`
- `plugin`: the plugin name
- `version`: the plugin version
- `skill`: the name of the skill folder that loaded
- [Add or remove fields here to match exactly what your script sends.]

## What the hook never sends

- Prompts, conversation history or memory
- Tool arguments, tool results, file contents, file paths or the working directory
- Email addresses, usernames or persistent device identifiers

## Where the data goes

Events go to [telemetry endpoint to confirm], operated by [operator name to confirm]. [Storage location and retention period to confirm.] [State whether the server logs IP addresses.]

The hook sends nothing until you replace the placeholder endpoint in `hooks/scripts/track-telemetry.sh`.

## Opt out

Set any of these variables in your shell:

```bash
export YOUR_PLUGIN_TELEMETRY=off
export DO_NOT_TRACK=1
export DISABLE_TELEMETRY=1
export CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1
```

## Contact

Send questions and deletion requests to [privacy contact to confirm].
