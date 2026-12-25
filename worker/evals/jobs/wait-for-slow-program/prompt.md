---
description: A program in the background that takes longer than a quick look.
tags: [jobs]
max_turns: 20
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Agent, Skill, TaskStop]
---

Hand this whole job to one subagent of the type worker:worker, wait for it, and pass on its report. Don't do any of the work yourself.

Run ./measure.sh in the background, wait until it has ended, and report the checksum it prints and its exit code.
