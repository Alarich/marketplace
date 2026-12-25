---
name: session-analyzer
description: Find what goes wrong in AI coding sessions from the local archive - which commands and tools waste the most time, fail, are refused, get repeated or are used most, in which project, which arguments keep failing, how agents reacted, which working rules they broke, what fills their context and what lost prompt caches cost - plus weekly session quality numbers. Use when the user asks about slow, failing, rejected or most used commands, wasted agent time, broken rules, context use or compactions, wasted or expired cache, session quality, archive coverage or forensics, or wants to index sessions.
argument-hint: "[sync|commands|failures|rules|context|cache|report|forensics|calibrate] [--days N] [--by-project] [--project NAME]"
---

# session-analyzer: what goes wrong in agent sessions

## Running the tool

`session-analyzer` in the commands below means the executable `${CLAUDE_PLUGIN_ROOT}/bin/session-analyzer`. If that variable appears unexpanded, the plugin root is the folder two levels above this skill's real folder, after resolving symlinks such as `.agents/skills/<name>` (`<plugin root>/skills/session-analyzer/`). Use the full path unless `command -v session-analyzer` already finds it.

## Setup and configuration

Config lives at `<config home>/session-analyzer/config.json` (default `~/.config/ai-dev-tools/session-analyzer/config.json`; `session-analyzer paths` prints it). See [references/configuration.md](references/configuration.md) for every key, defaults, what to ask at setup, and a worked example. The default config and profile are optional. Use `session-analyzer init` and edit `config.json` when the user requests custom settings, then run `session-analyzer doctor`.

## Readiness check

Before sync, report or forensics work, run:

```sh
session-analyzer doctor
```

If `doctor` fails, stop and show its output. Fix the reported config issue using [references/configuration.md](references/configuration.md). If the archive is missing, run `session-archive sync` or configure the location of an existing mirror. Then rerun `doctor`. Warnings about incomplete or failed sync metadata, optional hosts, absent harnesses, or missing cost joins are informational. Do not stop for them.

## What this tool is

`session-analyzer` reads the configured session archive and writes aggregate metadata into the plugin's data folder. It indexes the archived sessions of every harness below using `(host, harness, session_id)` identity.

The index stores session IDs, host labels, harness labels, redacted or project cwd labels, timestamps, event counts, quality counters, supported-counter markers, hashed error signatures, and readable names of commands, scripts, tools, skills, subagents, project folders and files that one agent read at least 5 times. Do not paste those names into public places. It must not store command arguments, raw prompt text, raw tool output, raw branch names, raw session names, real cwd paths, raw archive paths, raw databases, or generated raw archive contents.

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

Supported keys: `claude-code`, `pi`, `codex`, `copilot`, `opencode`. Missing config enables all built-ins. Unknown harness ids or non-boolean `enabled` values are hard config errors. The next `sync` deletes the rows and aggregate metrics for disabled harnesses, so reports and downstream SQLite readers see no stale data from them.

## Default behavior

If this skill is invoked without a more specific request, run:

```sh
session-analyzer doctor
session-analyzer commands
```

For a question about session quality, cost or coverage, run `report` instead. Reproduce stdout verbatim and add a one or two sentence interpretation. Do not stop after `doctor` unless it fails. If there is no index yet, run `session-analyzer sync` before retrying the report. Treat partial host or harness availability as a possible undercount caveat.

## Subcommands

- `session-analyzer sync`: build or update the index from the archive. It reads every session, so it can take minutes.
- `session-analyzer commands`: which commands and tools take the most time, lose it, fail, are refused, are repeated blindly or are used most, and where.
- `session-analyzer failures`: the sessions that lost the most to one command, arguments that keep going wrong, what agents did after a failure and whether it worked, and failed model requests.
- `session-analyzer rules`: how often agents broke working rules that the log can prove, against the same number of days before, where, and the worst sessions.
- `session-analyzer context`: the largest tool results, compactions, files read again and again, where, and the worst sessions.
- `session-analyzer cache`: what agents sent again because their prompt cache was gone, why, and what it cost.
- `session-analyzer report`: routine quality and coverage report.
- `session-analyzer forensics`: the report over 30 days with longer lists of lost time and refusals.
- `session-analyzer calibrate`: compute local, private band thresholds into a private profile.
- `session-analyzer init`, `paths` and `doctor`: local setup and diagnostics.

## Stock invocations

