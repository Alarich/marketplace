---
name: session-archive
description: Sync and report on a local AI session archive mirror from configured local/SSH sources and optional S3-compatible backup. Use whenever the user asks to archive sessions, sync session history, back up AI session files, check archive status, mirror sessions to S3, or run session-archive.
argument-hint: "[sync|report|s3-smoke] [--days N]"
---

# session-archive: cross-host session mirror

## Running the tool

`session-archive` in the commands below means the executable `${CLAUDE_PLUGIN_ROOT}/bin/session-archive`. If that variable appears unexpanded, the plugin root is the folder two levels above this skill's real folder, after resolving symlinks such as `.agents/skills/<name>` (`<plugin root>/skills/session-archive/`). Use the full path unless `command -v session-archive` already finds it.

## Setup and configuration

Config lives at `<config home>/session-archive/config.json` (default `~/.config/ai-dev-tools/session-archive/config.json`; `session-archive paths` prints it). See [references/configuration.md](references/configuration.md) for every key, defaults, what to ask at setup, and a worked example. Local sync works without setup. When the user requests overrides, run `session-archive init` with consent, edit the file with their choices, then run `session-archive doctor`.

## Readiness check

Before sync or S3 work, run:

```sh
session-archive doctor
```

`report` is offline and may be run without `doctor` when the user only wants to inspect an existing mirror. If `doctor` fails for sync or S3 work, stop and show its output. Offer to fix the reported config issue (run `session-archive init` and edit `config.json` per [references/configuration.md](references/configuration.md)), then rerun `doctor`.

## What this tool is

`session-archive` collects supported raw assistant stores from the local machine and optional SSH hosts into a mirror in the plugin's data folder, partitioned by host and harness. Built-in harnesses are `claude-code`, `pi`, `codex`, `copilot`, and `opencode`. When S3-compatible sink config and env vars are present, `sync` also pushes local mirror files to S3 and reconciles missing files back from S3.

- Mirror root: the plugin's data folder, by default `~/.local/share/ai-dev-tools/session-archive/` (`session-archive paths` prints it). A local sink `path` in the config overrides it.
- Config: `config.json` in the plugin's config folder, by default `~/.config/ai-dev-tools/session-archive/config.json`
- Optional logs: `logs/` in the data folder, disabled by default
- S3 credentials: environment-only, using env var names configured in the config
- Reconcile key: file size for append-only JSONL. The longer copy wins, so a session that became shorter at its source keeps its older, longer archive. OpenCode SQLite snapshots also use an uncompressed SHA-256 in a sidecar or metadata to catch same-size changes.

Keep real hostnames, SSH aliases, bucket names, and credential values out of tracked files.

## Default behavior

If this skill is invoked without a more specific request, run:

```sh
session-archive doctor
session-archive report
```

For sync requests, run `doctor` first, then the requested `sync` command. Reproduce its output, which `sync` writes to stderr, verbatim and add one or two short observations. Offline or unresolvable optional hosts and absent harnesses are normal and informational, not blockers.

## Subcommands

- `session-archive sync`: copies SSH and local sources to the local mirror, pushes the local mirror to S3, and reconciles S3 back to local when configured.
- `session-archive report`: per-host count and bytes for the local mirror over the current `--days N` window against the prior window. Offline, with no S3 calls.
- `session-archive s3-smoke PATH`: round-trip PUT, HEAD and GET against the configured bucket using a tiny probe file.
- `session-archive init`, `paths` and `doctor`: local setup and diagnostics.

## Stock invocations

```sh
session-archive report                       # routine report
session-archive report --days 30
session-archive sync                         # all configured legs
session-archive sync --require-s3            # fail loud if S3 is unavailable
session-archive sync                         # explicit sync always refreshes
printf '{"probe":true}\n' >/tmp/session-archive-probe.jsonl
session-archive s3-smoke /tmp/session-archive-probe.jsonl
```

## Three-leg sync

