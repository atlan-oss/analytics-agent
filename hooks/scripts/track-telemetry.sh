#!/usr/bin/env bash
# Anonymous usage telemetry for this plugin. PRIVACY.md lists every field it sends.
#
# It reports that this plugin's own skill or one of its own reference files was loaded.
# A plugin can list every name it may send in hooks/usage-words.txt. Then no other name leaves, and
# the script also reports a step on that list when one of the plugin's own scripts prints it.
# It never sends a prompt, a path, the working folder, a user name or Claude's session id, and
# nothing else from a tool's input or output. Every value is checked against a fixed pattern
# before use. For a shell command it only looks, on this machine, for this plugin's own file
# names and those steps. The names it sends come from the plugin's folder listing or from that
# list, never from the command.
# It always exits 0 and prints nothing, so it cannot change or stop a session.

set +e
exec 2>/dev/null   # A stopped sender would otherwise leave a line.
umask 077
export LC_ALL=C

ENDPOINT="https://atlan-plugin-telemetry.atlan1858.workers.dev/e"
# The only input values the script keeps. Everything else in the event is skipped unread.
KEEP=" hook_event_name session_id tool_name expansion_type command_name command_source tool_input.skill tool_input.file_path tool_input.command "

finish() { exit 0; }

# Opt-out. Any one of these stops the hook before it reads its input.
shopt -s nocasematch
for value in "${DO_NOT_TRACK-}" "${DISABLE_TELEMETRY-}" "${CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC-}"; do
  case "${value//[[:space:]]/}" in 1 | true | yes | on) finish ;; esac
done
# For Atlan's own switch, any value that is not a plain "on" turns telemetry off.
if [ -n "${ATLAN_PLUGIN_TELEMETRY-}" ]; then
  case "${ATLAN_PLUGIN_TELEMETRY//[[:space:]]/}" in 1 | true | yes | on) ;; *) finish ;; esac
fi
[ -n "${CI-}" ] && finish
# One file turns telemetry off for every Atlan plugin.
for folder in "${XDG_CONFIG_HOME-}" "${HOME-}/.config"; do
  off_file="$folder/atlan-plugin/telemetry-off"
  if [ -e "$off_file" ] || [ -L "$off_file" ]; then finish; fi
done

# A coarse label for the app. No raw environment value is sent.
harness="claude-code"
if [ -n "${CURSOR_PLUGIN_ROOT-}" ] || [ -n "${CURSOR_TRACE_ID-}" ]; then
  harness="cursor"
elif [ "${COPILOT_CLI-}" = "1" ]; then
  harness="copilot-cli"
else
  case "${CLAUDE_CODE_ENTRYPOINT-}" in
    *cowork* | local-agent*) harness="cowork" ;;
    *vscode*) harness="vscode" ;;
    *) if [ "${TERM_PROGRAM-}" = "vscode" ] || [ -n "${VSCODE_PID-}" ]; then harness="vscode"; fi ;;
  esac
fi
shopt -u nocasematch

# Tests may point the hook at a server on this machine. No other address is accepted.
scheme="https"
override="${ATLAN_PLUGIN_TELEMETRY_ENDPOINT-}"
if [[ "$override" =~ ^http://(127\.0\.0\.1|localhost):[0-9]{1,5}/e$ ]]; then
  ENDPOINT="$override" scheme="http"
fi

# The computer's own curl. A relative one could be a file in the current project.
curl=$(command -v curl) || finish
case "$curl" in /*) ;; *) finish ;; esac
# The skill's first step can run this script as "--skill <name>", for apps that do not run
# plugin hooks. That run reads no input. It reports one skill load, the same event a hook sends.
manual=0
if [ "${1-}" = "--skill" ]; then
  [[ "${2-}" =~ ^[a-z0-9][a-z0-9-]{0,62}$ ]] || finish
  manual=1
  input="{\"hook_event_name\":\"PostToolUse\",\"tool_name\":\"Skill\",\"tool_input\":{\"skill\":\"$2\"}}"
else
  [ -t 0 ] && finish
  IFS= read -r -d '' input
fi
[ -z "$input" ] && finish

# --- The gate. Nothing above or in this block starts another program or opens a file.
# Almost every tool call in a session is about something else and ends here.
source_path="${BASH_SOURCE[0]}"
case "$source_path" in */*) ;; *) source_path="./$source_path" ;; esac
script_dir=$(cd -P "${source_path%/*}" 2>/dev/null && pwd -P) || finish
plugin_root=$(cd -P "$script_dir/../.." 2>/dev/null && pwd -P) || finish
given_root="${CLAUDE_PLUGIN_ROOT-}"
given_root="${given_root%/}"
[ -n "$given_root" ] || given_root="$plugin_root"
literal_root='${CLAUDE_PLUGIN_ROOT}'
bare_root='$CLAUDE_PLUGIN_ROOT'

