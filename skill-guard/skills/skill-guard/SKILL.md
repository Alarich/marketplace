---
name: skill-guard
version: 0.1.0
description: Configure and manage skill-guard rules (guards) that remind the agent at turn end to run required steps after a skill is used. Use when the user wants to set up skill-guard, add or change a guard like "after /my-skill, always run devtools/validate", disable a guard, or when skill-guard says it is off because no config exists.
allowed-tools: Bash(node:*)
---

# skill-guard: configuring turn-end skill reminders

Skill Guard ships no rules. A user config or its legacy predecessor enables the plugin. In Copilot CLI, use `COPILOT_PLUGIN_ROOT` when the Claude compatibility variable is unavailable. The plugin root is two levels above this skill directory.

Stop checks resolve Bash requirements locally and consult Claude's installed-plugin index only for skill requirements that need a plugin lookup.

## Setup and configuration

Config lives at `<config home>/skill-guard/config.json` (default `~/.config/ai-dev-tools/skill-guard/config.json`; `skill-guard paths` prints it). See [references/configuration.md](references/configuration.md) for every key, guard fields, defaults, what to ask at setup, and a worked example. The agent reads and edits `config.json` itself: run `node "${CLAUDE_PLUGIN_ROOT}/bin/skill-guard" init`, edit `config.json` with the user's choices, then run `node "${CLAUDE_PLUGIN_ROOT}/bin/skill-guard" doctor`.

If `CLAUDE_PLUGIN_ROOT` is unavailable, the plugin root is two levels above this skill's real directory.

If `init` reports an active legacy `guards.json`, migrate its existing guards into `config.json` before editing the new configuration.

## Adding or changing a guard

1. Agree with the user on the guard name, `start` slash commands/skills, `require_after_change` steps, `block_until_required` transitions, and whether `enforce` should block turn end instead of reminding.
2. Read `<config home>/skill-guard/config.json` (or `<project>/.claude/skill-guards.json` for project-tier overrides) and edit the `"guards"` object directly.
3. Run `node "${CLAUDE_PLUGIN_ROOT}/bin/skill-guard" doctor` from the project root or use `/guard-status` to check configuration and requirement availability. The reports flag unavailable steps, which the guard leaves out.

Details on matching rules, requirement resolution and phase tracking: `docs/guards.md` in the plugin.
