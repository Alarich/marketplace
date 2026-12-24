---
name: topic-time
description: Report assistant-active time spent on a free-text topic by keyword-searching the local AI session archive. Use whenever the user asks how long they worked on a feature, issue key, refactor thread, codebase area, or other topic. Jira-shaped keys are supported with optional expansion/worklog metadata. Output is assistant-active time plus an estimate of the person's own hands-on and supervised time.
argument-hint: "<free-text topic or Jira key>"
---

# topic-time: assistant-active time on a topic

## Running the tool

`topic-time` in the commands below means the executable `${CLAUDE_PLUGIN_ROOT}/bin/topic-time`. If that variable appears unexpanded, the plugin root is the folder two levels above this skill's real folder, after resolving symlinks such as `.agents/skills/<name>` (`<plugin root>/skills/topic-time/`). Use the full path unless `command -v topic-time` already finds it. `session-archive` below is the session-archive plugin's own executable. Its skill explains how to run it.

## Setup and configuration

Config lives at `<config home>/topic-time/config.json` (default `~/.config/ai-dev-tools/topic-time/config.json`; `topic-time paths` prints it). The private search prefilter lives under `~/.local/share/ai-dev-tools/topic-time/search-index/` by default. See [references/configuration.md](references/configuration.md) for every key, defaults, what to ask at setup, and a worked example. Topic-time works from built-in defaults. If the user wants overrides, run `topic-time init` and edit the file with their consent.

## Readiness check

Before estimating time, run:

```sh
topic-time doctor
```

If `doctor` fails, stop and show its output. Resolve the reported config error or, when the archive is missing, use the existing mirror with `--archive-root` or run `session-archive sync`. Then rerun `doctor`. Warnings about incomplete or failed sync metadata are informational. Do not stop for them.

## What this tool is