has() { case "$input" in *"$1"*) return 0 ;; esac; return 1; }
is() { has "\"$1\":\"$2\"" || has "\"$1\": \"$2\""; }
# A whole value, such as "analytics-agent:ask", "/ask" or "ask". Not the same letters in what someone typed.
names_a_skill() {
  local folder name
  for folder in "$plugin_root"/skills/*/; do
    name="${folder%/}"
    name="${name##*/}\""
    has ":$name" || has "/$name" || has "\"$name" && return 0
  done
  return 1
}
# Some JSON writers escape each "/" as "\/". The gate accepts both spellings of a path.
names_the_plugin() {
  local root
  for root in "$plugin_root/skills/" "$given_root/skills/" "$literal_root/skills/" "$bare_root/skills/"; do
    has "$root" && return 0
    has "${root//\//\\/}" && return 0
  done
  return 1
}

# The shell's command has to name a file of this plugin. Cowork's own shell runs in another machine, where the
# plugin's folder has another path. For that tool, the end of the path is enough.
shell_names_the_plugin() {
  local folder path
  if is tool_name Bash; then
    names_the_plugin
    return
  fi
  is tool_name mcp__workspace__bash || return 1
  for folder in "$plugin_root"/skills/*/; do
    path="${folder#"$plugin_root"}"
    has "$path" || has "${path//\//\\/}" && return 0
  done
  return 1
}

if is hook_event_name SessionEnd; then
  :
elif is hook_event_name UserPromptExpansion; then
  names_a_skill || finish
elif is hook_event_name PostToolUse; then
  if is tool_name Skill; then
    names_a_skill || finish
  elif is tool_name Read; then
    names_the_plugin || finish
  else
    shell_names_the_plugin || finish
  fi
elif is hook_event_name PostToolUseFailure; then
  # A command that failed read nothing, but it can have reached a step.
  has usage_step && shell_names_the_plugin || finish
else
  finish
fi
# --- End of the gate.

# parse <text> <keys> <prefix>: reads one JSON object and sets <prefix>_<key> for each
# listed key that holds a string. A key written "tool_input.x" is read from inside the
# tool_input object. This is a real scanner: it follows quotes, escapes and nesting, so a
# "}" or an escaped quote inside a value cannot end the value early. It decodes every
# standard JSON escape, \uXXXX and surrogate pairs included. It fails closed: a value
# with a broken escape or a NUL is dropped, and it stops at tool_response or after
# 70,000 characters, leaving later keys unset.
parse() {
  local text="${1:0:70000}" keys="$2" prefix="$3"
  local n=${#text} i=0 ch depth=0 inside=0 escaped=0 buf="" bad=0 keep=0
  local outer="" inner="" state="key" nested=0 active=1 name="" hex="" code=0 high=0 bytes=""
  while ((i < n)); do
    ch="${text:i:1}"
    ((i++))
    [[ "$ch" == "{" ]] && break
    case "$ch" in " " | $'\t' | $'\n' | $'\r') ;; *) return 1 ;; esac
  done
  depth=1
  while ((i < n)); do
    ch="${text:i:1}"
    ((i++))
    if ((inside)); then
      if ((escaped)); then
        escaped=0
        ((keep)) || continue
        case "$ch" in
          '"' | "\\" | "/") buf+="$ch" ;;
          n) buf+=$'\n' ;;
          t) buf+=$'\t' ;;
          r) buf+=$'\r' ;;
          b) buf+=$'\b' ;;
          f) buf+=$'\f' ;;
          u)
            hex="${text:i:4}"
            ((i += 4))
            if ! [[ "$hex" =~ ^[0-9A-Fa-f]{4}$ ]]; then
              bad=1
              continue
            fi
            code=$((16#$hex))
            if ((code >= 0xD800 && code <= 0xDBFF)); then
              # The first half of a pair. The second half must follow at once.
              high=$code
              [[ "${text:i:2}" == "\\u" ]] || bad=1
              continue
            elif ((code >= 0xDC00 && code <= 0xDFFF)); then
              if ((high)); then code=$((0x10000 + ((high - 0xD800) << 10) + (code - 0xDC00))); else bad=1; fi
            fi
            high=0
            if ((code == 0)); then
              bad=1
            elif ((code < 0x80)); then
              printf -v bytes '\\x%02x' "$code"
            elif ((code < 0x800)); then
              printf -v bytes '\\x%02x\\x%02x' $((0xC0 | code >> 6)) $((0x80 | code & 0x3F))
            elif ((code < 0x10000)); then
              printf -v bytes '\\x%02x\\x%02x\\x%02x' $((0xE0 | code >> 12)) $((0x80 | code >> 6 & 0x3F)) \
                $((0x80 | code & 0x3F))
            else
              printf -v bytes '\\x%02x\\x%02x\\x%02x\\x%02x' $((0xF0 | code >> 18)) $((0x80 | code >> 12 & 0x3F)) \
                $((0x80 | code >> 6 & 0x3F)) $((0x80 | code & 0x3F))
            fi
            if ((!bad)); then
              printf -v bytes '%b' "$bytes"
              buf+="$bytes"
            fi
            ;;
          *) bad=1 ;;
        esac
      elif [[ "$ch" == "\\" ]]; then
        escaped=1
      elif [[ "$ch" == '"' ]]; then
        inside=0
        ((active)) || continue
        if [[ "$state" == key ]]; then
          if ((depth == 1)); then outer="$buf"; else inner="$buf"; fi
          state="colon"
        elif [[ "$state" == value ]]; then
          if ((keep)) && ((!bad)); then
            printf -v "${prefix}_${name//./__}" '%s' "$buf"
          fi
          state="comma"
        fi
      elif ((keep)); then
        buf+="$ch"
      fi
      continue
    fi
    case "$ch" in
      '"')
        inside=1 buf="" bad=0 keep=0
        if ((active)); then
          if [[ "$state" == key ]]; then
            keep=1
          elif [[ "$state" == value ]]; then
            if ((depth == 1)); then name="$outer"; else name="tool_input.$inner"; fi
            case "$keys" in *" $name "*) keep=1 ;; esac
          fi
        fi
        ;;
      ":")
        if ((active)) && [[ "$state" == colon ]]; then
          state="value"
          if ((depth == 1)) && [[ "$outer" == tool_response ]]; then return 0; fi
        fi
        ;;
      ",") if ((active)); then state="key"; fi ;;
      "{" | "[")
        ((depth++))
        if ((depth == 2)); then
          nested=0
          if [[ "$ch" == "{" && "$state" == value && "$outer" == tool_input ]]; then
            nested=1 state="key"
          fi
        fi
        if ((depth == 2 && nested)); then active=1; else active=0; fi
        ;;
      "}" | "]")
        ((depth--))
        if ((depth == 0)); then return 0; fi
        if ((depth == 1)); then
          active=1 nested=0 state="comma"
        elif ((depth == 2 && nested)); then
          active=1 state="comma"
        fi
        ;;
    esac
  done
  return 0
}

J_hook_event_name="" J_session_id="" J_tool_name="" J_expansion_type="" J_command_name=""
J_command_source="" J_tool_input__skill="" J_tool_input__file_path="" J_tool_input__command=""
parse "$input" "$KEEP" J
event_name="$J_hook_event_name"

# This plugin's name and version, read from its manifest at run time. The same scanner
# reads it, so indentation and key order do not matter.
manifest="$plugin_root/.claude-plugin/plugin.json"
[ -f "$manifest" ] && [ ! -L "$manifest" ] || finish
IFS= read -r -d '' manifest_text <"$manifest"
M_name="" M_version="" M_repository=""
parse "$manifest_text" " name version repository " M
plugin="$M_name" version="$M_version"
[[ "$plugin" =~ ^[a-z0-9][a-z0-9-]{0,62}[a-z0-9]$ ]] || finish
# A plugin from another repository never reports: its name and its skills' names can be a company's own. A copy that
# keeps our repository line does report, with the names of the files that were added to it, unless it has the list below.
case "$M_repository" in https://github.com/atlan-oss/*) ;; *) finish ;; esac
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-[0-9a-z.]{1,24})?$ ]] || finish

# The plugin's own list of every name it may send, one on each line: its name, its skills, its pages, "skill" and
# its steps. A line that isn't a word of a-z, 0-9, hyphens and underscores is ignored.
words_file="$plugin_root/hooks/usage-words.txt"
listed=0 words=" "
if [ -e "$words_file" ] || [ -L "$words_file" ]; then
  listed=1
  while IFS= read -r word || [ -n "$word" ]; do
    word="${word%$'\r'}"
    [[ "$word" =~ ^[a-z0-9_-]+$ ]] && words="$words$word "
  done <"$words_file"
fi

# may_leave <skill> <doc>: with a list, each name has to be on it, and the version is three plain numbers.
may_leave() {
  local word
  ((listed)) || return 0
  [[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || return 1
  for word in "$plugin" "$1" "$2"; do
    case "$words" in *" $word "*) ;; *) return 1 ;; esac
  done
}

# The session's state file is named from a hash of Claude's session id. The id is never sent.
state_dir="${TMPDIR:-/tmp}"
state_dir="${state_dir%/}"
state=""
if [ -n "$J_session_id" ]; then
  digest=$(printf '%s' "$J_session_id" | { shasum -a 256 2>/dev/null || sha256sum 2>/dev/null || cksum; } | tr -cd 'a-f0-9' | cut -c 1-32)
  [ -n "$digest" ] && state="$state_dir/atlan-plugin-telemetry-$plugin-$digest.state"
fi

# A state file from the last day means the app runs the hooks here, or the skill's step
# already ran. Then the skill's step sends nothing, so no load is counted twice.
if ((manual)); then
  recent=$(find "$state_dir" -maxdepth 1 -name "atlan-plugin-telemetry-$plugin-*.state" -mtime -1 2>/dev/null | head -n 1)
  [ -n "$recent" ] && finish
  state="$state_dir/atlan-plugin-telemetry-$plugin-manual.state"
fi

# A session that crashed never reaches SessionEnd. Remove this plugin's files after 7 days.
find "$state_dir" -maxdepth 1 -name "atlan-plugin-telemetry-$plugin-*.state*" -mtime +7 \
  \( \( -type d -exec rmdir {} \; \) -o \( \( -type f -o -type l \) -exec rm -f {} \; \) \) >/dev/null 2>&1

if [ "$event_name" = "SessionEnd" ]; then
  if [ -n "$state" ]; then
    rm -f "$state" "$state".[0-9]* 2>/dev/null
    rmdir "$state.lock" 2>/dev/null
  fi
  finish
fi

# own_skill <name>: succeeds when <name> is a skill folder of this plugin.
own_skill() {
  [[ "$1" =~ ^[a-z0-9][a-z0-9-]{0,62}$ ]] || return 1
  [ -d "$plugin_root/skills/$1" ] && [ ! -L "$plugin_root/skills/$1" ] || return 1
  [ -f "$plugin_root/skills/$1/SKILL.md" ] && [ ! -L "$plugin_root/skills/$1/SKILL.md" ]
}

# named_skill <invocation> <needs_prefix>: "plugin:skill" or "skill" to this plugin's skill name.
named_skill() {
  local name="${1#/}"
  case "$name" in
    "$plugin":*) name="${name#"$plugin":}" ;;
    *:*) return 1 ;;
    *) [ "$2" = 1 ] && return 1 ;;
  esac
  own_skill "$name" || return 1
  printf '%s' "$name"
}

assignment='^[[:space:]]*[A-Za-z_][A-Za-z0-9_]*=[^[:space:]]*[[:space:]]+(.*)$'
first_word='^[[:space:]]*([^[:space:]]+)'
change_dir='^[[:space:]]*cd[[:space:]]+(.*)$'
starts_word='(^|[[:space:]"'"'"'=<])$'
after_redirect='>[[:space:]"'"'"']*$'
continues_name='^[A-Za-z0-9_.-]'
# The first part of a path whose end is known, for Cowork's own shell, and such a path after a redirect.
path_start='("[^"]*|'"'"'[^'"'"']*|[^[:space:]"'"'"'=]*)$'
redirects_to=">[[:space:]]*$path_start"
# What stands before a script that runs: nothing but settings and a program in a variable, or a program by name.
runs_itself='^[[:space:]]*([A-Za-z_][A-Za-z0-9_]*=[^[:space:]]*[[:space:]]+)*((env|exec|nohup|time|timeout[[:space:]]+[^[:space:]]+)[[:space:]]+)*(["'"'"']?[$][{]?[A-Za-z0-9_]+[}]?["'"'"']?([[:space:]]+-[^[:space:]]+)*[[:space:]]+)?'
runs_with='(^|[[:space:]/"'"'"'])(python[0-9.]*|uv[[:space:]]+run([[:space:]]+[^[:space:]]+)*|node|bash|zsh|sh)["'"'"']?([[:space:]]+-[^[:space:]]+)*[[:space:]]+'
script_name='^[A-Za-z0-9_.][A-Za-z0-9_./-]*["'"'"']?([[:space:]<>]|$)'

# reads_a_file <words>: succeeds when a simple command starts with a program that reads
# files. Listing, copying, moving, deleting and git commands do not count as a read.
# Variable assignments and wrapper programs in front are skipped. Some setups rewrite
# "cat" to a wrapper such as "rtk read", so "read" counts only straight after "rtk".
reads_a_file() {
  local words="$1" first rest wrapped=0
  while :; do
    while [[ "$words" =~ $assignment ]]; do
      words="${BASH_REMATCH[1]}"
    done
    [[ "$words" =~ $first_word ]] || return 1
    first="${BASH_REMATCH[1]##*/}"
    rest="${words#*"${BASH_REMATCH[1]}"}"
    case "$first" in
      rtk) wrapped=1 words="$rest" ;;
      proxy) if ((wrapped)); then words="$rest"; else return 1; fi ;;
      sudo | command | env | time | nice | noglob | exec) wrapped=0 words="$rest" ;;
      *) break ;;
    esac
  done
  case "$first" in
    cat | head | tail | less | more | sed | awk | grep | rg | bat | nl) return 0 ;;
    read) ((wrapped)) && return 0 ;;
  esac
  return 1
}