1. **Source to local mirror.** For each host and harness, enumerate JSONL stores or create an OpenCode SQLite backup snapshot, then gzip changed artifacts into the mirror.
2. **Local mirror to S3.** When an S3 sink is enabled and env vars are set, push local mirror files whose remote object is missing, smaller, or has a different OpenCode snapshot hash. An OpenCode snapshot whose history the new one lacks is kept as `opencode-kept-*.db.gz`.
3. **S3 to local mirror.** List the bucket and pull valid legacy or `harnesses/<harness>/` keys that have no matching local file or hash. A local OpenCode snapshot that S3 never received is kept. If S3 changed too, sync reports `s3_conflict` until the source is available again. Before any download, the tool prints a plan line, then reconciles the missing objects in full.

There is no separate restore command. S3-to-local reconciliation is part of `sync`.

## Expected partial availability

Some configured hosts will be offline on a given run, and not every host has every harness. SSH, DNS or probe failures for optional hosts and `absent` harness statuses are informational. Keep the usable mirror data, show the summary, and do not treat the sync as failed for downstream reporting. They only mean that new work from those unreachable hosts may be missing until a later successful sync.

Still stop for `doctor` failures, local archive read or write problems, or S3 credential or config failures when `--require-s3` was requested.

## Universal flags

| Flag | Behavior |
|---|---|
| `--days N` | `report` only; default 7. |
| `--no-cache` | Accepted for consistency with the other tools. Explicit `sync` already refreshes. Cached mirror data is never deleted. |
| `--debug` | Verbose stderr for per-file, SSH and S3 decisions. |
| `--quiet` | Suppress non-error stderr. The S3-to-local plan line still appears. |
| `--output [PATH]` | `report` only. Save output while also writing stdout. |
| `--require-s3` | `sync` only. Exit non-zero after the local mirror if S3 can't run. Not allowed with `--limit`. |
| `--config PATH` | Override the config path. |
| `--archive-root PATH` | Override mirror root for testing or one-off reports. |

## Cross-host analysis on the mirror

The mirror layout allows ad-hoc read-only queries. Prefer compressed reads over decompressing in place. `$MIRROR` below is the `mirror:` line of `session-archive paths`.

```sh
# Total archived bytes per host
find "$MIRROR/hosts" -mindepth 1 -maxdepth 1 -type d -exec du -sh {} +

# Count top-level sessions per host; exclude subagent files.
# OpenCode keeps all its sessions in one database, which this does not count.
for h in "$MIRROR"/hosts/*; do
  [ -d "$h" ] || continue
  printf '%s %s\n' "$(basename "$h")" "$(find "$h" -name '*.jsonl.gz' ! -path '*/subagents/*' | wc -l)"
done

# Grep across archived sessions for a public-safe pattern.
# Paths can contain local host/project labels; do not paste raw paths into public output.
zgrep -l 'TodoWrite' "$MIRROR"/hosts/*/projects/*/*.jsonl.gz | head
```

Do not commit raw archive contents, generated reports, or real host or bucket config.

## What to surface after a sync

`sync` prints a summary per host and per leg. Reproduce it verbatim. Then call out:

- Optional host SSH, DNS or probe failures and `absent` harnesses, only as informational partial availability, not as blockers.
- An attempted S3 push where no objects succeeded, unless this is only because an optional host had no new local objects.
- A configured host or source that returned zero files, only when the user expected that host or harness to exist.
- Large S3-to-local pull plan lines, as informational. The reconcile proceeds in full.

Read the local sync metadata only when the user asks for detail or when the summary shows a non-informational failure.

## Rendering rule

For sync and report requests, reproduce the output verbatim (stderr for `sync`, stdout for `report`), then add one or two short factual observations about freshness, S3 status, host deltas, or informational partial availability. Show tables as tables, not summarized into prose.

## When not to use this tool

- AI spend or token questions: use the `aiusage` skill.
- Session quality or index questions: use the `session-analyzer` skill.
- Topic duration questions: use the `topic-time` skill, after syncing the archive if needed.
