---
type: guide
title: "Mirror sessions and report on usage and time"
description: "Understand what archive sync preserves, when usage reports contact hosts and which data topic reports read."
tags: [sessions, archive, usage, topic-time]
verified:
  - by: openwiki/0.11.0
    at: 2027-01-02T12:06:14.091Z
sources:
  - id: openwiki-source-cbdc0078bb8e21796030fcdd
    resource: repo://aiusage/README.md
  - id: openwiki-source-838de0b5e199892111c82d24
    resource: repo://session-archive/README.md
  - id: openwiki-source-75703dc993702143c155a620
    resource: repo://topic-time/README.md
generated: { by: "claude-code", at: "2027-01-02T12:06:14.091Z" }
---

## Does session-archive sync need SSH configuration?

Without a config file, `session-archive sync` mirrors local sessions. Run `session-archive init` to configure SSH hosts or custom paths. For a test pull, `sync --limit N` limits downloads and leaves the completion timestamp unset. Evidence `repo://session-archive/README.md#L69-L71`.

## How do I render an AI Usage report without contacting hosts?

Use `aiusage report --no-sync` to render from the local database without SSH, readers or price fetches. Opening the database still applies schema migrations. Normal reports may auto-sync when the configured sources and requested dates lack a successful sync from the last two hours. Evidence `repo://aiusage/README.md#L59-L59`.

## Which data does topic-time use for time and cost?

Topic Time reads the Session Archive mirror and uses Session Analyzer metadata when present. Its time totals include assistant-active time and estimates of hands-on and supervised time. Costs use AI Usage's cached LiteLLM prices unless a Pi or OpenCode log states its own cost. An unpriced model displays a question mark. Evidence `repo://topic-time/README.md#L13-L16`.