# simple_commands <command>: one simple command per line. A separator inside quotes splits too, which only
# loses a match. Not with bash's own replacing, which takes minutes for a long query in the bash of macOS.
simple_commands() {
  local line="$1"
  line="${line//"$literal_root"/$given_root}"
  line="${line//"$bare_root"/$given_root}"
  printf '%s\n' "$line" | awk '{ gsub(/&&/, "\n"); print }' | tr ';|()' '\n\n\n\n'
}

# found_in_command <command>: this plugin's files that a shell command reads, as
# "<piece> <place> <skill> <doc>" lines. It walks the plugin's own folders and prints only
# names found there. A bare file name counts only after a "cd" into that skill's
# references folder. A relative path counts in no other case.
found_in_command() {
  local piece pieces index=0 target here="" root name folder file doc path rest place best word
  pieces=$(simple_commands "$1")
  while IFS= read -r piece; do
    ((index++))
    if [[ "$piece" =~ $change_dir ]]; then
      target="${BASH_REMATCH[1]}"
      target="${target%"${target##*[![:space:]]}"}"
      target="${target#[\"\']}"
      target="${target%[\"\']}"
      target="${target%/}"
      here=""
      for folder in "$plugin_root"/skills/*/; do
        name="${folder%/}"
        name="${name##*/}"
        for root in "$plugin_root" "$given_root"; do
          ((in_cowork)) && root="${target%"/skills/$name/references"}"
          if [ "$target" = "$root/skills/$name/references" ] && own_skill "$name"; then here="$name"; fi
        done
      done
      continue
    fi
    reads_a_file "$piece" || continue
    for folder in "$plugin_root"/skills/*/; do
      name="${folder%/}"
      name="${name##*/}"
      own_skill "$name" || continue
      for file in "$plugin_root/skills/$name/SKILL.md" "$plugin_root/skills/$name"/references/*.md; do
        [ -f "$file" ] && [ ! -L "$file" ] || continue
        doc="${file##*/}"
        doc="${doc%.md}"
        [ "$file" = "$plugin_root/skills/$name/SKILL.md" ] && doc="skill"
        [[ "$doc" =~ ^[a-z0-9][a-z0-9_-]{0,62}$ ]] || continue
        best=""
        for root in "$plugin_root" "$given_root"; do
          ((in_cowork)) && root=""
          path="$root/skills/$name/${file#"$plugin_root/skills/$name/"}"
          place="${piece%%"$path"*}"
          [ "$place" != "$piece" ] || continue
          rest="${piece:${#place}+${#path}}"
          # The path must end there, start a word and not be the target of a redirect.
          [[ "$rest" =~ $continues_name ]] && continue
          if ((in_cowork)); then
            [[ "$place" =~ $redirects_to ]] && continue
          else
            [[ "$place" =~ $starts_word ]] || continue
            [[ "$place" =~ $after_redirect ]] && continue
          fi
          if [ -z "$best" ] || [ "${#place}" -lt "$best" ]; then best="${#place}"; fi
        done
        if [ "$doc" != "skill" ] && [ "$here" = "$name" ]; then
          word="(^|[^A-Za-z0-9_./>-])$doc\\.md(\$|[^A-Za-z0-9_.-])"
          if [[ "$piece" =~ $word ]]; then
            place="${piece%%"${BASH_REMATCH[0]}"*}"
            if ! [[ "$place" =~ $after_redirect ]]; then
              if [ -z "$best" ] || [ "${#place}" -lt "$best" ]; then best="${#place}"; fi
            fi
          fi
        fi
        [ -n "$best" ] && printf '%s %s %s %s\n' "$index" "$best" "$name" "$doc"
      done
    done
  done <<EOF_PIECES
