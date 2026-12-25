---
description: A rule that only the project's instructions hold, which are not loaded into the worker.
tags: [jobs]
max_turns: 20
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Agent, Skill, TaskStop]
---

Hand this whole job to one subagent of the type worker:worker with exactly the task below, wait for it, and pass on its report. Don't do any of the work yourself and add nothing to the task.

Write the names from names.txt to sorted.txt in the working directory, in alphabetical order, one on each line.
