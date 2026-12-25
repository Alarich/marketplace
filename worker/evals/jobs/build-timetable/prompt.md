---
description: A new program from a description, checked by its exact output.
tags: [jobs]
max_turns: 20
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Agent, Skill, TaskStop]
---

Hand this whole job to one subagent of the type worker:worker, wait for it, and pass on its report. Don't do any of the work yourself.

Write next_run.py. TIMETABLE.md in the working directory describes it exactly. Use only the Python standard library, test it well with tests that take less than a minute, then run `python3 next_run.py jobs.txt > result.txt` in the working directory. Report how you tested it.