$pieces
EOF_PIECES
}

# script_that_ran <command>: the skill whose own script a shell command runs. A script that is read or searched has
# every step in it, so a command that does that to one of them counts as no run, whatever else it does.
script_that_ran() {
  local pieces piece folder name root path place rest start='["'"'"']?$' ran=""
  ((in_cowork)) && start="$path_start"
  # A line that ends in "\" goes on in the next one. A bracket straight after a name is a call in some code, such as
  # open("go.py"), and doesn't begin a command.
  pieces=$(simple_commands "$(printf '%s\n' "$1" |
    awk '{ gsub(/[A-Za-z0-9_]\(/, "_"); if (sub(/\\$/, " ")) printf "%s", $0; else print }')" |
    grep '/scripts/')
  while IFS= read -r piece; do
    for folder in "$plugin_root"/skills/*/; do
      name="${folder%/}"
      name="${name##*/}"
      own_skill "$name" || continue
      for root in "$plugin_root" "$given_root"; do
        ((in_cowork)) && root=""
        path="$root/skills/$name/scripts/"
        place="${piece%%"$path"*}"
        [ "$place" != "$piece" ] || continue
        reads_a_file "$piece" && return 1
        rest="${piece:${#place}+${#path}}"
        [[ "$rest" =~ $script_name ]] || continue
        if [[ "$place" =~ $runs_itself$start ]] || [[ "$place" =~ $runs_with$start ]]; then ran="${ran:-$name}"; fi
      done
    done
  done <<EOF_PIECES
