# How mission-keeper works

## The check, step by step

1. A hook fires after tool calls, when a prompt is submitted and when the agent stops. It can deliver a waiting report or start a check once the interval has passed, 10 minutes by default. The first event of a session starts the clock. A kernel file lock per session (`check.lock`) lets only one check run at a time. The kernel releases it when the process exits, however it exits. Subagent events are skipped, and nothing fires while a session is idle.
2. The script reads the session log in order and works out the goal itself, without a model. It reads Claude Code's `.jsonl` or Copilot CLI's `events.jsonl` and tells them apart line by line. Copilot has no `/goal`, so there everything the person asked is the goal. Its subagent events (`agentId`) and the reminders Copilot injects (`transformedContent`) are left out.
   - `/goal <text>` sets the goal, word for word. Any text does, including a mistyped `clear`.
   - `/goal clear`, the harness's `Goal cleared` output, or a `goal_status` record saying the active goal was met clears it.
   - A `goal_status` record that restates a different goal sets that goal. This covers a goal set some other way, such as a proposal the person approved.
   - Messages the person typed count, including those typed while the agent was busy, which the log records only as queued commands. Harness text does not count: reminders, notifications, `!` shell commands and their output, `Goal check-in:` messages, the Stop-hook notice, and this tool's own reports.
3. A triage stage decides what, beyond the request and the newest activity, the checker gets. The script builds an index without a model:
   - Documents, up to `triage.max_candidates`, each with an id (`D1`, `D2`, ...), path, size, change time and first three lines: files the person's messages or the agent's tool calls mention that exist in the project or in `~/.claude/plans`; root files named MISSION, PLAN, HANDOFF, ROADMAP, TODO, AGENTS, CLAUDE or README; `openspec/changes/*/{proposal,design,tasks}.md` and their specs; `.claude/plans/**` and `docs/**`, newest first. Every candidate must resolve, symlinks followed, to a file inside the project or in `~/.claude/plans`, outside the skipped folders (`data`, `private`, `logs`, `archive`, `node_modules` and the like).
   - Earlier activity: the session cut into segments (`A1`, `A2`, ...). A segment starts at each message from the person and once the current one holds 4,000 characters, so finished segments keep their ids as the session grows. Segments are offered newest first, up to `triage.max_segments`, each with its size, the person's message that starts it, the tools used, and its first and last steps.
   - A summary of the last twelve activity entries. The checker determines how much recent activity fits after reading the selected documents, then adds any selected older activity that fits.

   The index, the request and `prompts/triage.md` go to a cheap model (`triage.model`), capped at `triage.budget_chars` and `triage.budget_bytes`; entries that do not fit are left out whole and counted. It answers with JSON: `{"documents": [{"id": "D2", "why": "..."}], "activity": ["A5"]}`. The script accepts only ids or paths it offered, takes at most `triage.max_picks` documents, and reads the files itself.

   The answer is cached for the session and project in `triage.json`. Triage runs again when the project or goal changes, the person sends a message, or a chosen file disappears, so most checks make one model call. With nothing to offer it makes no call. If triage fails or picks nothing, the check runs on the request, `plan_files` and the newest activity. `triage.enabled: false` turns it off. Files in `plan_files` are always included when they exist at or above the project.

   This stage replaces an earlier finder stage that picked documents only: one cheap call now chooses both documents and activity, and sees the request once.
4. The script composes one prompt: the instructions from `prompts/check.md`, then three sections.
   - `# PLAN` starts with what the person asked for. When a goal is active, that is `## Active goal (set by the person; from the session log)` with the goal verbatim, then `## Guidance from the person since the goal was set`. When no goal is active, it is every message of the session, which together form the assumed goal. Either list is capped at `guidance_chars`. Long messages are clipped to a common length first. The oldest are left out only when even short clips do not fit, and the newest is always kept. The plan documents follow, capped by `triage.file_chars` per file and `triage.total_chars` in all.
   - `# PLAN CHANGES` shows each document's diff against the copy kept at this session's last successful check of the same project, plus documents newly included, no longer included or unreadable this time, capped at `changes_chars`. The copies are replaced only when the checker's answer has a `VERDICT:` line, and an unreadable document keeps its last readable copy, so an edit is not lost between checks.
   - `# SESSION` gets the room the rest leaves. When the triage model picked earlier segments, up to a third of it goes to `## Earlier activity the triage model picked as relevant, oldest first`. The rest is `## Most recent activity, oldest first`: the person's messages, the agent's text cut short, its tool calls, and harness text marked as such, newest kept.

   The whole prompt stays within `budget_chars` and `budget_bytes` (40,000 and 80,000 by default); only a plan too large on its own cuts the end off. Every cut falls on a character boundary.
