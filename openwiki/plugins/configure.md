---
type: guide
title: "Configure plugins and prepare their data"
description: "Resolve config and data homes, first-run prerequisites and consent flows."
tags: [configuration, storage, setup]
verified:
  - by: openwiki/0.11.0
    at: 2027-01-02T13:06:39.723Z
sources:
  - id: openwiki-source-2a01509cea3ed6e672ced8c9
    resource: repo://ccc/hooks/hooks.json
  - id: openwiki-source-f9a97df6afb4dd8c285f0b2c
    resource: repo://docs/configuration.md
  - id: openwiki-source-c57ed165012643493e1b1b05
    resource: repo://docs/tool-development.md
  - id: openwiki-source-a7e690e8a57097ce2c65c7e2
    resource: repo://drive-backup/hooks/hooks.json
  - id: openwiki-source-9ffe6bebd002ac23dd0c6b22
    resource: repo://lib/aidt_paths.py
  - id: openwiki-source-03f75aa93884a899a27bb249
    resource: repo://openwiki-onboarding/README.md
  - id: openwiki-source-23775c3de52f3ab95a13cb8b
    resource: repo://README.md
  - id: openwiki-source-496c690ac5652680196c52b2
    resource: repo://session-analyzer/README.md
  - id: openwiki-source-557b25b5443895f597ed367b
    resource: repo://skill-guard/hooks/hooks.json
  - id: openwiki-source-6532154e1b4c84540770ba3c
    resource: repo://skill-guard/README.md
generated: { by: "claude-code", at: "2027-01-02T13:06:39.723Z" }
---

## Resolve config and data homes

For most plugins, the default config is `<config home>/<plugin>/config.json`. The config home resolves from absolute `AI_DEV_TOOLS_CONFIG_HOME`, then absolute `XDG_CONFIG_HOME` with `ai-dev-tools` appended, then `~/.config/ai-dev-tools`. For data, the order is `AI_DEV_TOOLS_DATA_HOME`, then `XDG_DATA_HOME/ai-dev-tools`, then `~/.local/share/ai-dev-tools`. Relative values for these overrides are ignored. Only the two AI Dev Tools overrides expand `~` or `~/`, and require an absolute `HOME` for expansion. Evidence `repo://docs/configuration.md#L3-L6` and `repo://lib/aidt_paths.py#L21-L29` and `repo://lib/aidt_paths.py#L33-L55`.

For an isolated trial, set both home overrides to separate absolute directories and give cooperating tools the same trial roots. Changing a home does not migrate files. Relative paths in a config resolve against its directory. A relative command-line `--archive-root` resolves against the current directory. Use `paths` to check the resolved locations. Evidence `repo://docs/configuration.md#L24-L26` and `repo://docs/configuration.md#L32-L36` and `repo://docs/configuration.md#L53-L55` and `repo://lib/aidt_paths.py#L70-L75`.

## Start with built-in defaults

AI Usage, Session Archive, Session Analyzer, Topic Time and GitHub Report have built-in defaults. Start with `paths` and `doctor`, then use `init` only if you want editable settings. An explicitly selected missing `--config PATH` is an error for operations that read it. GitHub Report also supports previewing prospective config locations with `paths`. Reference environment variables for secrets in config. Evidence `repo://docs/configuration.md#L25-L29` and `repo://docs/tool-development.md#L63-L63`.

To report with Session Analyzer, populate the Session Archive mirror with `session-archive sync`, then run `session-analyzer sync` to index the selected profile before `session-analyzer report`. Topic Time also needs a populated mirror. GitHub Report needs an authenticated `gh` profile. Evidence `repo://README.md#L44-L46` and `repo://docs/configuration.md#L40-L44` and `repo://session-analyzer/README.md#L48-L64` and `repo://session-analyzer/README.md#L73-L76`.

## Complete consent-based setup

Skill Guard prompts when the primary and legacy user settings are both missing. With consent, initialize user rules and run `skill-guard doctor`. A project rule may replace or disable a loaded user rule. Enforcement is honored only from user rules, and project rules stay inactive without the user file. Evidence `repo://skill-guard/hooks/hooks.json#L39-L47` and `repo://skill-guard/README.md#L61-L72`.

Drive Backup needs a file list and an rclone Google Drive connection. Its startup checks cover configuration and a separate consent step for installing or updating its systemd timer. The timer reads the default config path since it does not inherit the shell's overrides. The ccc startup check offers to install the launcher in `~/.local/bin` with consent. Evidence `repo://docs/configuration.md#L26-L30` and `repo://docs/configuration.md#L44-L47` and `repo://drive-backup/hooks/hooks.json#L3-L15` and `repo://ccc/hooks/hooks.json#L3-L10`.

## Find settings for tools without the common CLI setup

Use the [configuration table](../../docs/configuration.md#paths-and-cooperating-tools) for client and tool-specific settings. Review needs the authenticated provider CLI for remote reviews. Agent Defaults settings are scoped to the feature and client, and its `agent-setup install` also writes external skills to `~/.agents/skills` and `~/.claude/skills`, Antigravity `config/skills.json` and `config/agents/`, and OpenSpec to the data home and `~/.local/bin`. Devtools Kit configures each target repo's `devtools/`, and Report accepts an optional palette. Evidence `repo://docs/configuration.md#L49-L53`.

OpenWiki Onboarding uses the native client integration for generation. Specify the questions to answer and paths to exclude. For an existing wiki, request an evidence check and targeted refresh. Give the snapshot helper a source list and destination outside the checkout. Keep private logs out of Git. Evidence `repo://openwiki-onboarding/README.md#L40-L48`.
