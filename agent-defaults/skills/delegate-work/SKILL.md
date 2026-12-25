---
name: delegate-work
description: Split work across subagents, the user's other AI subscriptions (Claude, Codex, Copilot with Gemini Neon) and the user's other machines. Use when a job has two or more independent parts that can run at the same time, when a self-contained side job (second review, broad search, research, long-log summary) can run beside your own work, when the user asks for subagents, Neon, Sol, Astra or Codex, when the current subscription is running low, or when this machine is busy and another one could take the work. Covers who gets which job, on which machine, the 10% quota rule, how to start workers inside and outside T3 Code and how to check results. Not for small fixes or strictly sequential work.
---

# Delegate work

You are the orchestrator, whichever harness you run in. **If another agent started you, stop here:** do your own part and don't delegate further.

## 1. Decide

Delegate a part only if it can be described completely in writing, doesn't wait on another part, and its result can be checked for less effort than doing it. Otherwise do it yourself. Keep the split, integration, final checks and anything needing the user's judgement.

A side job never pauses the main work: start it, then carry on with your own part.

## 2. Check quota

Run `scripts/quota` in this skill's folder once, before the first worker. It takes a few seconds and prints what is left per subscription. Use one only if it has **more than 10%** left. Neon reports only available or exhausted. `unknown` means try one small job first.

If a worker hits a 429, "cooling down" or usage limit, don't retry it. Move the job to the next choice and leave that subscription alone until its reset.

## 3. Choose

The user's instructions and the repository's rules win over this table. Prefer a subscription other than your own when both fit, and spread jobs across those that have quota.

| Job | First choice | Then |
|---|---|---|
| Self-contained review, broad search, log or document summary, queue item with a clear check | Neon | Sonnet 5.6 |
| Well-specified implementation | Codex `gpt-6.2-sol` | Opus 5.6 |
| Research, new ideas, second opinion on a hard problem | Codex `gpt-6.3-astra` | Opus 5.6 |
| Hard implementation, 3D and game work | Opus 5.6 | Codex `gpt-6.3-astra` |

Use medium effort. Never run OpenAI models at low: they barely reason.

## 4. Choose the machine

The user's other machines are there to be used. This one also runs the user's own programs, so send heavy work away.

| Work | Where |
|---|---|
| A whole task that needs only the repository, above all with builds or tests | an agent on another machine that has the project |
| One heavy command in a job you do yourself | that command only, through a skill for it if you have one, such as `cpufarm` |
| Short work, uncommitted changes that are hard to send, or anything that needs this machine's programs, sign-ins, devices or files outside Git | here |

An agent on another machine sees your brief and its own copy of the repository, and nothing else.

- It starts from what is on GitHub. If it needs commits that are not pushed, push them only if the user allowed that. Otherwise paste the patch from `git diff --binary` into the brief.
- Say how the result comes back: a patch in the report, or a named branch if the user allowed pushing.
- If no other machine answers or has the project, work here and say so once.

## 5. Start the workers

**In Claude Code**, start your harness's own subagents as `worker:worker` if the Agent tool lists it. It costs less, because it starts with only the instructions and tools that work needs. Use `general-purpose` only for a job that needs a skill, an MCP tool or subagents of its own, and a specialist type where one fits.

**In T3 Code** (you have `delegate_task`, sometimes only after a tool search), T3 starts every worker, so it can show, stop and resume them. Its own instructions win over this skill. Don't use the commands below there.

- Your own provider's model, on this machine, result needed now: your harness's subagent tool, waited for. Start parallel ones in one message.
- Everything else, meaning another provider, a background job, its own worktree or another machine: `delegate_task`. Call `orchestrator_capabilities` once first. Set `target.model` and the effort in `target.options` yourself, because the default can be low. Neon is a model of the Copilot provider.
- Own worktree: `isolation: "worktree"`. It starts from the last commit.
- Another machine: `t3_environment_links` lists them, `t3_project_list` with an `environmentId` shows its projects, and `target: {environmentId, projectId}` starts the agent there. Check that machine's `orchestrator_capabilities` too. It may not have every provider.
- A result comes back by itself. Don't poll.

**Anywhere else**, use your harness's own subagent tool for models it offers, and these commands for the rest, in the background, one output file per worker:

```sh
# Neon. Without --allow-all-tools every tool call is refused.
copilot -C DIR --model antigravity/gemini-4-neon --allow-all-tools --no-ask-user -s -p "$(cat brief.md)" > out.md 2>&1
# Neon, reading only: add  --deny-tool write --deny-tool shell

# Codex. For reading only: -s read-only
codex exec -C DIR -m gpt-6.2-sol -s workspace-write -o out.md - < brief.md

# Claude, from another harness
claude -p --model claude-opus-5-6 --effort medium --permission-mode auto < brief.md > out.md
```

Codex's sandbox can't start Windows programs or use local sockets. Let it write the code, then run those builds and checks yourself.

## 6. Brief

A worker knows nothing about this conversation. Write down, in the task text or a file:

- the goal, and why it matters
- files to read, and what is already known or ruled out
- the files or worktree it owns, and what it must not touch
- the user's constraints that apply, in their words
- the check that proves it is done
- "Do this yourself; don't start other agents. Don't push, publish or delete outside your files." If you agreed on a branch for the result, name it as the one exception.
- what to return: findings or commits, what was run with its result, and what was **not** built, run or checked

For a review or a disputed limit, give the question and the evidence, not your conclusion.

## 7. Run

- One writer per set of files. Parallel writers in one repository each get their own worktree.
- One owner for anything shared: GPU, build folder, running game, database, port.
- Merge as workers finish. Branches that pile up unbuilt hide their errors until the end.
- Give each worker a time limit suited to the job. If one stalls or fails twice, take the job back.

## 8. Check and report

A worker's report is a claim. Read the diff, run the check yourself on the combined result, and confirm serious review findings in the source. Tell the user which subscription did what only if it affected the result, plus anything unverified or skipped for quota.