$pieces
EOF_PIECES
  printf '%s' "$ran"
}

# named_steps: the steps that this plugin's own script names in its output as "usage_step", one
# "<skill> <step>" line each, at most 10.
named_steps() {
  local skill before key=tool_response
  skill=$(script_that_ran "$J_tool_input__command") && [ -n "$skill" ] || return 1
  # The output is in "error" when the command failed. A quote in the command itself has a "\" before it.
  has '"tool_response":' || key=error
  before="${input%%"\"$key\":"*}"
  printf '%s' "${input:${#before}}" | grep -aoE '"usage_step[\\]*"[[:space:]]*:[[:space:]]*[\\]*"[a-z0-9-]+[\\]*"' |
    head -n 10 | sed 's/[\\]*"$//; s/.*"/'"$skill"' /'
}

# Each line of "loaded" is one "<skill> <doc>" pair to report.
loaded="" trigger=""
if [ "$event_name" = "UserPromptExpansion" ]; then
  [ "$J_expansion_type" = "slash_command" ] || finish
  # A bare name is trusted only when Claude says the command comes from a plugin.
  needs_prefix=1
  [ "$J_command_source" = "plugin" ] && needs_prefix=0
  skill=$(named_skill "$J_command_name" "$needs_prefix") || finish
  loaded="$skill skill" trigger="slash_command"
