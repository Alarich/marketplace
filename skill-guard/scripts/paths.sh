# shellcheck shell=bash
# Sourced by the skill-guard hooks. Sets SG_RULES (the user's rules file) and
# SG_DATA (where session logs live), resolving the config and data homes the
# same way as the other ai-dev-tools plugins and scripts/config.cjs. No
# subshells: the hooks run on every tool call.

# Only marketplace overrides expand the current user's home. Preserve spaces.
sg_absolute() {
  sg_abs="$1"
  if [[ "${2:-}" != xdg ]]; then
    case "$sg_abs" in
      \~) sg_abs="$sg_home" ;;
      \~/*) sg_abs="${sg_home:+$sg_home/${sg_abs#??}}" ;;
    esac
  fi
  case "$sg_abs" in /*) ;; *) sg_abs= ;; esac
}

sg_paths() {
  local config_home data_home base sg_home
  # Unlike $HOME, ~ falls back to the account's home, as Node does.
  sg_home=~
  sg_absolute "${AI_DEV_TOOLS_CONFIG_HOME:-}"
  config_home="$sg_abs"
  if [ -z "$config_home" ]; then
    sg_absolute "${XDG_CONFIG_HOME:-}" xdg
    base="${sg_abs:-${sg_home:+$sg_home/.config}}"
    config_home="${base:+$base/ai-dev-tools}"
  fi
  # An empty HOME and no absolute home to use instead: stay off.
  [ -n "$config_home" ] || return 0
  sg_absolute "${AI_DEV_TOOLS_DATA_HOME:-}"
  data_home="$sg_abs"
  if [ -z "$data_home" ]; then
    sg_absolute "${XDG_DATA_HOME:-}" xdg
    base="${sg_abs:-${sg_home:+$sg_home/.local/share}}"
    data_home="${base:+$base/ai-dev-tools}"
  fi
  SG_CONFIG="$config_home/skill-guard/config.json"
  SG_LEGACY_RULES="$config_home/skill-guard/guards.json"
  if [ -f "$SG_CONFIG" ]; then
    SG_RULES="$SG_CONFIG"
  elif [ -f "$SG_LEGACY_RULES" ]; then
    SG_RULES="$SG_LEGACY_RULES"
  else
    SG_RULES="$SG_CONFIG"
  fi
  SG_DATA="${data_home:+$data_home/skill-guard}"
  # Copilot hooks get each CLAUDE_ path with an equal COPILOT_ one. A CLAUDE_ path
  # alone or with another value belongs to Claude Code started from Copilot.
  SG_COPILOT="${COPILOT_CLI:-}"
  if [[ ( -n "${CLAUDE_PLUGIN_ROOT:-}" && "${COPILOT_PLUGIN_ROOT:-}" != "$CLAUDE_PLUGIN_ROOT" ) ||
        ( -n "${CLAUDE_PLUGIN_DATA:-}" && "${COPILOT_PLUGIN_DATA:-}" != "$CLAUDE_PLUGIN_DATA" ) ]]; then
    SG_COPILOT=
  fi
  # Codex hooks get each CLAUDE_ path with an equal unprefixed one.
  if [[ "$SG_COPILOT" != 1 && -n "${PLUGIN_ROOT:-}" && -n "${PLUGIN_DATA:-}" &&
        "$PLUGIN_ROOT" == "${CLAUDE_PLUGIN_ROOT:-}" && "$PLUGIN_DATA" == "${CLAUDE_PLUGIN_DATA:-}" ]]; then
    SG_CODEX=1
  fi
  local inherited="${CLAUDE_PLUGIN_DATA:-}"
  if [[ "$SG_COPILOT" == 1 ]]; then
    inherited="${COPILOT_PLUGIN_DATA:-}"
  fi
  if [[ "$inherited" == /* ]]; then
    local sg_plugin_data_base="$inherited"
    while [[ "$sg_plugin_data_base" == */ ]]; do
      sg_plugin_data_base="${sg_plugin_data_base%/}"
    done
    sg_plugin_data_base="${sg_plugin_data_base##*/}"
    case "$sg_plugin_data_base" in
      skill-guard-*|skill-guard) SG_DATA="$inherited" ;;
    esac
  fi
  [ -n "$SG_DATA" ] || SG_RULES=''
}

# shellcheck disable=SC2034  # read by the scripts that source this file
SG_CONFIG='' SG_LEGACY_RULES='' SG_RULES='' SG_DATA='' SG_COPILOT='' SG_CODEX=''
sg_paths
