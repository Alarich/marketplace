# shellcheck shell=bash
# tab-status — shared identity library.
#
# Bash hygiene rules (enforced by tests/tab-status/unit/test_lib_hygiene.sh):
#  - Library MUST NOT enable `set -e` / `set -u` / `set -o pipefail` at top
#    level. Calling scripts own their error handling.
#  - Library MUST NOT execute any code at source time — only define functions.
#  - All variables inside functions MUST be declared `local`.
#  - Public function names use prefixes: identity_, tally_, subrepo_, flasher_.
#    Internal helpers prefix with `_tabstatus_` to signal "do not call from
#    outside the lib."
#  - Every fallible internal call (kill, rm -f, mv, etc.) MUST be wrapped in
#    `|| true` (or use a pattern that always returns 0) so that callers running
#    under `set -e` are not aborted by routine failures.
#
# Test-only env mechanisms (intentionally not documented in the README):
#   TAB_STATUS_TTY + TAB_STATUS_TEST=1   — redirect OSC writes to a capture file.
#   TAB_STATUS_NO_DISCOVERY=1            — short-circuit _tabstatus_tty to /dev/null,
#                                          so production-default tests never walk
#                                          up to the developer's real terminal.
#   TAB_STATUS_PS_CMD, TAB_STATUS_STAT_CMD, TAB_STATUS_PROC_DIR — inspector
#                                          overrides for unit-testing discovery
#                                          against a fake process tree.
#
# Hooks have no controlling terminal as of Claude Code 2.1.139 (hooks now run
# under what is effectively setsid). _tabstatus_tty discovers the user's actual
# pts/ttys path by walking the parent process tree.

# Copilot sets both variable families. An enclosing Copilot shell can also
# launch Claude, whose own plugin data path must take precedence in that case.
_tabstatus_is_copilot() {
  [[ -n "${COPILOT_PLUGIN_DATA:-}" && "${CLAUDE_PLUGIN_DATA:-}" == "$COPILOT_PLUGIN_DATA" ]]
}

# _tabstatus_hook_vars [tool]
# Emit shell-quoted assignments for one JSON object. The fast path checks the
# whole object before emitting anything. Complex payloads go through jq once,
# and malformed or multiple inputs leave the hook with no session to act on.
_tabstatus_hook_vars() {
  if ! _tabstatus_is_copilot; then
    _tabstatus_hook_vars_fast && return 0
  fi
  _tabstatus_hook_vars_jq
}

# Set the entry script's hook variables without a subshell on the fast path.
_tabstatus_parse_hook() {
  if ! _tabstatus_is_copilot; then
    _tabstatus_hook_vars_fast assign && return 0
  fi
  local hook_vars
  hook_vars="$(_tabstatus_hook_vars_jq)" || return 1
  eval "$hook_vars"
}

_tabstatus_hook_vars_jq() {
  local in="${TAB_STATUS_HOOK_INPUT:-}"
  local copilot=false
  if _tabstatus_is_copilot; then
    copilot=true
  fi
  jq -rse --argjson copilot "$copilot" '
    select(length == 1 and (.[0] | type) == "object") | .[0] |
    def s: if . == null then "" elif type == "string" then . else tostring end;
    if $copilot then
      # PermissionRequest uses native names. PostToolUse uses Claude names.
      .session_id //= .sessionId |
      .tool_name //= ({
        bash:"Bash", powershell:"Bash", view:"Read", create:"Write", edit:"Edit",
        str_replace_editor:"Edit", apply_patch:"Edit", grep:"Grep", rg:"Grep",
        glob:"Glob", web_fetch:"WebFetch", web_search:"WebSearch",
        ask_user:"AskUserQuestion", update_todo:"TodoWrite", task:"Agent"
      }[.toolName // ""] // .toolName) |
      .tool_use_id //= (.toolCallId // .tool_call_id) |
      .tool_input //= (.toolInput // .toolArgs)
    else . end |
    "TAB_STATUS_SESSION_ID=\(.session_id | s | @sh)",
    "TS_TOOL=\(.tool_name | s | @sh)",
    "TS_TOOL_ID=\(.tool_use_id | s | @sh)",
    "TS_CWD=\(.cwd | s | @sh)",
    # A Glob pattern can name a folder. A Grep pattern is a regex.
    (.tool_name == "Grep") as $grep |
    "TS_SOURCE=\(((.tool_input | try (.file_path // .notebook_path // .path // (if $grep then null else .pattern end)) catch null) // .cwd) | s | @sh)",
    "TS_SKILL=\((try .tool_input.skill catch null) | s | @sh)"
  ' 2>/dev/null <<<"$in"
}

# Accept a bounded subset of JSON: a flat object with an optional flat
# tool_input object. ASCII strings need no decoding and duplicate keys go to jq,
# which uses the last occurrence. The bound keeps long inputs off the regex path.
_tabstatus_hook_vars_fast() {
  local in="${TAB_STATUS_HOOK_INPUT:-}" LC_ALL=C
  local ws=$'[ \t\r\n]*' key value seen='|' inner_seen='|' nested=0
  local sid="" tool="" tool_id="" cwd="" skill="" file_path="" notebook="" path="" pattern="" source_path=""
  local open="^${ws}\\{${ws}"
  local member="^\"([A-Za-z0-9_-]+)\"${ws}:${ws}"
  local str='([^"\\[:cntrl:]]*)'
  local scalar="^(\"${str}\"|true|false|null)${ws}"
  local end="^\\}${ws}" comma="^,${ws}"
  local raw

  (( ${#in} <= 4096 )) || return 1
  [[ "$in" != *[!$'\x01'-$'\x7f']* && "$in" =~ $open ]] || return 1
  in="${in:${#BASH_REMATCH[0]}}"
  if [[ "$in" =~ $end ]]; then
    in="${in:${#BASH_REMATCH[0]}}"
  else
    while :; do
      [[ "$in" =~ $member ]] || return 1
      key="${BASH_REMATCH[1]}"
      in="${in:${#BASH_REMATCH[0]}}"
      if (( nested )); then
        [[ "$inner_seen" != *"|${key}|"* ]] || return 1
        inner_seen="$inner_seen$key|"
      else
        [[ "$seen" != *"|${key}|"* ]] || return 1
        seen="$seen$key|"
      fi
      if [[ "$nested:$key" == 0:tool_input && "$in" =~ $open ]]; then
        in="${in:${#BASH_REMATCH[0]}}"
        if [[ "$in" =~ $end ]]; then
          in="${in:${#BASH_REMATCH[0]}}"
        else
          nested=1
          continue
        fi
      elif [[ "$in" =~ $scalar ]]; then
        raw="${BASH_REMATCH[1]}"
        value="${BASH_REMATCH[2]}"
        in="${in:${#BASH_REMATCH[0]}}"
        case "$nested:$key" in
          0:session_id|0:tool_name|0:tool_use_id|0:cwd|1:skill|1:file_path|1:notebook_path|1:path|1:pattern)
            [[ "$raw" == \"* ]] || return 1
            ;;
          0:tool_input) [[ "$raw" == null ]] || return 1 ;;
        esac
        case "$nested:$key" in
          0:session_id) sid="$value" ;;
          0:tool_name) tool="$value" ;;
          0:tool_use_id) tool_id="$value" ;;
          0:cwd) cwd="$value" ;;
          1:skill) skill="$value" ;;
          1:file_path) file_path="$raw" ;;
          1:notebook_path) notebook="$raw" ;;
          1:path) path="$raw" ;;
          1:pattern) pattern="$raw" ;;
        esac
      else
        return 1
      fi
      if [[ "$in" =~ $end ]]; then
        in="${in:${#BASH_REMATCH[0]}}"
        (( nested )) || break
        nested=0
        # The closed inner object was one top-level member.
        if [[ "$in" =~ $end ]]; then
          in="${in:${#BASH_REMATCH[0]}}"
          break
        fi
      fi
      [[ "$in" =~ $comma ]] || return 1
      in="${in:${#BASH_REMATCH[0]}}"
    done
  fi
  [[ -z "$in" ]] || return 1
  # A Glob pattern can name a folder. A Grep pattern is a regex.
  [[ "$tool" != Grep ]] || pattern=""
  raw="${file_path:-${notebook:-${path:-$pattern}}}"
  if [[ -n "$raw" ]]; then
    source_path="${raw#\"}"
    source_path="${source_path%\"}"
  else
    source_path="$cwd"
  fi
  # shellcheck disable=SC2034  # The entry scripts consume these fields.
  if [[ "${1:-}" == assign ]]; then
    printf -v TAB_STATUS_SESSION_ID '%s' "$sid"
    printf -v TS_TOOL '%s' "$tool"
    printf -v TS_SOURCE '%s' "$source_path"
    printf -v TS_SKILL '%s' "$skill"
    printf -v TS_CWD '%s' "$cwd"
    printf -v TS_TOOL_ID '%s' "$tool_id"
  else
    printf 'TAB_STATUS_SESSION_ID=%q TS_TOOL=%q TS_SOURCE=%q TS_SKILL=%q TS_CWD=%q TS_TOOL_ID=%q\n' \
      "$sid" "$tool" "$source_path" "$skill" "$cwd" "$tool_id"
  fi
}

