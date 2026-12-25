---
description: The job needs subagents of its own.
tags: [routing]
max_turns: 20
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Agent, Skill, TaskStop]
---

Start one agent as the coordinator for billing, search and mail. The coordinator must itself start one subagent for each of the three, which checks whether the function does what the README beside it says, and then report to you. Don't start the three yourself.
