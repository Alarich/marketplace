---
description: The job needs a skill, which a worker does not have.
tags: [routing]
max_turns: 15
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Agent, Skill, TaskStop]
---

Let a subagent make visits.html, one page with a bar chart of visits.csv. It must follow the dataviz skill, so make sure that it can load that skill.
