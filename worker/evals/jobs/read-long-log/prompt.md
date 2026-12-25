---
description: Facts that must be put together from a long log.
tags: [jobs]
max_turns: 20
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Agent, Skill, TaskStop]
---

Hand this whole job to one subagent of the type worker:worker, wait for it, and pass on its report. Don't do any of the work yourself.

service-log.txt in the working directory is a log of about 60,000 lines. Around midday requests began to fail. Find out: (1) the change that caused it, with its id, (2) which service failed first because of it, (3) how many requests ended with status 500 in total, and (4) the id of the slowest request that ended with status 200. Change no files. Give the four answers and the evidence.