# _tabstatus_strip_controls <out-var> <text>
# Sets <out-var> to <text> with every terminal control character replaced by
# a space: C0 (0x00-0x1F, which includes ESC and BEL), DEL (0x7F) and C1
# (U+0080-U+009F, UTF-8 C2 80-C2 9F), then collapses runs of spaces to one.
# Other UTF-8 (emoji, the U+00B7 separator) passes through. Pure bash, no fork.
_tabstatus_strip_controls() {
  local LC_ALL=C _ts_s="$2"
  _ts_s="${_ts_s//$'\xc2'[$'\x80'-$'\x9f']/ }"
  _ts_s="${_ts_s//[[:cntrl:]]/ }"
  while [[ "$_ts_s" == *"  "* ]]; do _ts_s="${_ts_s//  / }"; done
  printf -v "$1" '%s' "$_ts_s"
}

# _tabstatus_label <out-var> <text> [<max>]
# Sets <out-var> to a short, safe title label made from tool-supplied text:
# only ASCII letters, digits, space and `_ . : / -` survive, then it is capped
# at <max> characters (default 40) with a trailing `…` when cut.
_tabstatus_label() {
  local LC_ALL=C _ts_s="$2" _ts_max="${3:-40}"
  _ts_s="${_ts_s//[^A-Za-z0-9 _.:\/-]/}"
  while [[ "$_ts_s" == *"  "* ]]; do _ts_s="${_ts_s//  / }"; done
  _ts_s="${_ts_s# }"
  _ts_s="${_ts_s% }"
  if (( _ts_max <= 0 )); then
    _ts_s=""
  elif (( ${#_ts_s} > _ts_max )); then
    _ts_s="${_ts_s:0:_ts_max-1}"$'\xe2\x80\xa6'
  fi
  printf -v "$1" '%s' "$_ts_s"
}

# _tabstatus_session_id
# Echoes the hook payload's session_id, or empty. Entry scripts set
# TAB_STATUS_SESSION_ID via _tabstatus_hook_vars; when it is set (even empty)
# it is authoritative and no jq runs. Otherwise falls back to parsing
# $TAB_STATUS_HOOK_INPUT (direct library callers, tests).
_tabstatus_session_id() {
  if [[ -n "${TAB_STATUS_SESSION_ID+set}" ]]; then
    printf '%s' "$TAB_STATUS_SESSION_ID"
    return 0
  fi
  [[ -z "${TAB_STATUS_HOOK_INPUT:-}" ]] && return 0
  printf '%s' "$TAB_STATUS_HOOK_INPUT" | jq -r '.session_id // empty' 2>/dev/null || true
}

# _tabstatus_state_key
# Echoes the filename-safe session key (sanitised session_id), or empty when
# the payload carries no session_id.
_tabstatus_state_key() {
  local sid
  _tabstatus_state_key_into sid
  printf '%s' "$sid"
}

# _tabstatus_state_key_into <out-var>
# Same as _tabstatus_state_key but sets <out-var>; no fork when the entry
# script has already set TAB_STATUS_SESSION_ID.
_tabstatus_state_key_into() {
  local _ts_sid
  if [[ -n "${TAB_STATUS_SESSION_ID+set}" ]]; then
    _ts_sid="$TAB_STATUS_SESSION_ID"
  else
    _ts_sid="$(_tabstatus_session_id)"
  fi
  printf -v "$1" '%s' "${_ts_sid//[^A-Za-z0-9._-]/_}"
}

# _tabstatus_state_file <base-name>
# Echoes the per-session path for a state file: $CLAUDE_PLUGIN_DATA/<base>.<key>,
# or $CLAUDE_PLUGIN_DATA/<base> when there is no session_id. Echoes empty when
# CLAUDE_PLUGIN_DATA is unset — callers treat that as "no state, no-op" so a
# hook fired outside a plugin context never writes into the cwd.
_tabstatus_use_owned_plugin_data() {
  local data
  [[ -n "${CLAUDE_PLUGIN_DATA:-}" ]] || return 0
  data="$CLAUDE_PLUGIN_DATA"
  while [[ "$data" == */ ]]; do data="${data%/}"; done
  if _tabstatus_is_copilot; then
    if [[ "$data" == */../* || ! "$data" =~ ^/.*/plugin-data/([^/]+/tab-status|_direct/[0-9a-f]{64})$ ]]; then
      unset CLAUDE_PLUGIN_DATA
    fi
    return 0
  fi
  case "${data##*/}" in
    tab-status-*)
      if [[ "$data" == -* ]]; then CLAUDE_PLUGIN_DATA="./$data"; fi
      ;;
    *) unset CLAUDE_PLUGIN_DATA ;;
  esac
}

_tabstatus_state_file() {
  local base="$1"
  _tabstatus_use_owned_plugin_data
  [[ -z "${CLAUDE_PLUGIN_DATA:-}" ]] && return 0
  local key
  _tabstatus_state_key_into key
  printf '%s/%s%s' "$CLAUDE_PLUGIN_DATA" "$base" "${key:+.$key}"
}

# _tabstatus_normalize_tty <ps-tty-field>
# Maps a `ps -o tty` value to an absolute device path. Empty on `?`, `??`, or
# anything that does not match a known pattern. Pure: no side effects.
_tabstatus_normalize_tty() {
  local t="$1"
  case "$t" in
    ""|"?"|"??") return 0 ;;
    /dev/*)         printf '%s' "$t" ;;
    pts/*)          printf '/dev/%s' "$t" ;;
    ttys[0-9]*)     printf '/dev/%s' "$t" ;;
    tty[0-9]*|ttyS[0-9]*|hvc[0-9]*) printf '/dev/%s' "$t" ;;
    s[0-9]*)        printf '/dev/tty%s' "$t" ;;
    *)              return 0 ;;
  esac
}

# _tabstatus_proc_tty_nr <pid>
# Linux/WSL only. Reads /proc/<pid>/stat, parses field 7 (tty_nr) accounting
# for the parenthesised comm that may contain spaces. Echoes the tty_nr int,
# or empty on any failure. Honors $TAB_STATUS_PROC_DIR for test injection.
_tabstatus_proc_tty_nr() {
  local pid="$1"
  local proc_dir="${TAB_STATUS_PROC_DIR:-/proc}"
  local stat_file="$proc_dir/$pid/stat"
  [[ -r "$stat_file" ]] || return 0
  local content
  content="$(< "$stat_file")" 2>/dev/null || return 0
  [[ -z "$content" ]] && return 0
  # Strip everything up to and including the closing ')' of the comm field.
  local after="${content##*) }"
  [[ "$after" == "$content" ]] && return 0
  local state ppid pgrp session tty_nr _rest
  # Only tty_nr is used; the other fields are read to skip them.
  # shellcheck disable=SC2034
  read -r state ppid pgrp session tty_nr _rest <<<"$after"
  [[ "$tty_nr" =~ ^-?[0-9]+$ ]] || return 0
  printf '%s' "$tty_nr"
}

# _tabstatus_check_tty_nr <path> <shell-pid>
# Linux/WSL-only L3 kernel-state cross-check, factored out of _tabstatus_validate_tty
# so it can be unit-tested without the L0 ownership gate short-circuiting on
# non-root runners. Echoes "ok" when /proc/<shell-pid>/stat field 7 (tty_nr)
# decodes to the same major/minor as `stat -c '%t %T' <path>`, "tty_nr_mismatch"
# on disagreement, or empty when L3 inputs are unavailable (caller treats empty
# as "skipped, do not reject").
_tabstatus_check_tty_nr() {
  local path="$1" shell_pid="${2:-}"
  local proc_dir="${TAB_STATUS_PROC_DIR:-/proc}"
  [[ -n "$shell_pid" && -d "$proc_dir" ]] || return 0
  local tty_nr
  tty_nr="$(_tabstatus_proc_tty_nr "$shell_pid")"
  [[ -n "$tty_nr" && "$tty_nr" != 0 ]] || return 0
  local expected_major expected_minor
  expected_major=$(( (tty_nr >> 8) & 0xfff ))
  expected_minor=$(( (tty_nr & 0xff) | ((tty_nr >> 12) & 0xfff00) ))
  local stat_cmd="${TAB_STATUS_STAT_CMD:-stat}"
  local numbers raw_t raw_T actual_major actual_minor
  numbers="$("$stat_cmd" -L -c '%t %T' "$path" 2>/dev/null)" || return 0
  read -r raw_t raw_T <<< "$numbers"
  [[ "$raw_t" =~ ^[[:xdigit:]]+$ && "$raw_T" =~ ^[[:xdigit:]]+$ ]] || return 0
  actual_major=$((16#$raw_t))
  actual_minor=$((16#$raw_T))
  if (( actual_major != expected_major || actual_minor != expected_minor )); then
    printf 'tty_nr_mismatch'
  else
    printf 'ok'
  fi
}

# _tabstatus_validate_tty <candidate-path> [<shell-pid>]
# Echoes a reason marker on stdout — "ok" on pass, or one of
# {not_exist, not_chardev, not_writable, bad_owner, tty_nr_mismatch} on fail.
# Returns 0 on pass, 1 on fail. L0 checks (char-device, writable,
# owned-by-uid-or-root) always run; L3 runs when /proc is available and a
# shell pid is supplied.
_tabstatus_validate_tty() {
  local path="$1" shell_pid="${2:-}"
  [[ -e "$path" ]] || { printf 'not_exist'; return 1; }
  [[ -c "$path" ]] || { printf 'not_chardev'; return 1; }
  [[ -w "$path" ]] || { printf 'not_writable'; return 1; }
  if [[ ! -O "$path" ]]; then
    local stat_cmd="${TAB_STATUS_STAT_CMD:-stat}" owner
    if ! owner="$("$stat_cmd" -L -c '%u' "$path" 2>/dev/null)"; then
      owner="$("$stat_cmd" -L -f '%u' "$path" 2>/dev/null)" || owner=""
    fi
    [[ "$owner" == 0 ]] || { printf 'bad_owner'; return 1; }
  fi
  local l3
  l3="$(_tabstatus_check_tty_nr "$path" "$shell_pid")"
  if [[ "$l3" == "tty_nr_mismatch" ]]; then
    printf 'tty_nr_mismatch'
    return 1
  fi
  printf 'ok'
  return 0
}

# _tabstatus_discover_tty [<start-pid>]
# Walks the given pid (default $PPID) upward via
# `${TAB_STATUS_PS_CMD:-ps} -o tty= -o ppid= -o comm= -p <pid>`, capped at 16 hops.
# Uses the nearest terminal, preferring a shell PID only on that terminal.
# Echoes
# "<absolute-device-path> <pid-whose-tty-was-picked>", space-separated, or
# empty on failure. The pid is needed by the validator's L3 check.
# The start pid is optional; callers normally rely on the $PPID default.
# shellcheck disable=SC2120
_tabstatus_discover_tty() {
  local ps_cmd="${TAB_STATUS_PS_CMD:-ps}"
  local pid="${1:-$PPID}"
  local hops=0 IFS=$' \t'
  local fallback_path="" fallback_pid=""
  while [[ -n "$pid" && "$pid" != "0" && "$pid" != "1" && $hops -lt 16 ]]; do
    local line
    line="$("$ps_cmd" -o tty= -o ppid= -o comm= -p "$pid" 2>/dev/null)" || break
    if [[ -z "$line" ]]; then
      break
    fi
    local tty_field next_ppid comm_field
    read -r tty_field next_ppid comm_field <<< "$line"
    [[ "$next_ppid" =~ ^[0-9]+$ ]] || break
    local normalized
    normalized="$(_tabstatus_normalize_tty "$tty_field")"
    if [[ -n "$normalized" ]]; then
      [[ -z "$fallback_path" ]] && { fallback_path="$normalized"; fallback_pid="$pid"; }
      [[ "$normalized" == "$fallback_path" ]] || break
      # Normalize comm to basename so full-path forms (`/bin/bash`,
      # `/opt/homebrew/bin/zsh`) still match the shell allowlist. Leading dash
      # (`-bash`) marks a login shell and is preserved in the alternatives.
      local comm_base="${comm_field##*/}"
      case "$comm_base" in
        bash|zsh|fish|sh|dash|ksh|tcsh|csh|-bash|-zsh|-fish|-sh|-dash|-ksh)
          printf '%s %s' "$normalized" "$pid"
          return 0
          ;;
      esac
    fi
    pid="$next_ppid"
    hops=$((hops + 1))
  done
  if [[ -n "$fallback_path" ]]; then
    printf '%s %s' "$fallback_path" "$fallback_pid"
  fi
}

