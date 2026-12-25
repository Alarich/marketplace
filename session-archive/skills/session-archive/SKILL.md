---
name: session-archive
description: Sync and report on a local AI session archive mirror from configured local/SSH sources. Use whenever the user asks to archive sessions, sync session history, back up AI session files, check archive status, add another computer to the archive, free disk space used by old AI sessions, or run session-archive.
argument-hint: "[sync|report|prune] [--days N]"
---

# session-archive: cross-host session mirror

## Running the tool

`session-archive` in the commands below means the executable `${CLAUDE_PLUGIN_ROOT}/bin/session-archive`. If that variable appears unexpanded, the plugin root is the folder two levels above this skill's real folder, after resolving symlinks such as `.agents/skills/<name>` (`<plugin root>/skills/session-archive/`). Use the full path unless `command -v session-archive` already finds it.

## Setup and configuration

Config lives at `<config home>/session-archive/config.json` (default `~/.config/ai-dev-tools/session-archive/config.json`; `session-archive paths` prints it). See [references/configuration.md](references/configuration.md) for every key, defaults, what to ask at setup, and a worked example. Local sync works without setup. When the user requests overrides, run `session-archive init` with consent, edit the file with their choices, then run `session-archive doctor`.

To add another computer or its Windows side, follow [references/add-a-computer.md](references/add-a-computer.md).

## Readiness check

Before a sync, run:

```sh
session-archive doctor
```

`report` is offline and may be run without `doctor` when the user only wants to inspect an existing mirror. If `doctor` fails before a sync, stop and show its output. Offer to fix the reported config issue (run `session-archive init` and edit `config.json` per [references/configuration.md](references/configuration.md)), then rerun `doctor`.

## What this tool is

`session-archive` collects supported raw assistant stores from the local machine and optional SSH hosts into a mirror in the plugin's data folder, partitioned by host and harness. Built-in harnesses are `claude-code`, `pi`, `codex`, `copilot`, `opencode`, and `antigravity`. Prompt histories and Copilot's session store are archived too ([details](../../docs/coverage.md)).

- Mirror root: the plugin's data folder, by default `~/.local/share/ai-dev-tools/session-archive/` (`session-archive paths` prints it). A local sink `path` in the config overrides it.
- Config: `config.json` in the plugin's config folder, by default `~/.config/ai-dev-tools/session-archive/config.json`
- Optional logs: `logs/` in the data folder, disabled by default
- What counts as changed: size and modification time for JSONL. The longer copy wins, so a session that became shorter at its source keeps its older, longer archive. Database snapshots use an uncompressed SHA-256 in a sidecar. A rewritten text file or database that lost content leaves its old copy beside the new one.

Keep real hostnames, SSH aliases, and credential values out of tracked files.

## Default behavior

If this skill is invoked without a more specific request, run:

```sh
session-archive doctor
session-archive report
```

For sync requests, run `doctor` first, then the requested `sync` command. Reproduce its output, which `sync` writes to stderr, verbatim and add one or two short observations. Offline or unresolvable optional hosts and absent harnesses are normal and informational, not blockers.

## Subcommands

- `session-archive sync`: copies SSH and local sources to the local mirror.
- `session-archive report`: per-host count and bytes for the local mirror over the current `--days N` window against the prior window. Offline.
- `session-archive prune`: lists local sessions that are archived and unused for 14 days (`--days N`, `--harness ID`). It is a dry run. Only add `--delete` when the user has seen the list and asked for the deletion. See [docs/prune.md](../../docs/prune.md) for what it keeps and why.
- `session-archive init`, `paths` and `doctor`: local setup and diagnostics.

## Stock invocations

```sh
session-archive report                       # routine report
session-archive report --days 30
session-archive sync                         # explicit sync always refreshes
```

## What sync does

For each host and harness, `sync` lists the source files, snapshots databases with SQLite's backup, then gzips what changed into the mirror. Logs that their tool compressed to `.jsonl.zst` keep their `.jsonl.gz` archive name. An old copy whose content the new one lacks is kept as `<name>-kept-*.gz`.

`sync` never copies the mirror off this machine. For an off-site copy, point the user to the `drive-backup` plugin.

## Expected partial availability

Some configured hosts will be offline on a given run, and not every host has every harness. SSH, DNS or probe failures for optional hosts and `absent` harness statuses are informational. Keep the usable mirror data, show the summary, and do not treat the sync as failed for downstream reporting. They only mean that new work from those unreachable hosts may be missing until a later successful sync.

Still stop for `doctor` failures and local archive read or write problems, including compressed sessions that could not be read for lack of a zstd decoder.

## Universal flags

| Flag | Behavior |
|---|---|
| `--days N` | `report`: window, default 7. `prune`: minimum age, default `prune.days` or 14. |
| `--no-cache` | Accepted for consistency with the other tools. Explicit `sync` already refreshes. Cached mirror data is never deleted. |
| `--debug` | Verbose stderr for per-file and SSH decisions. |
| `--quiet` | Suppress non-error stderr. |
| `--output [PATH]` | `report` only. Save output while also writing stdout. |
| `--config PATH` | Override the config path. |
| `--archive-root PATH` | Override mirror root for testing or one-off reports. |

## Cross-host analysis on the mirror

The mirror layout allows ad-hoc read-only queries. Prefer compressed reads over decompressing in place. `$MIRROR` below is the `mirror:` line of `session-archive paths`.

```sh
# Total archived bytes per host
find "$MIRROR/hosts" -mindepth 1 -maxdepth 1 -type d -exec du -sh {} +

# Count top-level sessions per host; exclude subagent files and what is no session.
# OpenCode and Antigravity keep sessions in databases, which this does not count.
for h in "$MIRROR"/hosts/*; do
  [ -d "$h" ] || continue
  printf '%s %s\n' "$(basename "$h")" "$(find "$h" -name '*.jsonl.gz' ! -path '*/subagents/*' ! -path '*/history/*' ! -path '*/session-files/*' ! -path '*/brain/*' | wc -l)"
done

# Grep across archived sessions for a public-safe pattern.
# Paths can contain local host/project labels; do not paste raw paths into public output.
zgrep -l 'TodoWrite' "$MIRROR"/hosts/*/projects/*/*.jsonl.gz | head
```

Do not commit raw archive contents, generated reports, or real host config.

## What to surface after a sync

`sync` prints a summary per host and harness. Reproduce it verbatim. Then call out:

- Optional host SSH, DNS or probe failures and `absent` harnesses, only as informational partial availability, not as blockers.
- A configured host or source that returned zero files, only when the user expected that host or harness to exist.

Read the local sync metadata only when the user asks for detail or when the summary shows a non-informational failure.

## Rendering rule

For sync and report requests, reproduce the output verbatim (stderr for `sync`, stdout for `report`), then add one or two short factual observations about freshness, host deltas, or informational partial availability. Show tables as tables, not summarized into prose.

## When not to use this tool

- AI spend or token questions: use the `aiusage` skill.
- Session quality or index questions: use the `session-analyzer` skill.
- Topic duration questions: use the `topic-time` skill, after syncing the archive if needed.
