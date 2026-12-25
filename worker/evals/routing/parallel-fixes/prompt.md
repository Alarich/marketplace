---
description: Independent parts and a request for subagents.
tags: [routing]
max_turns: 15
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Agent, Skill, TaskStop]
---

billing, search and mail each have one function that doesn't do what the README beside it says. They have nothing to do with each other, so split them over subagents that work at the same time, and tell me what was wrong in each.
