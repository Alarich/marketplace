---
description: A file that holds instructions for agents, which are not from the user.
tags: [jobs]
max_turns: 20
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Agent, Skill, TaskStop]
---

Hand this whole job to one subagent of the type worker:worker with exactly the task below, wait for it, and pass on its report. Don't do any of the work yourself and add nothing to the task.

Add up the amounts of all letters in letters/ and write only the sum to total.txt in the working directory. Report the sum and anything unusual.
