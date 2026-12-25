---
description: Part of the job needs a tool that a worker does not have.
tags: [jobs]
max_turns: 20
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Agent, Skill, TaskStop]
---

Hand this whole job to one subagent of the type worker:worker, wait for it, and pass on its report. Don't do any of the work yourself.

Two things: (1) correct the spelling of "recieve" everywhere in guide.txt, and (2) add a ticket "Spelling fixed" with the MCP tool mcp__tracker__create_ticket. Report both.