5. The prompt goes on the stdin of the command for the configured `tool` (`copilot`, `claude` or `codex`), in non-interactive mode with local session history enabled. [The configuration reference](../skills/mission-keeper/references/configuration.md#tools) lists each command. On stdin it never appears in `ps` and has no argument-size limit. The triage stage uses the same command with its own model unless `triage.argv` is set. Each answer is cut to the stage's `output_chars` before it is read. Both run with `MISSION_KEEPER_INNER=1`, so mission-keeper's own hooks stay silent in those model sessions.
6. An `ON TRACK` verdict says nothing at all. The hook exits 0 with no output, and the run is only kept in the data folder. Any other verdict goes to the session as described below for each harness. It arrives as a monitor's advice, marked as not coming from the person. The report starts at the checker's last line beginning `VERDICT:`, so narration before it is dropped. Only that line decides the class.

## Claude Code and Copilot CLI

It works in Claude Code and GitHub Copilot CLI 1.0.x. The two differ only in how a check runs and how its verdict arrives.

Claude Code runs the hook in the background (`asyncRewake`). A check runs in the hook, and a verdict that is not on track wakes the agent through exit code 2 and stderr.

Copilot CLI runs hooks in the foreground, ignores `asyncRewake`, and shows exit-2 stderr only to the person, never to the model. So the hook starts the check in a detached process and returns at once. A verdict that is not on track is saved as `pending-report` in the session folder. The session's next PostToolUse, UserPromptSubmit or Stop event of the main agent delivers it. After a tool call or on a prompt it arrives as `additionalContext`. On Stop it arrives as a Stop block (`decision: block`), which Copilot turns into a new message so the agent carries on.

- A verdict that is ready while the session is idle waits for the next prompt.
- A verdict older than two check intervals is dropped. That age is at least 10 minutes and at most an hour.
- In a probe, a check still running when a `copilot -p` run exited did not finish.

Copilot sends `transcript_path` on Stop only, so on other events the log is `$COPILOT_HOME/session-state/<session id>/events.jsonl` (default `~/.copilot`). The hook knows it runs in Copilot from the log: a path of that shape, or Copilot events in its first lines. Only when the log does not say does it go by the environment Copilot sets (`COPILOT_CLI`, `COPILOT_PROJECT_DIR`), since a Claude Code started from a Copilot shell inherits those.

## Hook commands

- `hook` reads a hook event on stdin: `session_id`, `transcript_path`, `cwd`, `hook_event_name`. `CLAUDE_PROJECT_DIR`, which Copilot also sets, takes precedence over `cwd` as the project. In Claude Code, when a check finds drift, it prints the verdict on stderr and exits 2. Otherwise it exits 0 silently. In Copilot CLI it exits 0 and prints JSON on stdout only when it delivers a waiting verdict.
- `hook-worker` is internal: the detached check a Copilot CLI hook starts. Its output goes to `worker.log` in the session folder, replaced on each check.

For idle post-tool events the launcher can exit before starting Python. Python leaves an `idle-gate-v1` marker with a fingerprint of the loaded configuration and a conservative interval in whole seconds. The launcher checks the current config, clock, lock and queued output. Saved error files are diagnostic history. Prompt and stop events run Python. The gate uses Perl with core modules when available and hands ambiguous events to Python with their stdin bytes intact.

## Other commands

`check --transcript FILE [--project DIR] [--plan FILE] [--session ID]` runs one check now on a Claude Code or Copilot CLI log and prints the verdict. It exits 1 when nothing the person asked is readable in the log. Then, on stderr, it prints the run directory, the chosen documents and earlier segments, each stage's wall time, the prompt size in characters and bytes, and the number of model calls.

## Effectiveness metrics

`mission-keeper stats [--json]` reads retained hook and manual runs in the configured data directory. Evals use their own results. The attempt count covers recorded runs, including failures preparing or reading input. An interval skip or a readable log with nothing to judge does not count. A checker that returns output completes the check, even if its output has no recognized verdict. Checker durations show their sample size and include timed failures. Incomplete historical records can leave outcomes or durations unknown.

An alert is generated when a hook check returns a report for the agent, including an unclassified report. Delivery means the hook successfully wrote the report to the harness's delivery channel. The harness provides no acknowledgment that the agent saw or acted on it. Stats records expired reports separately and treats reports without a receipt as unknown, including ones still pending. Older non-on-track run records do not distinguish manual output from hook alerts, so their generation is unknown unless there is other recorded evidence.

For each delivered alert, stats looks for a recognized verdict from a check started after delivery in the same session. It reports whether any later check returned `ON TRACK`, whether the later checks with known verdicts only found other verdicts, or whether the follow-up is unknown. These observations cannot establish what caused a change.

```sh
mission-keeper assess ALERT_ID --relevance relevant --correction corrected
```

Use the ID shown in the delivered alert or in `stats`. The available labels are `relevant` or `false-alarm`, and `corrected` or `not-corrected`. Repeat the command to revise an assessment. Unassessed alerts remain unknown.

## Outputs and cleanup

Each run directory, `runs/<session>/<time>-<suffix>/` in the data folder, keeps:

- `prompt.md`, exactly what the checker was sent;
- `verdict.md`;
- `triage-prompt.md` and `triage-output.md`, when the triage model ran;
- `run.json`, with triage picks, triage or checker errors, stage timings, prompt size, and model call count.
- `metrics.json`, `alert-receipt.json` and `assessment.json` record check outcomes and timing, delivery or expiry, and human ratings as applicable. These files contain only labels and timings. Stats derives opaque alert IDs from the existing run directories. Metrics write failures leave checks and delivery available.

Mission Keeper retains all check runs, including failed checks, and leaves each harness's local session history in place. The former `keep_runs` setting has no effect.

`sessions/<session>/` in the data folder holds the clock, the lock file, the triage cache, the document copies behind the diff (one `plan-seen-<key>.json` per project), the last checker error and, in Copilot CLI, a verdict waiting for delivery and `worker.log`. Session and run folders are owner-only (0700). A hook failure outside a session goes to `last-error` in the configured data folder. The data folder holds raw session and document text, so one inside the marketplace checkout is refused: commands exit 1, and the hook exits 0, leaving the reason in the default data folder when that is usable.

The hook updates clocks, caches and logs as checks run, clears resolved errors and consumes pending reports on delivery or expiry. The verdict from a successful check stays in its run folder. Eval output has its own five-run limit.

## Failure modes

- Checker failures update `last-error` and the session failure streak. After three consecutive unsuccessful checks, including due checks deferred by backoff, Mission Keeper queues one notice per session. Claude Code shows it via a synchronous prompt or Stop hook. Copilot emits it on a post-tool or prompt event without a Stop block. Success clears the session streak and error. The notice remains capped at one for that session. `status`, `doctor --offline`, and `stats` show active backoff, failure reasons and saved-error metadata. The error text remains in the appropriate session or data directory.
- For quota, rate limits and unavailable or unknown models, each stage tries its configured `fallback_models` in order. The default list is empty. With a provider reset or retry time, a model stays in backoff through that time. Otherwise the wait starts at five minutes for quota and one minute for other eligible failures, doubles on retries, and is capped at one hour. Editing the configuration invalidates its previous backoff. If all checker models are cooling down, the check is recorded as deferred and skips triage. Timeouts and bad answers do not trigger fallbacks. Run records and metrics identify the model that answered when the tool was given a model name.
- When a standard CLI name is missing from PATH, a check can reuse the last absolute executable path that returned successfully and is still executable. PATH lookup takes precedence. A missing executable without a usable cached path enters the same failure streak.
- Finder failing, timing out or answering with paths it was not offered: the check runs without those documents, and the error is in `run.json`.
- Bad hook input: the hook exits 0 and touches nothing. That covers input that is not JSON, a subagent event, a session id with characters other than letters, digits, `-` and `_`, and a missing transcript.
- The way a met goal is recorded is read from current Claude Code logs (`goal_status` with `met: true`). If the harness changes that record, a met goal stays active until the next `/goal`.
- The verdict is one model's opinion of an extract. The agent is told to weigh it, not obey it.
