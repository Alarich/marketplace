---
type: guide
title: "Maintain the marketplace and its wiki"
description: "Find CLI entrypoints, handle partial provider data, protect private files and refresh durable wiki guidance."
tags: [development, privacy, wiki, providers]
verified:
  - by: openwiki/0.11.0
    at: 2027-01-02T12:06:14.091Z
sources:
  - id: openwiki-source-115b2dad781e2a2c5b5a980d
    resource: repo://docs/architecture.md
  - id: openwiki-source-16b97cbfa50dd2e922fba80e
    resource: repo://docs/openwiki.md
  - id: openwiki-source-916397224a8b9f8ae4345205
    resource: repo://docs/privacy.md
  - id: openwiki-source-84fb54b5f97060304329d689
    resource: repo://docs/providers.md
generated: { by: "claude-code", at: "2027-01-02T12:06:14.091Z" }
---

## Where do plugin commands and repository checks live?

A public plugin's primary executable is in its own `bin/` directory. Put additional behavior behind a subcommand unless its README explains why it needs a separate executable. Repository checks live under `devtools/validate.d/` with shared helpers under `devtools/lib/`. Evidence `repo://docs/architecture.md#L7-L9`.

## What happens when an optional provider is unavailable?

An unavailable optional provider emits a warning and is skipped. Reports use the local data available, so some work may be missing. Explicitly requested providers fail with a targeted error if unavailable. Evidence `repo://docs/providers.md#L16-L22`.

## Where should private config and session data go?

Keep real settings and runtime state in the external config and data homes. Public fixtures are synthetic. Keep SQLite databases, generated reports and raw session archives out of Git. The public audit and Gitleaks inspect the raw Git index as well as the working tree. Evidence `repo://docs/privacy.md#L3-L5` and `repo://docs/privacy.md#L19-L21` and `repo://docs/privacy.md#L24-L26`.

## When can I skip refreshing the marketplace wiki?

Run `devtools/wiki check` first. Skip the refresh if it exits 0 with zero issues and no new or changed durable behavior needs documenting. On parallel branches, workers record changes to documented behavior, and the integrator refreshes once per merge batch. Cite durable ranges and avoid drafts, version lines and dated status. Evidence `repo://docs/openwiki.md#L9-L13`.

## Which sources should I use for the wiki and snapshot?

Tracked first-party code and docs are in scope by default. The opt-out `.openwikiignore` filters out local and secret data along with noisy sources. The full-text snapshot selects tracked non-hidden Markdown and omits the generated wiki and its maintenance guide. Evidence `repo://docs/openwiki.md#L7-L7` and `repo://docs/openwiki.md#L28-L28`.

See the [wiki maintenance guide](../../docs/openwiki.md) for the full refresh and snapshot commands.
