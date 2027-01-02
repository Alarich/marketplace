---
type: guide
title: "Marketplace quickstart"
description: "Find the right marketplace guide for installation, first use, troubleshooting or releasing changes."
tags: [marketplace, quickstart]
verified:
  - by: openwiki/0.11.0
    at: 2027-01-02T12:06:14.091Z
sources:
  - id: openwiki-source-c57ed165012643493e1b1b05
    resource: repo://docs/tool-development.md
  - id: openwiki-source-23775c3de52f3ab95a13cb8b
    resource: repo://README.md
generated: { by: "claude-code", at: "2027-01-02T12:06:14.091Z" }
---

The `ai-dev-tools` marketplace lists self-contained plugins by public install name and supported client. The catalog links to each plugin's original README. Evidence `repo://README.md#L1-L7` and `repo://README.md#L51-L70` and `repo://docs/tool-development.md#L29-L31`.

## Start with your task

| I want to | Read |
| --- | --- |
| Pick a plugin for usage, sessions, reporting, backups or workflow automation | [Choose by task and client](plugins/install.md#choose-by-task-and-client) |
| Install in Claude Code, Copilot CLI or Codex | [Register and install](plugins/install.md#register-and-install-in-the-active-client) |
| Pick up a local edit or update a hosted install | [Refresh a local clone](plugins/install.md#refresh-a-local-clone-in-codex-claude-code-or-copilot-cli) or [upgrade a hosted version](plugins/install.md#upgrade-an-installed-hosted-version) |
| Set config or data paths, initialize reports, or set up a timer or guard | [Configure plugins and prepare their data](plugins/configure.md) |
| Diagnose a missing hook, stale install or incomplete analyzer index | [Diagnose plugin and report problems](operations/troubleshoot.md) |
| Validate, rehearse and publish a plugin change | [Validate and release a plugin change](operations/release.md) |
| Mirror sessions or report on usage and time | [Mirror sessions and report on usage and time](plugins/session-data.md) |
| Set up repository checks, reviewers, workers or backups | [Set up development checks, reviewers and backup workflows](plugins/workflows.md) |
| Maintain the wiki, find development commands or check source scope | [Maintain the marketplace and its wiki](operations/maintain.md) |

## Find exact details

For a focused question such as `Codex local clone plugin refresh`, search with `openwiki_search` and read the complete matching section with `openwiki_read`. Check the cited README lines for the exact command. Use the linked pages directly when those tools are unavailable and the original docs or the verified snapshot for omitted details.
