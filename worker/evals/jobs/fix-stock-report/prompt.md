---
description: Several faults in several files, found only by reading the description.
tags: [jobs]
max_turns: 20
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Agent, Skill, TaskStop]
---

Hand this whole job to one subagent of the type worker:worker, wait for it, and pass on its report. Don't do any of the work yourself.

The folder shelf/ holds a small stock program. shelf/README.md describes how it must work, but its results are wrong for several independent reasons. Find and fix every deviation from the README in the Python files. Don't change README.md or moves.txt. Then run `python3 shelf/main.py shelf/moves.txt > result.txt` in the working directory, and report every fault you fixed.
