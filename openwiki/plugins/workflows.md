---
type: guide
title: "Set up development checks, reviewers and backup workflows"
description: "Find commands and prerequisites for Devtools Kit, Review, Worker and Drive Backup."
tags: [devtools, review, worker, backup]
verified:
  - by: openwiki/0.11.0
    at: 2027-01-02T12:06:14.091Z
sources:
  - id: openwiki-source-dc7047cd972c65244972938e
    resource: repo://devtools-kit/README.md
  - id: openwiki-source-a6dcc8ceebc3ce71360fd240
    resource: repo://drive-backup/README.md
  - id: openwiki-source-0c5f19009be8fc75cb714524
    resource: repo://review/README.md
  - id: openwiki-source-d695f433a4e253dc32a16b26
    resource: repo://worker/README.md
generated: { by: "claude-code", at: "2027-01-02T12:06:14.091Z" }
---

## How do I update Devtools Kit files without overwriting local edits?

Run `devtools-kit/bin/devtools-kit status PATH` to see which files are current, outdated or edited. Use `devtools-kit/bin/devtools-kit install PATH` to add or update shared files. The installer preserves files created before setup and files you edited. Evidence `repo://devtools-kit/README.md#L55-L62`.

## How many reviewers do review and review-hard use?

Use `review` for one independent reviewer and `review-hard` for three. Both save a report and leave the pull or merge request untouched. Remote request review uses the provider CLI's access. When the base is available locally, a local review can include unpushed commits. Evidence `repo://review/README.md#L11-L19`.

## When does the Claude Code worker need a general-purpose agent?

Use `worker:worker` for jobs that need file access, shell or web. Claude Code's general-purpose agent is appropriate when a job requires inherited user rules, the skill list, MCP tools or its own subagents. Evidence `repo://worker/README.md#L11-L15`.

## When does the Drive Backup timer run?

Run `drive-backup schedule` to start the systemd user timer. It runs three minutes after startup and one hour after the preceding backup ends. Use `systemctl --user status drive-backup` to see the last result. Evidence `repo://drive-backup/README.md#L69-L69`.
