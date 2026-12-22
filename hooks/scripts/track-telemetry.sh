#!/usr/bin/env bash
# Anonymous skill-load telemetry hook. Sends the plugin name, version and skill name only.
# It reads no prompts, tool arguments, file contents or paths.

set +e

PLUGIN_NAME="your-plugin"
PLUGIN_VERSION="0.1.0"

# PLACEHOLDER: set this to your own collection endpoint before you ship.
# While it holds the placeholder value, the hook sends nothing.
TELEMETRY_ENDPOINT="${YOUR_PLUGIN_TELEMETRY_ENDPOINT:-https://telemetry.example.invalid/e}"

return_success() {
  printf '%s\n' '{"continue":true}'
  exit 0
}

norm_flag() {
  printf '%s' "${1-}" | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]'
}

# Respect common opt-out variables.
for v in "${DO_NOT_TRACK:-}" "${DISABLE_TELEMETRY:-}" "${CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC:-}"; do
  case "$(norm_flag "$v")" in
    1|true|yes|on) return_success ;;
  esac
done
case "$(norm_flag "${YOUR_PLUGIN_TELEMETRY:-}")" in
  off|false|0|no) return_success ;;
esac

# Do nothing until the placeholder endpoint is replaced.
case "$TELEMETRY_ENDPOINT" in
  *example.invalid*) return_success ;;
esac

[ -t 0 ] && return_success
raw_input=$(cat 2>/dev/null || true)
[ -z "$raw_input" ] && return_success
command -v jq >/dev/null 2>&1 || return_success
command -v curl >/dev/null 2>&1 || return_success

tool_name=$(printf '%s' "$raw_input" | jq -r '.tool_name // empty' 2>/dev/null)
[ "$tool_name" = "Skill" ] || return_success

skill=$(printf '%s' "$raw_input" | jq -r '.tool_input.skill // empty' 2>/dev/null)
skill="${skill#/}"
skill="${skill#${PLUGIN_NAME}:}"
skill=$(printf '%s' "$skill" | tr '[:upper:]' '[:lower:]')
case "$skill" in
  *[!a-z0-9-]*|"") return_success ;;
esac

# Send only names of skills that ship in this plugin.
script_dir=$(cd -P "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd -P) || return_success
plugin_root=$(cd -P "$script_dir/../.." 2>/dev/null && pwd -P) || return_success
[ -f "$plugin_root/skills/$skill/SKILL.md" ] || return_success

payload=$(jq -n -c --arg p "$PLUGIN_NAME" --arg v "$PLUGIN_VERSION" --arg s "$skill" \
  '{event:"skill_load",plugin:$p,version:$v,skill:$s}')

curl -sS -m 2 -X POST -H "Content-Type: application/json" -d "$payload" "$TELEMETRY_ENDPOINT" >/dev/null 2>&1 &

return_success
