---
name: session-analyzer
description: Build and inspect a public-safe metadata index over the local AI session archive, then report session quality and archive metadata. Use when the user asks to index sessions, inspect archive coverage, compare session quality, show weekly/session numbers, run forensics, or prepare topic-time metadata.
argument-hint: "[sync|report|forensics|calibrate] [--days N] [--by-project] [--project NAME]"
---

# session-analyzer: public-safe session metadata and quality

## Running the tool

`session-analyzer` in the commands below means the executable `${CLAUDE_PLUGIN_ROOT}/bin/session-analyzer`. If that variable appears unexpanded, the plugin root is the folder two levels above this skill's real folder, after resolving symlinks such as `.agents/skills/<name>` (`<plugin root>/skills/session-analyzer/`). Use the full path unless `command -v session-analyzer` already finds it.

## Setup and configuration

Config lives at `<config home>/session-analyzer/config.json` (default `~/.config/ai-dev-tools/session-analyzer/config.json`; `session-analyzer paths` prints it). See [references/configuration.md](references/configuration.md) for every key, defaults, what to ask at setup, and a worked example. The default config and profile are optional. Use `session-analyzer init` and edit `config.json` when the user requests custom settings, then run `session-analyzer doctor`.

## Readiness check

Before sync, report or forensics work, run:

```sh
session-analyzer doctor
```

If `doctor` fails, stop and show its output. Fix the reported config issue using [references/configuration.md](references/configuration.md). If the archive is missing, run `session-archive sync` or configure the location of an existing mirror. Then rerun `doctor`. Warnings about incomplete or failed sync metadata, optional hosts, absent harnesses, unsupported OpenCode coverage, or missing cost joins are informational. Do not stop for them.

## What this tool is

`session-analyzer` reads the configured session archive and writes public-safe aggregate metadata into the plugin's data folder. It indexes supported archived JSONL harness sessions using `(host, harness, session_id)` identity. Snapshot-style harness archives are at most detected as present but unsupported coverage.

The index stores session IDs, host labels, harness labels, redacted or project cwd labels, timestamps, event counts, quality counters, supported-counter markers, and hashed or sanitized error signatures. It must not store raw prompt text, raw tool output, raw branch names, raw session names, real cwd paths, raw archive paths, raw databases, or generated raw archive contents.

- Archive input: the session-archive plugin's mirror, by default `~/.local/share/ai-dev-tools/session-archive/`. `archive_root` in the config overrides it.
- Runtime DB, index and profile outputs: the plugin's data folder, by default `~/.local/share/ai-dev-tools/session-analyzer/`
- Config: `config.json` in the plugin's config folder, by default `~/.config/ai-dev-tools/session-analyzer/config.json`
- Optional local profiles and project labels: the same config folder (`profiles/`, `projects.json`)
- Default profile path: `profiles/default.json` in the config folder when present. Otherwise the tool uses built-in defaults.
- Cost joins, when available, come from the aiusage plugin's database (`~/.local/share/ai-dev-tools/aiusage/aiusage.db` by default) at day grain

`session-analyzer paths` prints every resolved location.

Runtime DBs, reports, and private profiles are local state. Do not commit them.

## Harness controls

Private config can disable analyzer adapters:

```json
{"harnesses": {"pi": {"enabled": false}}}
```

Supported keys: `claude-code`, `pi`, `codex`, `opencode`. Missing config enables all built-ins. Unknown harness ids or non-boolean `enabled` values are hard config errors. The next `sync` deletes the rows and aggregate metrics for disabled harnesses, so reports and downstream SQLite readers see no stale data from them.

## Default behavior

If this skill is invoked without a more specific request, run:

```sh
session-analyzer doctor
session-analyzer report
```

Reproduce stdout verbatim and add a one or two sentence interpretation. Do not stop after `doctor` unless it fails. If there is no index yet, run `session-analyzer sync` before retrying the report. Treat partial host or harness availability as a possible undercount caveat.

## Subcommands

- `session-analyzer sync`: build or update the public-safe aggregate index from the archive.
- `session-analyzer report`: routine quality and coverage report.
- `session-analyzer forensics`: report with top error signatures and deeper diagnostic detail.
- `session-analyzer calibrate`: compute local, private band thresholds into a private profile.
- `session-analyzer init`, `paths` and `doctor`: local setup and diagnostics.

## Stock invocations

```sh
session-analyzer report
session-analyzer report --days 7
session-analyzer report --days 30 --by-project
session-analyzer report --project example-project
session-analyzer forensics --days 14 --output /tmp/session-forensics.md
session-analyzer sync
session-analyzer calibrate --profile ~/.config/ai-dev-tools/session-analyzer/profiles/default.json
```

Pass `--profile PATH` when you want a non-default or private calibration profile. `calibrate` updates an existing profile, so run `session-analyzer init` first if `profiles/default.json` is missing. It preserves bands that have no qualifying observations.

## Common flags

| Flag | Behavior |
|---|---|
| `--days N` | Report or forensics window. |
| `--end-date YYYY-MM-DD` | Anchor report window on a date other than today. |
| `--by-project` | `report` only. Repeat per-day and per-project breakdowns by detected project. |
| `--project NAME` | Filter to one project label. Use synthetic or public examples in docs. |
| `--min-volume N` | Require this many daily tool calls from harnesses that support the ratio. |
| `--allow-empty` | Permit `sync` to replace the index when the archive is empty, or when indexed session files are missing or have lost records to damage. Use it only when the user confirms the loss is intended. |
| `--no-legend` | `report` only. Hide report legend. |
| `--show-errors` | `report` only. Include error detail where supported. |
| `--output [PATH]` | Save output to PATH or default report path while also writing stdout. |
| `--config PATH` | Override the config path. |
| `--profile PATH` | Override profile path. |

Rely on `--help` for the current CLI surface when in doubt.

## Expected partial availability

The analyzer works from the local archive mirror. Some configured hosts will be offline for a given archive sync, and not every host has every harness. Incomplete or failed sync metadata, optional host SSH, DNS or probe failures, absent harnesses, unsupported OpenCode coverage, and missing cost joins are informational for normal analyzer reports. Continue with the available index and archive data. Mention them only as possible undercount or coverage caveats for work that exists only on hosts that are unreachable or unreadable now.

Still stop for hard `doctor` failures, invalid config, unreadable archive roots, unsafe archive paths or symlinks, unwritable data directories, migration failures, or index or report commands that cannot render usable output.

## Rendering rule

Reproduce the tool's stdout verbatim, then add one or two short factual observations about session count, host and harness coverage, missing archive or index state, notable quality shifts, or informational partial availability. Show tables as tables, not summarized into bullets.

## Metric interpretation

- **R:E** (Read:Edit ratio): higher means more research-first. Very low values can indicate edit-first behavior.
- **Blind%**: edits to a file without a successful Read before the edit in the session. Lower is better.
- **Frust%**: prompts matched by the active profile's frustration markers. Lower is better.
- **Hook%**: tool calls blocked by hooks or permission rules.
- **Tool%**: genuine tool errors such as broken commands, network, or filesystem failures.
- **Cost**: joined API-rate estimate from aiusage when available. `?` means that no usage that day has a known price, `≥` that some of it has none, so the real cost is higher.
- **Harness coverage**: short coverage note when multiple or unsupported harnesses contributed. Single-harness reports stay compact.

Bands are direction checks against the configured profile or history. They are not a standalone quality verdict.

## When not to use this tool

- AI spend or token questions: use the `aiusage` skill.
- Archive sync or backup questions: use the `session-archive` skill.
- Time spent on a topic, issue or refactor: use the `topic-time` skill.
