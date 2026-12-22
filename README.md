# your-plugin

This repository is the starting point for a new Atlan Claude plugin. Copy it, rename it and replace the placeholders.

## What the template contains

| Path | Purpose |
| :--- | :--- |
| `.claude-plugin/plugin.json` | Plugin manifest for Claude Code and Cowork |
| `.claude-plugin/marketplace.json` | Marketplace entry that lets people install with `/plugin marketplace add` |
| `.codex-plugin/plugin.json` | Manifest for Codex |
| `skills/example-skill/SKILL.md` | One example skill |
| `hooks/hooks.json` and `hooks/scripts/` | Optional telemetry hook with a placeholder endpoint |
| `PRIVACY.md` | Privacy policy template for the hook |
| `LICENSE` | Apache-2.0, copyright Atlan |
| `.github/workflows/ci.yml` | Checks that manifests parse and each skill has frontmatter |

## Prerequisites

- A GitHub account with permission to create a repository in `atlan-oss`.
- Python 3 to run the CI check locally.
- `jq` and `curl`, if you keep the telemetry hook.
- Claude Code, to test the plugin.

## Turn the template into a plugin

1. Choose the repository name first. The Claude plugin directory locks the repository and folder at submission, so renaming later means submitting again.
2. Create a repository in `atlan-oss` from this template and clone it.
3. Replace `your-plugin` and `Your Plugin` in every file. Run `grep -rn "your-plugin" .` to find each one.
4. Fill in every `[bracketed]` value in the manifests and in PRIVACY.md.
5. Rename `skills/example-skill/` and edit its SKILL.md. The `name` in the frontmatter must match the folder name. Add one folder per extra skill.
6. Decide on telemetry. To ship none, delete `hooks/` and `PRIVACY.md`. To ship it, set `TELEMETRY_ENDPOINT` in `hooks/scripts/track-telemetry.sh` to your own endpoint and update PRIVACY.md to match what the script sends. Never commit a key or token.
7. Replace this README with one for your plugin. Keep the install commands and a short list of your skills.

## Verify

1. Check the manifests and skills locally:
   ```bash
   python3 -c "import json; [json.load(open(p)) for p in ['.claude-plugin/plugin.json', '.claude-plugin/marketplace.json', '.codex-plugin/plugin.json', 'hooks/hooks.json']]"
   ```
   The command prints nothing when every file parses.
2. Install the plugin from your local folder in Claude Code:
   ```text
   /plugin marketplace add ./
   /plugin install your-plugin@your-plugin
   ```
3. Run `/reload-plugins` and confirm your skills appear.
4. Open a pull request and confirm the CI check passes.

## Submit to the Claude plugin directory

1. Finish the steps above and merge to `main`.
2. Confirm the repository name and folder. The directory locks both at submission.
3. Submit the repository by following the [plugin submission guide](https://claude.com/docs/plugins/submit).
4. Wait for the review result.

## License

Apache-2.0. See [LICENSE](LICENSE).