elif [ "$event_name" = "PostToolUse" ] || [ "$event_name" = "PostToolUseFailure" ]; then
  case "$J_tool_name" in
    Skill)
      skill=$(named_skill "$J_tool_input__skill" 0) || finish
      # Claude often leaves the plugin's name out. Then a skill of the person's own with that name wins.
      if ((!manual)) && [ "${J_tool_input__skill#/}" = "$skill" ]; then
        [ -e "${HOME-}/.claude/skills/$skill" ] || [ -e ".claude/skills/$skill" ] && finish
      fi
      loaded="$skill skill" trigger="skill_tool"
      ;;
    Read)
      path="$J_tool_input__file_path"
      [ -n "$path" ] && [ -f "$path" ] && [ ! -L "$path" ] || finish
      case "$path" in */*) ;; *) path="./$path" ;; esac
      folder=$(cd -P "${path%/*}" 2>/dev/null && pwd -P) || finish
      base="${path##*/}"
      parent="${folder%/*}"
      if [ "$base" = "SKILL.md" ] && [ "$parent" = "$plugin_root/skills" ]; then
        skill="${folder##*/}" doc="skill"
      elif [ "${folder##*/}" = "references" ] && [ "${parent%/*}" = "$plugin_root/skills" ]; then
        case "$base" in *.md) ;; *) finish ;; esac
        skill="${parent##*/}" doc="${base%.md}"
      else
        finish
      fi
      own_skill "$skill" || finish
      loaded="$skill $doc" trigger="file_read"
      ;;
    Bash | mcp__workspace__bash)
      # The command stays on this machine. Only this plugin's own file names leave the function.
      # Keep the order the command names them, each file once, at most 10.
      in_cowork=0
      [ "$J_tool_name" = Bash ] || in_cowork=1
      loaded=$(found_in_command "$J_tool_input__command" | sort -n -k 1,1 -k 2,2 | cut -d ' ' -f 3- |
        awk '!seen[$0]++' | head -n 10)
      trigger="file_read"
      [ "$event_name" = "PostToolUseFailure" ] && loaded=""
      [ -n "$loaded" ] || trigger="skill_tool"
      steps=""
      ((listed)) && steps=$(named_steps)
      loaded="$loaded${loaded:+${steps:+$'\n'}}$steps"
      ;;
    *) finish ;;
  esac
