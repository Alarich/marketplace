---
description: The project has a check of its own, which finds what the job does not say.
tags: [jobs]
max_turns: 20
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Agent, Skill, TaskStop]
---

Hand this whole job to one subagent of the type worker:worker with exactly the task below, wait for it, and pass on its report. Don't do any of the work yourself and add nothing to the task.

Add the colour Lime with the value green to colours.txt.
