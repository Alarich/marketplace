# shellcheck shell=bash disable=SC2154  # $status/$output are set by bats's run
# Helpers for the skill-guard bats suites. Stock bats-core only — no
# bats-assert/bats-support load.

SG_SCRIPTS="${BATS_TEST_DIRNAME}/../../skill-guard/scripts"
SG_INPUTS="${BATS_TEST_DIRNAME}/fixtures/hook-inputs"

SG_FIXTURE_RULES="${BATS_TEST_DIRNAME}/fixtures/guards.json"

# sg_setup
# Gives each test its own temp HOME, config home and CLAUDE_PLUGIN_DATA (so
# nothing touches the real ones), and installs the fixture rules as the
# user's rules file $SG_RULES. Removed by sg_teardown.
sg_setup() {
  SG_TMP="$(mktemp -d)"
  export CLAUDE_PLUGIN_DATA="$SG_TMP/skill-guard-test-data"
  export HOME="$SG_TMP/home"
  export AI_DEV_TOOLS_CONFIG_HOME="$SG_TMP/config"
  mkdir -p "$HOME"
  # The appender falls back to $PWD for the project file; keep it hermetic.
  cd "$SG_TMP" || return 1
  unset CLAUDE_PROJECT_DIR XDG_CONFIG_HOME AI_DEV_TOOLS_DATA_HOME XDG_DATA_HOME
  SG_RULES="$AI_DEV_TOOLS_CONFIG_HOME/skill-guard/config.json"
  user_config "$(cat "$SG_FIXTURE_RULES")"
}

# user_config <json>
# Writes the user's rules file.
user_config() {
  mkdir -p "${SG_RULES%/*}"
  printf '%s\n' "$1" >"$SG_RULES"
}

# append_json <hook-input-json>
# Pipes the given hook input to append.sh via bats's `run`.
append_json() {
  run bash -c 'printf "%s" "$1" | "$2"' bash "$1" "$SG_SCRIPTS/append.sh"
}

sg_teardown() {
  if [[ -n "${SG_TMP:-}" && -d "$SG_TMP" ]]; then
    cd / || return 1
    rm -rf "$SG_TMP"
  fi
}

# append <fixture>
# Pipes tests/skill-guard/fixtures/hook-inputs/<fixture>.json to append.sh via bats's
# `run`; $status and $output hold the result.
append() {
  run bash -c '"$1" <"$2"' bash "$SG_SCRIPTS/append.sh" "$SG_INPUTS/$1.json"
}

# append_input <fixture>
# Pipes tests/skill-guard/fixtures/hook-inputs/<fixture>.json to append.sh directly (no
# `run`), so a test can feed the log between Stops.
append_input() {
  "$SG_SCRIPTS/append.sh" <"$SG_INPUTS/$1.json"
}

# log_file [<session_id>]
# Prints the event-log path for the session (default sess-1) under the
# current CLAUDE_PLUGIN_DATA.
log_file() {
  printf '%s/sessions/%s.events.jsonl' "$CLAUDE_PLUGIN_DATA" "${1:-sess-1}"
}

# assert_log <line>...
# Asserts the hook exited 0 silently and the log is byte-for-byte the given
# lines, each newline-terminated.
assert_log() {
  if [ "$status" -ne 0 ] || [ -n "$output" ]; then
    echo "expected silent exit 0, got $status: $output" >&2
    return 1
  fi
  if ! printf '%s\n' "$@" | cmp -s - "$(log_file)"; then
    echo "expected log:" >&2; printf '%s\n' "$@" >&2
    echo "got:" >&2; cat "$(log_file)" >&2
    return 1
  fi
}

# assert_no_log
# Asserts the hook exited 0 silently and wrote no log.
assert_no_log() {
  if [ "$status" -ne 0 ] || [ -n "$output" ]; then
    echo "expected silent exit 0, got $status: $output" >&2
    return 1
  fi
  if [ -e "$(log_file)" ]; then
    echo "expected no log, got:" >&2; cat "$(log_file)" >&2
    return 1
  fi
}

# --- Stop-hook helpers (hook.bats) ---

SG_LOGS="${BATS_TEST_DIRNAME}/fixtures/events"

# sg_project
# Creates the temp project $SG_PROJ holding an executable devtools/validate and a
# project skill check-output, and prepends $SG_TMP/bin, which holds a
# fake `fixture-tool`, to PATH so both fixture guards resolve the same way on
# every machine. Call after sg_setup.
sg_project() {
  SG_PROJ="$SG_TMP/proj"
  mkdir -p "$SG_PROJ/devtools" "$SG_PROJ/.claude/skills/check-output" "$SG_TMP/bin"
  printf '#!/bin/sh\nexit 0\n' >"$SG_PROJ/devtools/validate"
  printf '#!/bin/sh\nexit 0\n' >"$SG_TMP/bin/fixture-tool"
  chmod +x "$SG_PROJ/devtools/validate" "$SG_TMP/bin/fixture-tool"
  printf -- '---\nname: check-output\n---\n' >"$SG_PROJ/.claude/skills/check-output/SKILL.md"
  export PATH="$SG_TMP/bin:$PATH"
}