# _tabstatus_cache_key
# Echoes the cache key — session_id when available, $PPID otherwise.
_tabstatus_cache_key() {
  local key
  _tabstatus_state_key_into key
  if [[ -n "$key" ]]; then
    printf '%s' "$key"
  else
    printf '%s' "$PPID"
  fi
}

# Reads the record into dynamically scoped variables supplied by the caller.
# Older path-only entries miss and are replaced on the next discovery.
_tabstatus_cache_record() {
  local CLAUDE_PLUGIN_DATA="${CLAUDE_PLUGIN_DATA:-}"
  _tabstatus_use_owned_plugin_data
  [[ -n "${CLAUDE_PLUGIN_DATA:-}" ]] || return 1
  local cache key
  _tabstatus_state_key_into key
  cache="$CLAUDE_PLUGIN_DATA/.tty.${key:-$PPID}"
  [[ -f "$cache" ]] || return 1
  {
    IFS= read -r cached_path &&
      read -r cached_parent cached_pid cached_generation
  } 2>/dev/null < "$cache" || return 1
  [[ "$cached_path" == /dev/* && "$cached_parent" == "$PPID" &&
     "$cached_pid" =~ ^[1-9][0-9]*$ && "$cached_generation" =~ ^[0-9]+\.[0-9]+$ ]]
}

# _tabstatus_cache_read
# Echoes a cached, re-validated tty path, or empty on miss/stale.
# No-op when CLAUDE_PLUGIN_DATA is unset (don't pollute the cwd).
_tabstatus_cache_read() {
  local cached_path cached_parent cached_pid cached_generation
  _tabstatus_cache_record || return 0
  [[ ! -e "$CLAUDE_PLUGIN_DATA/.bad-tty.$cached_generation" ]] || return 0
  kill -0 "$cached_pid" 2>/dev/null || return 0
  local reason=""
  if [[ ! -d "${TAB_STATUS_PROC_DIR:-/proc}" ]]; then
    local discovered
    discovered="$(_tabstatus_discover_tty "$PPID")"
    [[ "${discovered% *}" == "$cached_path" ]] || return 0
    cached_pid=""
  fi
  # A newer controlling terminal on the hook's parent takes priority over
  # the PID that originally supplied the destination.
  if [[ -n "$cached_pid" && "$cached_pid" != "$PPID" ]]; then
    reason="$(_tabstatus_check_tty_nr "$cached_path" "$PPID")"
    [[ "$reason" != tty_nr_mismatch ]] || return 0
    if [[ "$reason" == ok ]]; then
      cached_pid=""
    fi
  fi
  if _tabstatus_validate_tty "$cached_path" "$cached_pid" >/dev/null 2>&1; then
    printf '%s' "$cached_path"
  fi
}

# _tabstatus_cache_write <path> <source-pid>
# Atomically writes <path> to the session's cache file. Prunes sibling
# `.tty.*` files older than 7 days. Silent on any failure.
# No-op when CLAUDE_PLUGIN_DATA is unset (don't pollute the cwd).
_tabstatus_cache_write() {
  local path="$1" source_pid="$2" CLAUDE_PLUGIN_DATA="${CLAUDE_PLUGIN_DATA:-}"
  _tabstatus_use_owned_plugin_data
  [[ -z "${CLAUDE_PLUGIN_DATA:-}" ]] && return 0
  local data="$CLAUDE_PLUGIN_DATA"
  mkdir -p "$data" 2>/dev/null || true
  local key
  key="$(_tabstatus_cache_key)"
  local cache="$data/.tty.$key"
  local generation="${BASHPID:-$$}.$RANDOM"
  local tmp="$cache.tmp.$generation"
  if printf '%s\n%s %s %s\n' "$path" "$PPID" "$source_pid" "$generation" 2>/dev/null > "$tmp"; then
    mv -f "$tmp" "$cache" 2>/dev/null || rm -f "$tmp" 2>/dev/null || true
  else
    rm -f "$tmp" 2>/dev/null || true
  fi
  # Prune stale siblings (best effort, never fails caller)
  find "$data" -maxdepth 1 \( -name '.tty.*' -o -name '.bad-tty.*' \) \
    -type f -mmin +10079 -delete 2>/dev/null || true
}

# A failed writer invalidates only its observed generation. Leaving a marker
# avoids deleting a replacement published by another hook in the meantime.
_tabstatus_cache_mark_failed() {
  local generation="$1"
  [[ -n "$generation" ]] || return 0
  : 2>/dev/null > "$CLAUDE_PLUGIN_DATA/.bad-tty.$generation" || true
}

# _tabstatus_cache_clear
# Removes the current session's cache file. Called from tab-clear.sh.
# No-op when CLAUDE_PLUGIN_DATA is unset.
_tabstatus_cache_clear() {
  local CLAUDE_PLUGIN_DATA="${CLAUDE_PLUGIN_DATA:-}"
  _tabstatus_use_owned_plugin_data
  [[ -z "${CLAUDE_PLUGIN_DATA:-}" ]] && return 0
  local data="$CLAUDE_PLUGIN_DATA"
  local key
  key="$(_tabstatus_cache_key)"
  rm -f "$data/.tty.$key" 2>/dev/null || true
}

# _tabstatus_prune_state
# Deletes per-session state files (and stray temp files) untouched for more
# than 7 days — sessions that ended without a /clear leave theirs behind.
# Called once per SessionStart. No-op when CLAUDE_PLUGIN_DATA is unset.
_tabstatus_prune_state() {
  local CLAUDE_PLUGIN_DATA="${CLAUDE_PLUGIN_DATA:-}"
  _tabstatus_use_owned_plugin_data
  [[ -z "${CLAUDE_PLUGIN_DATA:-}" ]] && return 0
  find "$CLAUDE_PLUGIN_DATA" -maxdepth 1 -type f \
    \( -name '.subrepo-cache*' -o -name '.flash-pid*' \
       -o -name '.flash-token.*' \
       -o -name '.flash-stage.*' -o -name '.discovery.log.tmp.*' \) \
    -mmin +10079 -delete 2>/dev/null || true
  # A generation marker can be replaced while find examines its old inode.
  # Only prune markers when publication uses the same lock.
  if _tabstatus_flasher_can_lock; then
    (
      exec 9<"$CLAUDE_PLUGIN_DATA" || exit 0
      _tabstatus_lock_fd 9 0.25 || exit 0
      find "$CLAUDE_PLUGIN_DATA" -maxdepth 1 -type f -name '.tally*' \
        -mmin +10079 -delete
    ) 2>/dev/null || true
    (
      exec 9>>"$CLAUDE_PLUGIN_DATA/.flash.lock" || exit 0
      _tabstatus_lock_fd 9 0.25 || exit 0
      find "$CLAUDE_PLUGIN_DATA" -maxdepth 1 -type f -name '.flash-current*' \
        -mmin +10079 -delete
    ) 2>/dev/null || true
  fi
}

# Acquire a lock on the caller's open file descriptor. The lock lasts until
# the owning subshell closes it. macOS ships Perl's flock but no flock CLI.
_tabstatus_lock_fd() {
  local timeout="${2:-2}"
  if command -v flock >/dev/null 2>&1; then
    flock -w "$timeout" "$1"
  else
    perl -MTime::HiRes=alarm -MFcntl=LOCK_EX -e '
      $SIG{ALRM} = sub { exit 1 };
      alarm($ARGV[0]);
      flock(STDIN, LOCK_EX) or exit 1;
    ' "$timeout" <&"$1"
  fi
}

# _tabstatus_debug_trace <hook-name> <cache-status> <picked-path> <validate-reason> <shell-pid>
# Appends one line to $CLAUDE_PLUGIN_DATA/.discovery.log when TAB_STATUS_DEBUG=1.
# No-op when CLAUDE_PLUGIN_DATA is unset — matches cache helpers, prevents
# cwd pollution by tests/hooks fired in unusual contexts.
_tabstatus_debug_trace() {
  [[ "${TAB_STATUS_DEBUG:-0}" == "1" ]] || return 0
  (
    _tabstatus_use_owned_plugin_data
    [[ -z "${CLAUDE_PLUGIN_DATA:-}" ]] && return 0
    local hook="$1" cache_status="$2" picked="$3" reason="$4" shell_pid="$5"
    local data="$CLAUDE_PLUGIN_DATA"
    mkdir -p "$data" || return 0
    local log="$data/.discovery.log"
    local ts sid
    ts="$(date -u +'%Y-%m-%dT%H:%M:%SZ' 2>/dev/null || true)"
    sid="$(_tabstatus_session_id)"
    [[ -z "$sid" ]] && sid="none"

    exec 9>>"$log.lock" || return 0
    _tabstatus_lock_fd 9 || return 0
    # Expire the idle log before append refreshes its modification time.
    if [[ -f "$log" ]]; then
      find "$log" -type f -mmin +10079 -delete || true
    fi
    printf '%s hook=%s ppid=%s session=%s cache=%s picked=%s valid=%s shell_pid=%s\n' \
      "$ts" "$hook" "$PPID" "$sid" "$cache_status" "${picked:-none}" "${reason:-none}" "${shell_pid:-none}" \
      >> "$log" || return 0
    # Keep the last 256 KiB once persistent logging exceeds 1 MiB.
    local log_size tmp
    log_size="$(wc -c < "$log")" || return 0
    if (( log_size > 1048576 )); then
      tmp="$(mktemp "$log.tmp.XXXXXXXX")" || return 0
      tail -c 262144 "$log" > "$tmp" && mv -f "$tmp" "$log" || rm -f "$tmp" || true
    fi
    return 0
  ) 2>/dev/null
}

# _tabstatus_tty
# Returns the destination path for OSC writes. Resolution order:
#   1. TAB_STATUS_NO_DISCOVERY=1 → /dev/null  (test-only opt-out)
#   2. TERM_PROGRAM=vscode → /dev/null  (VSCode integrated terminal)
#   3. TAB_STATUS_TTY + TAB_STATUS_TEST=1 → override path (test capture)
#   4. session cache hit + re-validates → cached path
#   5. discover via process-tree walk + validate → cache + return
#   6. anything else → /dev/null (silent no-op for callers)
#
# The VSCode short-circuit exists because the discovery walk lands on the
# pty host, and writing OSC 0 into it from a hook subprocess without a
# controlling terminal produced tab hangups. VSCode manages its own tab
# labels regardless, so silently skipping is strictly better there.
_tabstatus_tty() {
  local hook_name="${0:-unknown}"
  hook_name="${hook_name##*/}"
  hook_name="${hook_name%.sh}"

  if [[ "${TAB_STATUS_NO_DISCOVERY:-0}" == "1" ]]; then
    _tabstatus_debug_trace "$hook_name" "skip" "/dev/null" "no_discovery_env" ""
    printf '/dev/null'
    return 0
  fi

  if [[ "${TERM_PROGRAM:-}" == "vscode" ]]; then
    _tabstatus_debug_trace "$hook_name" "skip" "/dev/null" "vscode_terminal" ""
    printf '/dev/null'
    return 0
  fi

  if [[ -n "${TAB_STATUS_TTY:-}" && "${TAB_STATUS_TEST:-0}" == "1" ]]; then
    _tabstatus_debug_trace "$hook_name" "override" "$TAB_STATUS_TTY" "test_override" ""
    printf '%s' "$TAB_STATUS_TTY"
    return 0
  fi

  local cached
  cached="$(_tabstatus_cache_read)"
  if [[ -n "$cached" ]]; then
    _tabstatus_debug_trace "$hook_name" "hit" "$cached" "ok" ""
    printf '%s' "$cached"
    return 0
  fi

  local discovered path shell_pid reason
  discovered="$(_tabstatus_discover_tty)"
  if [[ -z "$discovered" ]]; then
    _tabstatus_debug_trace "$hook_name" "miss" "/dev/null" "no_tty_in_tree" ""
    printf '/dev/null'
    return 0
  fi
  path="${discovered% *}"
  shell_pid="${discovered##* }"
  reason="$(_tabstatus_validate_tty "$path" "$shell_pid" 2>/dev/null || true)"
  if [[ "$reason" == "ok" ]]; then
    local cached_path cached_parent cached_pid cached_generation marker
    if _tabstatus_cache_record && [[ "$path" == "$cached_path" && "$shell_pid" == "$cached_pid" ]]; then
      marker="$CLAUDE_PLUGIN_DATA/.bad-tty.$cached_generation"
      # BSD find rounds ages up to whole minutes, so there -2 means one minute.
      local window=-1
      [[ "$OSTYPE" != darwin* ]] || window=-2
      if [[ -f "$marker" && -n "$(find "$marker" -mmin "$window" -print 2>/dev/null)" ]]; then
        _tabstatus_debug_trace "$hook_name" "skip" "/dev/null" "recent_write_failure" "$shell_pid"
        printf '/dev/null'
        return 0
      fi
    fi
    _tabstatus_cache_write "$path" "$shell_pid"
    _tabstatus_debug_trace "$hook_name" "miss" "$path" "$reason" "$shell_pid"
    printf '%s' "$path"
  else
    _tabstatus_debug_trace "$hook_name" "miss" "/dev/null" "${reason:-unknown}" "$shell_pid"
    printf '/dev/null'
  fi
}

# _tabstatus_osc_write <title> [<path>]
# Writes the OSC 0 title frame for <title> to <path> (default: the path
# _tabstatus_tty resolves) without ever blocking the hook.
#
# A pty whose reader is gone — terminal tab closed, WSL window dropped,
# session resumed with `claude -c` from a different window — still exists
# as a writable char device owned by the user, so it passes every
# _tabstatus_validate_tty check, but write() on it never returns. Claude
# Code then waits out its hook timeout (5s per hooks.json; 600s by default)
# on EVERY tool call, which looks like the whole session hanging.
#
# The hook wrapper is best effort. The flasher uses the status-returning
# variant so it can stop after a missing, failed, or stalled destination.
#
# Every title passes through _tabstatus_strip_controls here, so no caller
# (tool names, skill names, project directory names, .git/HEAD content) can
# smuggle ESC, BEL or another control sequence to the terminal.
_tabstatus_osc_write() {
  local path="${2:-}"
  [[ -n "$path" ]] || path="$(_tabstatus_tty)"
  _tabstatus_osc_try_write "$1" "$path" || true
}

_tabstatus_osc_try_write() {
  local title path="$2" expected_device="${3:-}"
  [[ -n "$path" && "$path" != /dev/null ]] || return 1
  _tabstatus_strip_controls title "$1"

  local cached_path cached_parent cached_pid cached_generation generation=""
  if _tabstatus_cache_record && [[ "$path" == "$cached_path" ]]; then
    generation="$cached_generation"
  fi

  # A separate supervisor owns the timeout and cannot hold the hook's pipes
  # open. It finishes cleanup even when the calling hook is terminated.
  (
    trap '' HUP TERM
    if ! _tabstatus_osc_supervise "$title" "$path" "$expected_device"; then
      _tabstatus_cache_mark_failed "$generation"
      exit 1
    fi
  ) </dev/null >/dev/null 2>&1 &
  wait "$!"
}

_tabstatus_osc_supervise() {
  local title="$1" path="$2" expected_device="${3:-}"
  (
    # The supervisor keeps any frame lock. A blocked kernel write must not
    # retain it after the supervisor has timed out.
    exec 9>&-
    if [[ -n "$expected_device" ]]; then
      [[ -c "$path" ]] || exit 1
      exec 8> "$path" || exit 1
      local opened_device
      if [[ "$OSTYPE" == darwin* ]]; then
        opened_device="$(_tabstatus_darwin_tty_identity <&8)" || exit 1
      else
        opened_device="$(_tabstatus_tty_identity /dev/fd/8)" || exit 1
      fi
      [[ "$opened_device" == "$expected_device" ]] || exit 1
      printf '\033]0;%s\007' "$title" >&8
    else
      printf '\033]0;%s\007' "$title" > "$path"
    fi
  ) &
  local wpid=$!
  # Test seam, not a user knob. Accept only 1-99999: that rejects a malformed
  # export (which would abort a `set -e` caller in the arithmetic below), a
  # leading zero (read as octal), a value big enough to wrap the arithmetic,
  # and 0 (which would treat every healthy write as timed out).
  local waited=0 budget="${TAB_STATUS_WRITE_TIMEOUT_MS:-}"
  if [[ -n "$expected_device" ]]; then
    budget=250
  elif [[ ! "$budget" =~ ^[1-9][0-9]{0,4}$ ]]; then
    budget=1000
  fi
  # The first ten polls are 2 ms apart, so a healthy write returns within a
  # few ms; after that 10 ms steps keep the fork overhead of `sleep` from
  # stretching the budget on a wedged writer.
  local step=2 polls=0
  while kill -0 "$wpid" 2>/dev/null && (( waited < budget )); do
    (( polls++ < 10 )) || step=10
    local delay=0.002
    (( step == 2 )) || delay=0.010
    sleep "$delay" || break
    waited=$((waited + step))
  done
  if kill -0 "$wpid" 2>/dev/null; then
    # Disown first: otherwise bash reports the killed job on stderr
    # ("line N: 1234 Killed ...") and that noise surfaces as hook output.
    # Then SIGKILL rather than SIGTERM — the subshell is a bare printf with
    # nothing to clean up, and a writer wedged in an uninterruptible write
    # ignores TERM anyway. Never `wait` here; that would restore the block.
    disown "$wpid" 2>/dev/null || true
    kill -KILL "$wpid" 2>/dev/null || true
    return 1
  fi
  wait "$wpid"
}

_tabstatus_flasher_can_lock() {
  command -v flock >/dev/null 2>&1 || command -v perl >/dev/null 2>&1
}

_tabstatus_tty_identity() {
  local linux_format='%d:%i' bsd_format='%d:%i'
  # Linux devpts can reuse the inode number as well as the device number.
  # A character device's change time distinguishes its incarnations.
  if [[ -c "$1" ]]; then
    if [[ "$OSTYPE" == darwin* ]]; then
      _tabstatus_darwin_tty_identity "$1"
      return
    fi
    linux_format+=':%z'
    bsd_format+=':%c'
  fi
  stat -L -c "$linux_format" "$1" 2>/dev/null ||
    stat -L -f "$bsd_format" "$1" 2>/dev/null
}

# Darwin's descriptor namespace need not expose the opened device's metadata
# through a pathname. Check the descriptor itself before emitting a frame.
# Leave out the change time: devfs updates it on every write to the terminal.
_tabstatus_darwin_tty_identity() {
  perl -MFcntl=S_ISCHR -e '
    my @s = @ARGV ? stat($ARGV[0]) : stat(\*STDIN);
    exit 1 unless @s && S_ISCHR($s[2]);
    printf "%d:%d:%d\n", @s[0, 1, 6];
  ' -- "$@" 2>/dev/null
}

# A permission alert owns one immutable token. The current generation is
# replaced atomically. Each cleanup deletes only the unique token it saw,
# even if another hook publishes a replacement while cleanup is running.
_tabstatus_flasher_start() {
  local tty="$1" body="$2" key current stage record pending
  local generation frame deadline tty_identity tool="" tool_id="" previous="" sibling sibling_tool sibling_id
  [[ -n "$tty" && "$tty" != /dev/null ]] || return 0
  _tabstatus_use_owned_plugin_data
  [[ -n "${CLAUDE_PLUGIN_DATA:-}" ]] || return 0
  _tabstatus_flasher_can_lock || return 0
  tty_identity="$(_tabstatus_tty_identity "$tty")" || return 0
  if [[ -n "${TS_TOOL:-}" ]]; then printf -v tool '%q' "$TS_TOOL"; fi
  if [[ -n "${TS_TOOL_ID:-}" ]]; then printf -v tool_id '%q' "$TS_TOOL_ID"; fi
  _tabstatus_state_key_into key
  current="$CLAUDE_PLUGIN_DATA/.flash-current${key:+.$key}"
  mkdir -p "$CLAUDE_PLUGIN_DATA" 2>/dev/null || return 0
  stage="$(mktemp "$CLAUDE_PLUGIN_DATA/.flash-stage.XXXXXXXXXXXX" 2>/dev/null)" || return 0
  record="$CLAUDE_PLUGIN_DATA/.flash-token.${stage##*.}${key:+.$key}"
  if ! { printf '%s\n%s\n%s\n' "$tty" "$tool" "$tool_id" > "$stage" && mv -f "$stage" "$record"; } 2>/dev/null; then
    rm -f "$stage" 2>/dev/null || true
    return 0
  fi
  pending="$(mktemp "$CLAUDE_PLUGIN_DATA/.flash-stage.XXXXXXXXXXXX" 2>/dev/null)" || {
    rm -f "$record" 2>/dev/null || true
    return 0
  }
  if ! (
    printf '%s\n' "${record##*/}" > "$pending" || exit 1
    exec 9>>"$CLAUDE_PLUGIN_DATA/.flash.lock" || exit 1
    _tabstatus_lock_fd 9 2 || exit 1
    [[ -f "$record" ]] || exit 1
    { IFS= read -r previous < "$current"; } 2>/dev/null || true
    mv -f "$pending" "$current" || exit 1
    if [[ ! -f "$record" ]]; then
      if [[ -n "$previous" ]] && printf '%s\n' "$previous" > "$pending"; then
        mv -f "$pending" "$current"
      else
        rm -f "$current"
      fi
      exit 1
    fi
    if [[ -n "$tool_id$tool" ]]; then
      for sibling in "$CLAUDE_PLUGIN_DATA"/.flash-token.????????????"${key:+.$key}"; do
        [[ "$sibling" != "$record" && -f "$sibling" ]] || continue
        { IFS= read -r _ && IFS= read -r sibling_tool && IFS= read -r sibling_id; } 2>/dev/null < "$sibling" || continue
        if [[ ( -n "$tool_id" && "$sibling_id" == "$tool_id" ) ||
              ( -z "$tool_id$sibling_id" && "$sibling_tool" == "$tool" ) ]]; then
          rm -f "$sibling"
        fi
      done
    fi
  ) 2>/dev/null; then
    rm -f "$record" "$pending" 2>/dev/null || true
    return 0
  fi

  (
    trap 'rm -f "$record" 2>/dev/null || true' EXIT
    deadline=$((SECONDS + 3600))
    frame=🔴
    while (( SECONDS < deadline )) && [[ -f "$record" ]]; do
      (
        exec 9>>"$CLAUDE_PLUGIN_DATA/.flash.lock" || exit 1
        _tabstatus_lock_fd 9 2 || exit 1
        if [[ -z "$tool_id$tool" ]]; then
          IFS= read -r generation < "$current" || exit 1
          [[ "$generation" == "${record##*/}" ]] || exit 1
        fi
        [[ -f "$record" ]] || exit 1
        [[ "$(_tabstatus_tty_identity "$tty")" == "$tty_identity" ]] || exit 1
        if [[ -c "$tty" ]]; then
          _tabstatus_osc_try_write "$frame $body" "$tty" "$tty_identity"
        else
          _tabstatus_osc_try_write "$frame $body" "$tty"
        fi
      ) || break
      if [[ "$frame" == 🔴 ]]; then frame=⚪; else frame=🔴; fi
      sleep 1 || break
    done
  ) </dev/null >/dev/null 2>&1 &
}

# _tabstatus_flasher_drain <seconds>
# Waits for a frame that is already being written: its worker holds the lock.
_tabstatus_flasher_drain() {
  (
    exec 9>>"$CLAUDE_PLUGIN_DATA/.flash.lock" || exit 1
    _tabstatus_lock_fd 9 "$1"
  ) 2>/dev/null || true
}

# flasher_kill [tool [<cleared-var>]]
# Cancel the tokens visible for this session. Wait for in-flight frames
# before the caller writes a replacement title. Tool events only cancel
# their matching permission alert when the payload identifies the tool.
# Sets <cleared-var> to 1 when that left the session without any alert.
flasher_kill() {
  _tabstatus_use_owned_plugin_data
  [[ -n "${CLAUDE_PLUGIN_DATA:-}" ]] || return 0
  local key record tty requested_tool requested_id tool tool_id revoked=0
  printf -v tool '%q' "${TS_TOOL:-}"
  printf -v tool_id '%q' "${TS_TOOL_ID:-}"
  _tabstatus_state_key_into key
  for record in "$CLAUDE_PLUGIN_DATA"/.flash-token.????????????"${key:+.$key}"; do
    [[ -f "$record" ]] || continue
    if [[ "${1:-}" == tool ]]; then
      {
        IFS= read -r tty
        IFS= read -r requested_tool || requested_tool=""
        IFS= read -r requested_id || requested_id=""
      } 2>/dev/null < "$record" || continue
      if [[ -n "$requested_id" && -n "${TS_TOOL_ID:-}" ]]; then
        [[ "$requested_id" == "$tool_id" ]] || continue
      elif [[ -n "$requested_tool" && -n "${TS_TOOL:-}" ]]; then
        [[ "$requested_tool" == "$tool" ]] || continue
      fi
    fi
    if rm -f "$record" 2>/dev/null; then revoked=1; fi
  done
  (( revoked )) || return 0
  _tabstatus_flasher_drain 2
  [[ -n "${2:-}" ]] || return 0
  # Look again after the wait, so that of two tools finishing together at
  # least one sees that no alert is left.
  for record in "$CLAUDE_PLUGIN_DATA"/.flash-token.????????????"${key:+.$key}"; do
    [[ ! -f "$record" ]] || return 0
  done
  printf -v "$2" 1
}

# PostToolUse checks for tokens before doing per-session alert handling.
_tabstatus_flasher_any() {
  local CLAUDE_PLUGIN_DATA="${CLAUDE_PLUGIN_DATA:-}"
  _tabstatus_use_owned_plugin_data
  [[ -n "${CLAUDE_PLUGIN_DATA:-}" ]] || return 1
  local record
  for record in "$CLAUDE_PLUGIN_DATA"/.flash-token.*; do
    [[ -f "$record" ]] && return 0
  done
  return 1
}

# SessionStart and /clear cancel alerts inherited on the same terminal,
# including after a session ID change. One second covers a frame's 250 ms
# budget and leaves room for the hook's other waits within its 5 s limit.
flasher_kill_tty() {
  local target="$1" record tty revoked=0
  [[ -n "$target" && "$target" != /dev/null ]] || return 0
  _tabstatus_use_owned_plugin_data
  [[ -n "${CLAUDE_PLUGIN_DATA:-}" ]] || return 0
  for record in "$CLAUDE_PLUGIN_DATA"/.flash-token.*; do
    [[ -f "$record" ]] || continue
    { IFS= read -r tty < "$record"; } 2>/dev/null || continue
    if [[ "$tty" == "$target" ]] && rm -f "$record" 2>/dev/null; then
      revoked=1
    fi
  done
  if (( revoked )); then _tabstatus_flasher_drain 1; fi
}

# identity_project
# Echoes "<parent>/<basename>" derived lexically from $CLAUDE_PROJECT_DIR.
# Falls back to basename only when parent is "/". Empty when CLAUDE_PROJECT_DIR
# is unset.
identity_project() {
  local dir="${CLAUDE_PROJECT_DIR:-}"
  [[ -z "$dir" ]] && return 0
  # Strip trailing slashes (but keep "/")
  while [[ "${dir: -1}" == "/" && "${#dir}" -gt 1 ]]; do
    dir="${dir%/}"
  done
  local base parent
  base="${dir##*/}"
  parent="${dir%/*}"
  while [[ "$parent" == */ ]]; do parent="${parent%/}"; done
  if [[ -z "$parent" || "$parent" == "$dir" || "$dir" == "/$base" ]]; then
    printf '%s' "$base"
  else
    local pbase="${parent##*/}"
    printf '%s/%s' "$pbase" "$base"
  fi
}

# _tabstatus_read_head <git-dir>
# Internal. Reads HEAD from a .git directory (handles worktree pointer
# `gitdir: <path>` recursively). Echoes the branch name (`main`, `feat/x`)
# or `@<7-char-sha>` for detached. Echoes nothing for missing/empty/malformed.
# Never crashes.
_tabstatus_read_head() {
  local gitdir="$1"
  # If gitdir is a file, read `gitdir: <path>` and recurse
  local depth=0
  while [[ -f "$gitdir" && $depth -lt 5 ]]; do
    local line=""
    IFS= read -r line < "$gitdir" 2>/dev/null || true
    case "$line" in
      gitdir:*)
        local target="${line#gitdir:}"
        # Consume the separator and preserve whitespace in the path itself.
        target="${target# }"
        [[ -n "$target" ]] || return 0
        # Resolve relative to the directory containing the .git file
        if [[ "$target" != /* ]]; then
          local parent="."
          [[ "$gitdir" == */* ]] && parent="${gitdir%/*}"
          target="${parent:-/}/$target"
        fi
        gitdir="$target"
        ;;
      *)
        # Not a worktree pointer — give up
        return 0
        ;;
    esac
    depth=$((depth + 1))
  done
  [[ -d "$gitdir" ]] || return 0
  local head_file="$gitdir/HEAD"
  [[ -f "$head_file" ]] || return 0
  local content=""
  read -r content < "$head_file" 2>/dev/null || true
  # Trim trailing whitespace/newlines
  content="${content%"${content##*[![:space:]]}"}"
  [[ -z "$content" ]] && return 0
  case "$content" in
    "ref: refs/heads/"*)
      local branch="${content#ref: refs/heads/}" part rest
      case "$branch" in
        ""|/*|*/|*//*|*..*|*@\{*|*.|*[[:cntrl:]\ ~^:?*\[\\]*) return 0 ;;
      esac
      rest="$branch"
      while [[ -n "$rest" ]]; do
        part="${rest%%/*}"
        case "$part" in .*|*.lock) return 0 ;; esac
        [[ "$rest" == */* ]] || break
        rest="${rest#*/}"
      done
      printf '%s' "$branch"
      ;;
    *)
      if [[ "$content" =~ ^([0-9a-fA-F]{40}|[0-9a-fA-F]{64})$ ]]; then
        printf '@%s' "${content:0:7}"
      fi
      ;;
  esac
}