`topic-time report` walks the local AI session archive (the session-archive plugin's mirror, by default `~/.local/share/ai-dev-tools/session-archive/`), normalizes supported harness sessions (`claude-code`, `pi`, `copilot`, `codex`, `opencode`) through built-in adapters, brackets each candidate session by keyword-match boundaries, drops it if it falls below the density threshold, and aggregates active time per day and per keyword. With `--jira` (or config `jira.expand: true`), Jira-shaped keys are expanded to subtasks, Jira metadata is fetched in batched REST calls, fall back to `topic-time worklogs` when worklog history is truncated, detect inflated multi-day sessions, and render a ready-to-paste markdown report.

The script does all of this. Your job is to pick keywords, decide whether the archive needs a sync, and optionally add one short interpretive paragraph after the rendered output.

## Freshness gate

The archive is the data source. If it is stale, recent work is missing and totals undercount. By default topic-time reads every archived harness namespace it supports (`claude-code`, `pi`, `copilot`, the OpenAI CLI's `codex` namespace, and `opencode`). session-archive mirrors them under `hosts/<host>/harnesses/<harness>/`.

After `topic-time doctor` passes:

1. Inspect archive freshness with `session-archive report` or archive metadata when needed.
2. If the topic may include today's or recent work and the archive is stale, run:

   ```sh
   session-archive doctor
   session-archive sync
   ```

   If `doctor` fails, stop and show the failure. If `sync` reports offline or unresolvable optional hosts, unsupported or absent harnesses, or incomplete per-host metadata, treat that as informational and continue with the topic-time report against the existing mirror. Do not block topic-time on normal partial host availability.
3. If a kept session looks in progress or ended in the last few minutes, tell the user to rerun after a later sync for final numbers. Mention partial sync warnings only as a possible undercount for work that exists only on hosts that are unreachable now.

## Pick keywords and run report

From the user's topic, extract distinctive tokens:

- Jira-shaped keys copied from the user's request: pass them verbatim and add `--jira` so the script expands each to subtasks and fetches Jira metadata. Without `--jira` (and with config `jira.expand` unset) every keyword is free text, so a word like `gpt-5` is never sent to Jira. `--no-jira` overrides a config that turns it on. Either way, `DEMO-1` does not match `DEMO-10`.
- Free-text topics: pick two to four proper nouns, distinctive terms, file or path fragments, or branch words. One keyword is enough when it is distinctive.

Then run:

```sh
topic-time report --keywords K1,K2,...
```

If the user names a period ("this sprint", "last month", "since March"), or the topic has a known start date, pass `--since YYYY-MM-DD` to match. For a closed period such as last month, also pass `--before YYYY-MM-DD` with the first day after the requested period. Both bounds filter by session start. `--cwd-match GLOB` narrows the search further when the work is in one repo.

Reports build a private prefilter as they run. A whole-archive benchmark took about 10 seconds warm for a no-hit phrase and 5½ minutes for a rare phrase. Use `topic-time index` to prebuild the cache and use the user's date bounds when available. `--no-index` forces a scan. Pass `--workers 1` for serial parsing.

Optional flags: `--since YYYY-MM-DD`, `--before YYYY-MM-DD`, `--cwd-match GLOB`, `--jira` / `--no-jira`, `--no-index`, `--json`, `--markdown`, `--density-threshold N`, `--user-density-threshold N`, `--human-cutoff MINUTES`.

Default output is the human-readable markdown table report in every command context, including pipes and agent command runners. Use `--json` only for tooling.

## Surface the rendered output

The script emits the canonical report:

- Header line for Jira topics.
- Window and archive-freshness lines.
- Main table:
  - Jira topics: Subtask × Status × User × Assistant(A) × API × API$, grouped by Jira parent key.
  - Free-text topics: per-session fallback table sorted by active time, with Hands-on and Supervised columns.
- "Your time (uncalibrated estimate)" line: hands-on and supervised totals, and hands-on at cutoffs from 1 to 15 minutes plus the one in use, marked `*`.
- A pricing notice when some cost is unknown: prices come from aiusage's cached LiteLLM list (a Pi or OpenCode log's own cost is used where stated), `?` means no price, `≥$X` is a total that leaves unpriced models out, and `aiusage sync --refresh-pricing` fills the list.
- AI-coverage and API-ratio notes.
- Daily cadence table for Jira topics.
- Inflated-session warning block when multi-day sessions are likely upper bounds.
- Legend.

Present this output as-is. Optionally add a two or three sentence interpretation based on facts the script printed.

Do not:

- Re-render the table or cadence yourself.
- Group subtasks into your own project-specific buckets.
- Run `jira issue list` yourself. With `--jira` the script does Jira expansion.
- Decide whether to call the worklog helper. The script detects truncated worklog history.

## Stock invocations

```sh
topic-time report --keywords <jira-key> --jira
topic-time report --keywords <jira-key-1>,<jira-key-2> --jira
topic-time report --keywords aiusage,pricing --since 2026-04-01
topic-time report --keywords example-feature --cwd-match '*example*'
topic-time report --keywords example-feature --human-cutoff 5
topic-time candidates --keywords <jira-key> --since 2026-04-01
topic-time show <sid> --sample 8
topic-time worklogs --issues <jira-key-1>,<jira-key-2>
```

`candidates` (raw walk), `time <sid>...` (manual aggregation), `show <sid>` (sample prompts), and `worklogs` (Jira and Tempo detail) are also available. `candidates` and `show` can include raw archive snippets or sampled prompts. Use them for local diagnosis, but do not paste their raw text into public or shared output unless the user explicitly asks and the content is synthetic or already public-safe.

## Output behaviour notes

- Markdown table output is the default everywhere. Use `--json` for `topic-time report ... --json | jq .`.
- If Jira credentials are unavailable or auth fails, the report still renders archive-only data and prints at most a short stderr note.
- Truncated worklogs fall back to `topic-time worklogs` automatically, with a bounded timeout.
- Raw diagnostic commands such as `candidates` and `show` may expose private session text. By default, summarize counts and IDs instead of reproducing snippets.

## Caveats users should know

- Mixed-harness reports show source harnesses only when more than one contributes. Single-harness reports stay compact.
- History that a Pi fork or clone copied is skipped when a parent session is declared. Pi session names are searchable metadata, but a name match does not set the time bracket.
- Multi-day sessions can inflate Assistant(A) above attended time. Treat flagged sessions as upper bounds.
- A session that mentions multiple keys is split among them in proportion to mentions, so per-key totals sum without double-counting.
- Assistant-active time excludes the user's reading and typing, meetings, browser and IDE work, and thinking away from the terminal.
- Hands-on and Supervised are inferred from log timestamps, not measured, and are uncalibrated. Say so when quoting them. The cutoff line shows how much they depend on the chosen cutoff. Time in the editor, browser or meetings appears nowhere.
- API time is only model and API wait time. It excludes tool and subagent runtime.
- A stale archive undercounts recent work.
- Incomplete or failed sync metadata for optional hosts or absent harnesses is informational. Report from the current mirror anyway and mention only possible undercount for unreachable hosts.

## When not to use this tool

- AI spend or token questions: use the `aiusage` skill.
- Archive sync or backup questions: use the `session-archive` skill.
- Session quality or index questions: use the `session-analyzer` skill.
