---
type: guide
title: "Choose, install and update a plugin"
description: "Find public plugin names, supported clients and live or copied installation paths."
tags: [plugins, install, codex, copilot, claude]
verified:
  - by: openwiki/0.11.0
    at: 2027-01-02T12:41:06.151Z
sources:
  - id: openwiki-source-09160a15c85836458c6d2077
    resource: repo://.claude-plugin/marketplace.json
  - id: openwiki-source-8ee61ab3d636be99196d3c6c
    resource: repo://agent-defaults/README.md
  - id: openwiki-source-2e424ce6c8d48f82b581a051
    resource: repo://docs/release-checklist.md
  - id: openwiki-source-23775c3de52f3ab95a13cb8b
    resource: repo://README.md
generated: { by: "claude-code", at: "2027-01-02T12:41:06.151Z" }
---

## Choose by task and client

Use `aiusage` for token and cost reports, `session-archive` to mirror sessions, `session-analyzer` for command and quality analysis, and `topic-time` for time by topic. The analyzer and topic tool read the archive. Use `github-report` for activity tied to a GitHub login. `gitlab-report` does the same for GitLab, but is archived and no longer developed. Evidence `repo://README.md#L53-L60` and `repo://.claude-plugin/marketplace.json#L37-L66`.

Use `drive-backup` for versioned file backups, `ccc` to start or resume interactive sessions, `review` for review workflows, `autocleanup` for temporary Bash files and `report` for standalone HTML. The install name `report` maps to the `html-report/` folder. Evidence `repo://README.md#L61-L66` and `repo://.claude-plugin/marketplace.json#L12-L25` and `repo://.claude-plugin/marketplace.json#L32-L36` and `repo://.claude-plugin/marketplace.json#L67-L76`.

Use `openwiki-onboarding` for question-based project guides, exact-text fallback and model-free PR checks, `devtools-kit` to set up repository checks, `agent-defaults` for general workflow rules and `skill-guard` for private workflow guards. These work in Claude Code, Copilot CLI and Codex. The catalog's `worker` agent is Claude Code only. Evidence `repo://README.md#L53-L70`.

## Register and install in the active client

Register `https://github.com/alarich/marketplace` once per client under marketplace name `ai-dev-tools`. For an AI Usage install, use `/plugin marketplace add https://github.com/alarich/marketplace` and `/plugin install aiusage@ai-dev-tools` in Claude Code. In Copilot CLI use `copilot plugin marketplace add https://github.com/alarich/marketplace` and `copilot plugin install aiusage@ai-dev-tools`. In Codex use `codex plugin marketplace add https://github.com/alarich/marketplace` and `codex plugin add aiusage@ai-dev-tools`. Substitute the catalog name of the plugin you want. Evidence `repo://README.md#L5-L28` and `repo://.claude-plugin/marketplace.json#L1-L5`.

To set up a whole machine with the original installer, run `agent-defaults/bin/agent-setup install` from a clone. The installer checks each external download against a locked hash. Evidence `repo://agent-defaults/README.md#L21-L21` and `repo://agent-defaults/README.md#L57-L57`.

On POSIX, run `agent-defaults/bin/agent-setup sync --eval` from the release checkout to update detected clients and run two paid probes each. Use `agent-defaults/bin/agent-setup doctor` to check without installing. Evidence `repo://agent-defaults/README.md#L61-L61`.

Start a new session and check the active client's `plugin list`. Codex hooks require trust in `/hooks` after install and when an update changes them. Ask the agent to invoke the installed skill, or call the tool from its checkout when using a shell. Plugin installation leaves the shell's `PATH` as it was. Evidence `repo://README.md#L29-L36`.

## Refresh a local clone in Codex, Claude Code or Copilot CLI

Register the absolute path of your checkout in place of the hosted URL. Claude Code and Copilot CLI read the clone live. Codex copies the plugin on install, so repeat `codex plugin add NAME@ai-dev-tools` to pick up source edits. Evidence `repo://README.md#L88-L90`.

## Upgrade an installed hosted version

In Claude Code run `/plugin marketplace update ai-dev-tools` then `/plugin update NAME@ai-dev-tools`. For Copilot CLI use `copilot plugin marketplace update ai-dev-tools` then `copilot plugin update NAME@ai-dev-tools`. In Codex run `codex plugin marketplace upgrade ai-dev-tools`, which also upgrades installed plugins from this marketplace. Check the version after upgrading and trust changed Codex hooks again when applicable. Evidence `repo://README.md#L29-L30` and `repo://docs/release-checklist.md#L22-L26`.

The [catalog table](../../README.md#plugins) links to the original plugin READMEs and shows supported clients.
