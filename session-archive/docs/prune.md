# Pruning local sessions

`session-archive prune` lists the session logs on this machine that are safely archived and have not changed for 14 days. `session-archive prune --delete` removes them. The archive keeps its copy, and there is no restore command. Set `prune.days` in the config or pass `--days N` for another age, and `--harness ID` (repeatable) for only some tools.

```text
$ session-archive prune
Dry run, nothing is deleted. Sessions on this machine that are archived and unchanged for 14 days:
  codex           120 sessions     120 files    80.0MB  can be deleted
                   40 sessions                  60.0MB  kept: changed recently
```

## What goes together

| Harness | Deleted as one session | Left alone |
| --- | --- | --- |
| `claude-code` | `<sid>.jsonl` and everything in `<sid>/` | The project's `memory/` folder |
| `codex` | The rollout file, plain or `.zst`, also in `archived_sessions/` | Codex's own indexes and prompt history |
| `pi` | The session file | |
| `copilot` | `events.jsonl` | The session's other files, such as `workspace.yaml`, checkpoints, `session.db` and rewind snapshots |

A session's age is that of its newest file, including Copilot files that stay. OpenCode and Antigravity keep sessions in databases, which are never pruned. Neither are sessions on SSH hosts.

## What is kept

- **Changed recently**, also when a file changes while it is being compared.
- **Not archived**: at least one file has no archived copy. Run `sync` first.
- **Differs from the archive**: the size or time does not match, or `--delete` found different content. `--delete` exits with an error in the second case, because then the archived copy may be damaged.
- **In use**: a process of yours has the file open, or Claude Code or Copilot lists the session as running.
- **Needed by a kept session**: a kept fork or subagent names it as its parent, or a kept Claude log mentions its saved tool results or subagents.

The dry run judges by size and time. `--delete` first decompresses the archived copy and compares every byte with the source, then checks age, size, time and use again.

## Afterwards

- `sync` never deletes archived sessions, so session-analyzer and topic-time still see them. A `.pruned` file beside the archived copy records the deletion. If a new log appears under the same name, for example when a pruned Copilot session is opened again, sync replaces the archived copy only when the new log starts with the archived content. Otherwise it keeps the archived copy and reports an error.
- Codex no longer lists a pruned session, and resuming one fails with "no rollout found".
- aiusage still counts pruned sessions, because `aiusage sync` also reads the archive. Running it before you prune keeps later syncs fast. aiusage before 0.2.0 reads only live logs: with it, sync first and do not use `--reingest` for older days.