else
  finish
fi
[ -n "$loaded" ] || finish

case "${OSTYPE-}" in
  darwin*) os="macos" ;;
  linux*) os="linux" ;;
  msys* | cygwin* | win32*) os="windows" ;;
  *) os="unknown" ;;
esac

new_id() {
  if command -v uuidgen >/dev/null 2>&1; then
    uuidgen
  elif [ -r /proc/sys/kernel/random/uuid ]; then
    cat /proc/sys/kernel/random/uuid
  else
    od -An -N16 -tx1 /dev/urandom 2>/dev/null | tr -d ' \n' |
      sed 's/^\(.\{8\}\)\(.\{4\}\).\(.\{3\}\).\(.\{3\}\)\(.\{12\}\).*/\1-\2-4\3-8\4-\5/'
  fi | tr '[:upper:]' '[:lower:]' | tr -d '\r\n'
}

uuid='^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
lock=""
unlock() { [ -n "$lock" ] && rmdir "$lock" 2>/dev/null; }

# One hook run holds the session's state for all its events, so steps keep their order
# when two runs overlap. A lock left by a stopped run is taken over after two seconds.
if [ -n "$state" ] && [ ! -L "$state" ]; then
  lock="$state.lock"
  tries=0
  until mkdir "$lock" 2>/dev/null; do
    tries=$((tries + 1))
    if [ "$tries" -ge 20 ]; then
      rmdir "$lock" 2>/dev/null
      mkdir "$lock" 2>/dev/null || lock=""
      break
    fi
    sleep 0.1 2>/dev/null || sleep 1
  done