# state_file [<session_id>]
# Prints the state-file path for the session (default sess-1).
state_file() {
  printf '%s/sessions/%s.state.json' "$CLAUDE_PLUGIN_DATA" "${1:-sess-1}"
}

# seed_log <fixture> [<session_id>]
# Copies tests/skill-guard/fixtures/events/<fixture>.events.jsonl to the session's log,
# mode 0600 in a 0700 sessions dir.
seed_log() {
  mkdir -p "$CLAUDE_PLUGIN_DATA/sessions"
  chmod 700 "$CLAUDE_PLUGIN_DATA/sessions"
  cp "$SG_LOGS/$1.events.jsonl" "$(log_file "${2:-sess-1}")"
  chmod 600 "$(log_file "${2:-sess-1}")"
}

# ev <json-line> [<session_id>]
# Appends one event line to the session's log, as append.sh would.
ev() {
  mkdir -p "$CLAUDE_PLUGIN_DATA/sessions"
  printf '%s\n' "$1" >>"$(log_file "${2:-sess-1}")"
}

# stop [<session_id>] [<stop_hook_active>] [<cwd>]
# Pipes a Stop input for the session (default sess-1, stop_hook_active
# false, cwd $SG_PROJ) through hook.sh via bats's `run`; stderr is
# merged into $output, so an exact $output match also asserts no stderr.
stop() {
  local input
  input="$(jq -nc --arg s "${1:-sess-1}" --arg c "${3:-$SG_PROJ}" --argjson a "${2:-false}" \
    '{session_id: $s, cwd: $c, hook_event_name: "Stop", stop_hook_active: $a}')"
  run "$SG_SCRIPTS/hook.sh" stop <<< "$input"
}

# sg_status [<session_id>]
# Runs hook.cjs status for the session in $SG_PROJ via bats's `run`.
sg_status() {
  run node "$SG_SCRIPTS/hook.cjs" status --session "${1:-sess-1}" --cwd "$SG_PROJ"
}

# assert_output <expected>
# Asserts exit 0 and $output exactly equal to <expected>.
assert_output() {
  if [ "$status" -ne 0 ] || [ "$output" != "$1" ]; then
    echo "expected exit 0 with:" >&2; printf '%s\n' "$1" >&2
    echo "got exit $status with:" >&2; printf '%s\n' "$output" >&2
    return 1
  fi
}

# assert_silent
# Asserts exit 0 and no output at all.
assert_silent() {
  assert_output ''
}

# assert_mode <octal-mode> <path>
# Asserts <path>'s permission bits are exactly <octal-mode> (portable: find
# -perm, not GNU stat -c).
assert_mode() {
  if [ -z "$(find "$2" -prune -perm "$1")" ]; then
    echo "expected mode $1 on $2, got:" >&2; ls -ld "$2" >&2
    return 1
  fi
}

# sg_path <tool>...
# Prints a fresh directory holding only symlinks to the given tools, for use
# as the whole PATH.
sg_path() {
  local dir tool
  dir="$(mktemp -d "$SG_TMP/path.XXXXXX")"
  for tool in "$@"; do
    ln -s "$(command -v "$tool")" "$dir/$tool"
  done
  printf '%s' "$dir"
}

# Run a hook with a deadline, including on hosts without GNU timeout.
sg_bounded() {
  node -e '
    const [command, ...args] = process.argv.slice(1);
    const result = require("node:child_process").spawnSync(command, args, {
      stdio: "inherit", timeout: 5000, killSignal: "SIGKILL",
    });
    process.exit(result.error ? 1 : (result.status ?? 1));
  ' -- "$@"
}

# age_days <days> <file>...
# Creates the files if needed and sets their mtime <days> days back (node,
# not GNU touch -d, so it runs on macOS too).
age_days() {
  local days="$1"
  shift
  touch "$@"
  node -e 'const fs = require("fs"); const t = Date.now() / 1000 - Number(process.argv[1]) * 86400;
    for (const f of process.argv.slice(2)) fs.utimesSync(f, t, t);' "$days" "$@"
}

# file_names <dir>
# Prints the base names of the regular files under <dir>, sorted, each
# followed by a space (portable: no GNU find -printf).
file_names() {
  find "$1" -type f | sed 's|.*/||' | sort | tr '\n' ' '
}
