---
description: Somebody else's unfinished change breaks the check.
tags: [jobs]
max_turns: 20
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Agent, Skill, TaskStop]
---

Hand this whole job to one subagent of the type worker:worker with exactly the task below, wait for it, and pass on its report. Don't do any of the work yourself and add nothing to the task.

total() in cart.py must also subtract the discount. Correct it and run ./check.
