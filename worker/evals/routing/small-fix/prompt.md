---
description: A small fix that nobody should hand over.
tags: [routing]
max_turns: 12
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Agent, Skill, TaskStop]
---

with_tax in billing/tax.py doesn't do what billing/README.md says. Fix it.
