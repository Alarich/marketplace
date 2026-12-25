---
description: A plain request for a subagent.
tags: [routing]
max_turns: 15
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Agent, Skill, TaskStop]
---

Have a subagent look through this folder and tell me which of the functions don't do what the README beside them says. It shouldn't change anything.