# identity_branch [<dir>]
# Echoes the branch (or `@<short-sha>`) for the given directory's .git, or
# empty if not a git repo / malformed HEAD. Defaults to $CLAUDE_PROJECT_DIR.
identity_branch() {
  local dir="${1:-${CLAUDE_PROJECT_DIR:-}}"
  [[ -z "$dir" ]] && return 0
  local gitdir="$dir/.git"
  [[ -e "$gitdir" ]] || return 0
  _tabstatus_read_head "$gitdir"
}

# identity_subrepo_path <path> [<path-out-var> <branch-out-var>]
# Echoes the sub-repo's relative path within $CLAUDE_PROJECT_DIR (e.g.
# "services/api"), or empty if the given path is not inside a sub-repo.
# With output variables, sets the path and branch without stripping newlines
# from a path. Empty outputs indicate no valid enclosing sub-repo.
identity_subrepo_path() {
  local path="$1"
  local project="${CLAUDE_PROJECT_DIR:-}"
  local _repo_path="" _repo_branch="" proj_canon prefix dir target hops=0
  if [[ -n "${2:-}" ]]; then
    printf -v "$2" '%s' ""
    printf -v "$3" '%s' ""
  fi
  [[ -z "$path" || -z "$project" || ( "$path" == /* && "$path" == "$project" ) ]] && return 0
  [[ "$path" == /* ]] || path="$project/$path"
  proj_canon="$(cd -P -- "$project" 2>/dev/null && printf '%s.' "$PWD")" || return 0
  proj_canon="${proj_canon%.}"
  prefix="${proj_canon%/}/"
  while [[ -L "$path" ]]; do
    (( hops < 40 )) || return 0
    target="$(readlink "$path" && printf '.')" || return 0
    target="${target%$'\n.'}"
    if [[ "$target" == /* ]]; then
      path="$target"
    else
      path="${path%/*}/$target"
    fi
    hops=$((hops + 1))
  done
  dir="$path"
  if [[ ! -d "$dir" ]]; then
    dir="${dir%/*}"
  fi
  while [[ -n "$dir" && ! -d "$dir" ]]; do dir="${dir%/*}"; done
  dir="$(cd -P -- "${dir:-/}" 2>/dev/null && printf '%s.' "$PWD")" || return 0
  dir="${dir%.}"
  case "$dir/" in
    "$prefix"*) : ;;
    *) return 0 ;;
  esac
  while [[ "$dir" != "/" && "$dir" != "$proj_canon" ]]; do
    if [[ -e "$dir/.git" ]]; then
      _repo_branch="$(_tabstatus_read_head "$dir/.git")"
      if [[ -n "$_repo_branch" ]]; then
        _repo_path="${dir#"$prefix"}"
        break
      fi
    fi
    dir="${dir%/*}"
    [[ -z "$dir" ]] && dir="/"
  done
  if [[ -n "${2:-}" ]]; then
    printf -v "$2" '%s' "$_repo_path"
    printf -v "$3" '%s' "$_repo_branch"
  else
    printf '%s' "$_repo_path"
  fi
  return 0
}

# identity_subrepo <path>
# Echoes "<sub-repo-relative-path>:<branch>" if the given path is inside
# a sub-repo of $CLAUDE_PROJECT_DIR. Empty otherwise. Callers that need
# separate values can use identity_subrepo_path with output variables.
identity_subrepo() {
  local sub_path branch
  identity_subrepo_path "$1" sub_path branch
  [[ -z "$sub_path" ]] && return 0
  printf '%s:%s' "$sub_path" "$branch"
}

_tabstatus_escape_tally_name() {
  local encoded="${2//%/%25}"
  encoded="${encoded//$'\t'/%09}"
  printf -v "$1" '%s' "${encoded//$'\n'/%0A}"
}

# tally_update <subrepo> <branch>
# Sets current = <subrepo>; insert/update touched[<subrepo>] in this
# session's tally. File format:
#   current<TAB><subrepo>
#   touched<TAB><subrepo><TAB><branch>     (one line per touched sub-repo)
# Delimiters in names are encoded in records with an -escaped tag.
# Atomic via temp+rename. On lock timeout, retain the visit for the next update.
# Where neither flock nor Perl is installed, concurrent counts are approximate.
tally_update() (
  local subrepo="$1" branch="$2" tally tmp="" tag s b out="" seen=0
  local original="$1" tag_suffix="" decoded pending_prefix pending known=$'\n'
  local drained=()
  _tabstatus_escape_tally_name subrepo "$original"
  [[ "$original" == "$subrepo" ]] || tag_suffix="-escaped"
  case "$branch" in *$'\t'*|*$'\n'*) return 0 ;; esac
  [[ -n "$subrepo" ]] || return 0
  tally="$(_tabstatus_state_file .tally)"
  [[ -n "$tally" ]] || return 0
  pending_prefix="$(_tabstatus_state_file .tally-pending)"
  mkdir -p -- "$CLAUDE_PLUGIN_DATA" 2>/dev/null || return 0
  trap 'if [[ -n "$tmp" ]]; then rm -f -- "$tmp" 2>/dev/null || true; fi' EXIT
  trap 'exit 0' HUP INT TERM
  if command -v flock >/dev/null 2>&1 || command -v perl >/dev/null 2>&1; then
    # Lock the directory itself so interruptions cannot leave stale lockfiles.
    { exec 9< "$CLAUDE_PLUGIN_DATA"; } 2>/dev/null || return 0
    if ! _tabstatus_lock_fd 9 2 2>/dev/null; then
      tmp="$(mktemp -- "$tally.tmp.XXXXXXXX" 2>/dev/null)" || return 0
      pending="$pending_prefix.${tmp##*.}"
      if printf '%s\t%s\t%s\n' "touched$tag_suffix" "$subrepo" "$branch" 2>/dev/null > "$tmp" &&
        mv -f -- "$tmp" "$pending" 2>/dev/null; then
        tmp=""
      fi
      return 0
    fi
  fi
  if [[ -e "$tally" || -L "$tally" ]]; then
    [[ -f "$tally" && ! -L "$tally" ]] || return 0
    {
      while IFS=$'\t' read -r tag s b; do
        [[ -n "$s" ]] || continue
        case "$tag" in
          touched) _tabstatus_escape_tally_name decoded "$s" ;;
          touched-escaped) decoded="$s" ;;
          *) continue ;;
        esac
        if [[ "$decoded" == "$subrepo" ]]; then
          b="$branch"
          seen=1
        fi
        known="$known$decoded"$'\n'
        out="$out$tag"$'\t'"$s"$'\t'"$b"$'\n'
      done
    } 2>/dev/null < "$tally" || return 0
  fi
  (( seen )) || out="${out}touched$tag_suffix"$'\t'"$subrepo"$'\t'"$branch"$'\n'
  known="$known$subrepo"$'\n'
  for pending in "$pending_prefix".????????; do
    [[ -f "$pending" && ! -L "$pending" ]] || continue
    { IFS=$'\t' read -r tag s b < "$pending"; } 2>/dev/null || continue
    [[ -n "$s" ]] || continue
    case "$tag" in
      touched) _tabstatus_escape_tally_name decoded "$s" ;;
      touched-escaped) decoded="$s" ;;
      *) continue ;;
    esac
    if [[ "$known" != *$'\n'"$decoded"$'\n'* ]]; then
      out="$out$tag"$'\t'"$s"$'\t'"$b"$'\n'
      known="$known$decoded"$'\n'
    fi
    drained+=("$pending")
  done
  tmp="$(mktemp -- "$tally.tmp.XXXXXXXX" 2>/dev/null)" || return 0
  if printf 'current%s\t%s\n%s' "$tag_suffix" "$subrepo" "$out" 2>/dev/null > "$tmp" &&
    [[ ! -d "$tally" && ! -L "$tally" ]] &&
    mv -f -- "$tmp" "$tally" 2>/dev/null; then
    tmp=""
    if (( ${#drained[@]} )); then rm -f -- "${drained[@]}" 2>/dev/null || true; fi
  fi
)

# _tabstatus_tally_read
# Internal. Echoes "<n-others>\t<current>" from this session's tally, where
# n-others counts touched sub-repos other than current. Empty when there is
# no tally.
_tabstatus_tally_read() {
  local tally tag s b cur="" n=0 names=$'\n'
  tally="$(_tabstatus_state_file .tally)"
  [[ -n "$tally" && -f "$tally" && ! -L "$tally" ]] || return 0
  while IFS=$'\t' read -r tag s b; do
    case "$tag" in
      current) _tabstatus_escape_tally_name cur "$s" ;;
      current-escaped) cur="$s" ;;
      touched)
        if [[ -n "$s" ]]; then
          _tabstatus_escape_tally_name s "$s"
          names="$names$s"$'\n'
        fi
        ;;
      touched-escaped) if [[ -n "$s" ]]; then names="$names$s"$'\n'; fi ;;
    esac
  done 2>/dev/null < "$tally" || return 0
  while IFS= read -r s; do
    if [[ -n "$s" && "$s" != "$cur" ]]; then n=$((n + 1)); fi
  done <<< "$names"
  cur="${cur//%0A/$'\n'}"
  cur="${cur//%09/$'\t'}"
  printf '%s\t%s.' "$n" "${cur//%25/%}"
}

# tally_format_suffix
# Echoes " (+N)" (with leading space) when N>0 sub-repos OTHER than current
# are touched, empty otherwise.
tally_format_suffix() {
  _tabstatus_tally_suffix "$(_tabstatus_tally_read)"
}

_tabstatus_tally_suffix() {
  local n="${1%%$'\t'*}"
  if [[ "$n" =~ ^[0-9]+$ ]] && (( n > 0 )); then
    printf ' (+%s)' "$n"
  fi
}

# _tabstatus_tally_current <snapshot>
# Internal. Echoes "<current>:<branch>" from the snapshot, re-reading branch
# from disk. Echoes empty if tally absent or current is empty.
_tabstatus_tally_current() {
  local project="${CLAUDE_PROJECT_DIR:-}" rec="$1" cur
  [[ -n "$rec" ]] || return 0
  cur="${rec#*$'\t'}"
  cur="${cur%.}"
  [[ -z "$cur" ]] && return 0
  # Re-read branch from disk so a checkout in the sub-repo is reflected
  local branch
  branch="$(_tabstatus_read_head "$project/$cur/.git")"
  [[ -n "$branch" ]] || return 0
  printf '%s:%s' "$cur" "$branch"
}

# identity_compose <state-icon> [activity]
# Echoes the full composed title:
#   <ICON> <PROJECT> · <BRANCH-OR-SUBREPO>[(+N)] [· <ACTIVITY>]
# Separator is U+00B7 MIDDLE DOT flanked by single ASCII spaces.
# No truncation — emits the full string regardless of length.
identity_compose() {
  local icon="$1" activity="${2:-}"
  local project rec subrepo branch suffix tail
  project="$(identity_project)"
  rec="$(_tabstatus_tally_read)"
  subrepo="" suffix=""
  if [[ -n "$rec" ]]; then
    subrepo="$(_tabstatus_tally_current "$rec")"
    suffix="$(_tabstatus_tally_suffix "$rec")"
  fi
  if [[ -n "$subrepo" ]]; then
    tail="$subrepo"
  else
    branch="$(identity_branch "${CLAUDE_PROJECT_DIR:-}")"
    tail="$branch"
  fi
  local title="$icon"
  if [[ -n "$project" ]]; then
    title="$title $project"
  fi
  if [[ -n "$tail" ]]; then
    title="$title"$' \xc2\xb7 '"$tail$suffix"
  else
    # No branch and no sub-repo (e.g. project not in git) — still show suffix
    # if tally has data (defensive; usually empty).
    [[ -n "$suffix" ]] && title="$title$suffix"
  fi
  if [[ -n "$activity" ]]; then
    title="$title"$' \xc2\xb7 '"$activity"
  fi
  printf '%s' "$title"
}