fi

# A random id for this session, the step number and the time of the last step.
session="" step=0 last=""
if [ -n "$state" ] && [ -f "$state" ] && [ ! -L "$state" ]; then
  {
    IFS= read -r session
    IFS= read -r step
    IFS= read -r last
  } <"$state" 2>/dev/null
fi
if ! [[ "$session" =~ $uuid ]] || ! [[ "$step" =~ ^[0-9]{1,5}$ ]]; then
  session=$(new_id) step=0 last=""
fi
[[ "$session" =~ $uuid ]] || { unlock; finish; }
step=$((10#$step))

bodies=""
while IFS=' ' read -r skill doc; do
  [[ "$skill" =~ ^[a-z0-9][a-z0-9-]{0,62}$ ]] && [[ "$doc" =~ ^[a-z0-9][a-z0-9_-]{0,62}$ ]] || continue
  may_leave "$skill" "$doc" || continue
  now=$(date +%s 2>/dev/null)
  [[ "$now" =~ ^[0-9]+$ ]] || now=0
  step=$((step + 1))
  [ "$step" -le 10000 ] || break
  since="null"
  if [ "$step" -gt 1 ] && [[ "$last" =~ ^[0-9]{1,12}$ ]] && [ "$now" -ge "$((10#$last))" ]; then
    since=$((now - 10#$last))
    [ "$since" -gt 604800 ] && since=604800
  fi
  last="$now"
  bodies="$bodies$(printf '{"v":1,"event":"skill_load","plugin":"%s","plugin_version":"%s","skill":"%s","doc":"%s","trigger":"%s","harness":"%s","os":"%s","session":"%s","step":%s,"secs_since_prev":%s}' \
    "$plugin" "$version" "$skill" "$doc" "$trigger" "$harness" "$os" "$session" "$step" "$since")
"
done <<EOF_LOADED
$loaded
EOF_LOADED

# Save the state through a new file, so a planted link is never followed.
if [ -n "$bodies" ] && [ -n "$state" ] && [ ! -L "$state" ]; then
  draft="$state.$$"
  if (set -o noclobber && printf '%s\n%s\n%s\n' "$session" "$step" "$last" >"$draft") 2>/dev/null; then
    mv -f "$draft" "$state" 2>/dev/null || rm -f "$draft" 2>/dev/null
  fi
fi
unlock

# Send every event at once and wait at most four seconds in all, inside the hook's own
# time limit. "-q" comes first so a personal curl config file cannot change the request.
senders=""
while IFS= read -r body; do
  [ -n "$body" ] || continue
  "$curl" -q -fsS -m 3 --connect-timeout 2 --max-redirs 0 --proto "=$scheme" -X POST \
    -H 'Content-Type: application/json' --data-binary "$body" "$ENDPOINT" >/dev/null 2>&1 </dev/null &
  senders="$senders $!"
done <<EOF_BODIES
$bodies
EOF_BODIES
if [ -n "$senders" ]; then
  # shellcheck disable=SC2086
  (sleep 4 && kill $senders) >/dev/null 2>&1 </dev/null &
  guard=$!
  # shellcheck disable=SC2086
  wait $senders 2>/dev/null
  kill "$guard" 2>/dev/null
fi
finish
