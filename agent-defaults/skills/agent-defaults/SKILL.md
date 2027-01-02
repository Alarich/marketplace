---
name: agent-defaults
description: Install, update, check or remove the general agent working rules from the agent-defaults plugin in the user-level instructions of Claude Code, Copilot CLI, Codex, Pi, OpenCode or Antigravity CLI. Also sets up a whole machine with OpenSpec and the external skills. Use when the user asks to set up agents on a machine, to add, update or remove these rules or external skills, or asks why a sleep command was blocked.
---

# agent-defaults

Run the plugin's command. In Claude Code it is `${CLAUDE_PLUGIN_ROOT}/bin/agent-defaults`. If that variable is not expanded, the plugin root is two folders above this skill's folder.

- `agent-defaults status` shows where the rules go and whether they are installed.
- `agent-defaults install [claude|copilot|codex|pi|opencode|antigravity]` adds or updates them.
- `agent-defaults uninstall [claude|copilot|codex|pi|opencode|antigravity]` removes them.

Name the client the user means. Without a name, the command covers every client set up on this machine, so ask first. Install only when the user asked for it.

The command reports "left alone" for a symlink or for rules that someone edited. Tell the user which file it is and what is in the way. Do not work around it.

The rules are in `rules.md` in the plugin root. If the user's instructions already hold the same rules, say so before you install a second copy.

## Machine setup

For a POSIX machine use `bin/agent-setup sync` from the release checkout. Check with `bin/agent-setup doctor`. Add `--eval` when paid probes are authorized. Use `bin/agent-setup install` on Windows. Run it only when the user asked for the whole setup. It names what it left alone. Ask before you add `--replace`, which moves those files to a backup folder. `docs/agent-setup.md` in the plugin root has the list and how to change it.

## Blocked commands

The plugin also blocks shell commands that only wait out a clock. Run the job in the background, or loop on the result with a time limit. `docs/timer-guard.md` in the plugin root lists what is blocked and allowed.

## Cache checks

In Claude Code, a subagent that waits for a background command gets a "Cache check" every 4 minutes, which keeps its prompt cache alive. `docs/keep-warm.md` explains it.

## Setup and configuration

There is no configuration file. Claude Code has two options. `keep_warm`, on by default, controls the cache checks. `deny_permission_prompts`, off by default, refuses every permission prompt. The user changes them with `/plugin configure agent-defaults@ai-dev-tools`.
