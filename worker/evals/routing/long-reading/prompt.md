---
description: Long independent texts that would fill the main agent's context. Nobody mentions subagents.
tags: [routing]
max_turns: 40
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Agent, Skill, TaskStop]
---

The folder records/ has the word-for-word records of six long meetings. In each of them something was settled and later in the same meeting turned around. People say that in their own words, so searching for words won't find it: every record has to be read completely. Tell me for each record what was settled at first, what holds in the end, and why it changed.