```sh
session-analyzer commands --days 7
session-analyzer commands --days 30 --folder example-project --limit 20
session-analyzer commands --command "git push"
session-analyzer commands --harness codex
session-analyzer failures --days 30
session-analyzer failures --command "git push"
session-analyzer rules --days 30
session-analyzer context --days 30 --folder example-project
session-analyzer cache --days 30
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
| `--limit N` | `commands`, `failures`, `rules` and `context` only. Rows per table, 10 by default. |
| `--command NAME` | One command: how it ends, where, and by day in `commands`, its cases, arguments and reactions in `failures`, the rules it broke in `rules`, its result sizes in `context`. |
| `--folder NAME`, `--harness ID`, `--host NAME` | `commands`, `failures`, `rules` and `context` only. Narrow every table. |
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

The analyzer works from the local archive mirror. Some configured hosts will be offline for a given archive sync, and not every host has every harness. Incomplete or failed sync metadata, optional host SSH, DNS or probe failures, absent harnesses, and missing cost joins are informational for normal analyzer reports. Continue with the available index and archive data. Mention them only as possible undercount or coverage caveats for work that exists only on hosts that are unreachable or unreadable now.

Still stop for hard `doctor` failures, invalid config, unreadable archive roots, unsafe archive paths or symlinks, unwritable data directories, migration failures, or index or report commands that cannot render usable output.

## Rendering rule

Reproduce the tool's stdout verbatim, then add one or two short factual observations about session count, host and harness coverage, missing archive or index state, notable quality shifts, or informational partial availability. Show tables as tables, not summarized into bullets.

## Reading `commands`

- After the tables, name the two or three things worth fixing and how: a slow script to speed up, a command that needs an allow rule, or an instruction agents keep breaking. Use `--command NAME` to check a suspect before you blame it.
- A chain such as `git status && make test` is one call. Its time and outcome go to the command that is usually slowest, and the others only count under Most used.
- Time runs from the request to the result, so it includes any wait for approval. Calls over 2 hours, background commands and refused calls have no time.
- **Repeated** counts a call that went wrong twice in a row in one session with nothing between that could have changed a file. A test rerun after an edit is not in there.
- **Lost** is the time of calls that failed or timed out. A test run that fails for a good reason is in there too. A wait (`sleep`, `tail -f`) that reaches its own limit is not: it counts as waiting.
- `grep`, `diff` and similar commands that exit with 1 because nothing matched are not failures.
- **Refused** covers hooks, permission rules, auto mode, the sandbox and the user. The reason says which.
- **Folder** is the project folder's own name. Worktrees count under their project.

## Reading `failures`

- **Worst cases** is one row per session and command: 3 or more failures before it worked, or 10 minutes lost. Open the session in the archive by its id to see what happened before you recommend a fix.
- **Arguments that keep going wrong** lists options and words with at least half of their uses gone wrong. "Named in the error" is the strongest sign: the tool rejected that value. Suggest a line for the agent's instructions, or make the command accept the value.
- **What the agent did next** is the first call after the failure. "Then worked" is the same command or tool succeeding within 20 calls. A reason with a low share there costs the most, so look at those first.
- **Failed model requests** with one per session mean that the session never started. Many on one day point to a script or schedule that keeps calling a model that is used up or gone.

## Reading `rules`

- Name the rule with the highest share or most time lost, and suggest the fix: a line in the agent's instructions, or a hook when the line is already there and ignored.
- **Share** is of the calls or replies that the rule applies to. Compare shares, not counts, with the window before, since the amount of work differs.
- **Check piped into tail, head or grep**: the pipe replaces the exit status, so a failed check can look like a pass. Writing to a file, `pipefail`, `PIPESTATUS` and `grep -q` do not count.
- **Failed call repeated unchanged** is **Repeated** from `commands`, as a share of failed calls.
- **Slept a fixed time**: a sleep of 10 seconds or more before any other work, or `tail -f` without an end. Loops that check something do not count.
- **Reply opened with flattery** looks at the first text after a prompt from the user.

## Reading `context`

- **Results over 20,000 characters**: suggest a filter, a range or a summary for the command at the top.
- **Compactions**: many in one session point to work that could be split or handed to subagents. Tokens before and after show what each one dropped.
- **Files read again and again**: one agent read the file 5 times or more, whole or in parts. A large file near the top may be worth splitting. **Nothing new** counts reads that returned text the agent had already read.
- A dash means that the harness does not log the number, not zero. The report says which harness.

## Reading `cache`

- Covers the `claude-code` harness only. The main conversation's cache lasts 1 hour on a subscription and a subagent's 5 minutes, unless `promptCacheTtl` or `subagentPromptCacheTtl` says otherwise. Each use starts the time again.
- **Wasted** is the price of writing lost context again, less the price of reading it. These are API prices, not what a subscription charges.
- **With the other one** is what the same writes would have cost with the other lifetime. Suggest `subagentPromptCacheTtl` only when it is clearly lower: 1-hour writes cost more.
- **What ran while it expired** names the call that filled at least half of the pause. "Nothing, or a background job" means that the agent was idle, for example until a person or another agent answered.
- **Gone before it expired** has no cause in the log. A changed tool list, setting or old image can do it.

## Metric interpretation

- **R:E** (Read:Edit ratio): higher means more research-first. Very low values can indicate edit-first behavior.
- **Blind%**: edits to a file without a successful Read before the edit in the session. Lower is better. Harnesses that do not record it are left out, as in every ratio.
- **Frust%**: prompts matched by the active profile's frustration markers. Lower is better.
- **Hook%**: tool calls blocked by hooks or permission rules.
- **Tool%**: genuine tool errors such as broken commands, network, or filesystem failures.
- **Cost**: joined API-rate estimate from aiusage when available. `?` means that no usage that day has a known price, `≥` that some of it has none, so the real cost is higher.
- **Harness coverage**: short coverage note when multiple harnesses contributed. Single-harness reports stay compact.

Band thresholds live in the profile, where `calibrate` updates them. Reports do not display them.

## When not to use this tool

- AI spend or token questions: use the `aiusage` skill.
- Archive sync or backup questions: use the `session-archive` skill.
- Time spent on a topic, issue or refactor: use the `topic-time` skill.
