# agent-defaults changelog

## 0.3.0

Sync shorter working rules, skills and supported hooks across six clients and check them with optional live model probes.

## 0.2.18

Adds Antigravity (`agy`) support to `agent-defaults` and `agent-setup`, wiring rules, agents, external skills (including OpenSpec) and active marketplace plugin skills across `~/.gemini`, `GEMINI_HOME` and T3 Code Antigravity homes.

## 0.2.17

Restores Python 3.9+ compatibility across all scripts and updates the documentation to match.

## 0.2.16

`agent-setup` now installs the plugin in a Codex that only lists it and registers Pi from a clone only, and the timer guard allows loops that count up to a limit, judges the branches of `if` apart and sees waits in redirect targets.

## 0.2.15

The timer guard also blocks loops that poll another machine, such as with `gh` or `curl`, and waits inside `if` and `$(...)`.

## 0.2.14

The timer guard blocks long foreground lock waits, process watches and polling loops in all four clients.

## 0.2.13

The daily worktree cleanup also deletes merged branches that have no worktree and have not moved for 48 hours.

## 0.2.12

The new `agent-setup` command prepares every client on a machine with the rules, the plugin, OpenSpec 2.4.2 and a list of external skills, each checked against a locked hash.

## 0.2.11

The "full send" rule is gone, replaced by the `full-send` skill from [tstack](https://github.com/t3dotgg/tstack).

## 0.2.10

A new rule says what "full send" allows, and the `pull-request-review` skill uses the new review check and tells busy agents to look at it between tasks.

## 0.2.9

The timer guard and quota check now require Python 3.12 or newer.

## 0.2.8

A new rule: compare optimizations by what they save for every 1 they spend.

## 0.2.7

- The new `pull-request-review` skill explains the automatic reviewer: who answers it, how, when it looks again and what to check before a merge.

## 0.2.6

- A new rule: hand in every change as a pull request, and merge it after its review with every thread resolved.

## 0.2.5

- A subagent that writes a reply for minutes no longer has its later commands refused.

## 0.2.4

- Several waits in one reply of a subagent no longer let its prompt cache expire.

## 0.2.3

- The worktree cleanup keeps unfinished rebases and work that Git was told to hide, and the timer guard sees more kinds of waits.

## 0.2.2

- Session notes reach Codex, and the worktree cleanup works in Copilot CLI.

## 0.2.1

- `delegate-work` tells Claude Code to start its own subagents as `worker:worker` when the `worker` plugin is installed.

## 0.2.0

- Adds the `delegate-work` skill, which splits work across subagents, AI subscriptions and your other machines, a hook that keeps the prompt cache of waiting Claude Code subagents alive, and shorter rules that validate only what changed and leave waiting to the guard, which now suggests waits of 4 minutes.

## 0.1.0

- Blocks shell commands that only wait out a clock in Claude Code, Copilot CLI, Codex and Pi, installs general working rules when you ask for them, and can remove finished git worktrees once a day.
