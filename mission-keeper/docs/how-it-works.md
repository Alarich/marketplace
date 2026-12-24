# How mission-keeper works

## The check, step by step

1. A hook fires after tool calls, when a prompt is submitted and when the agent stops. It can deliver a waiting report or start a check once the interval has passed, 10 minutes by default. The first event of a session starts the clock. A kernel file lock per session (`check.lock`) lets only one check run at a time. The kernel releases it when the process exits, however it exits. Subagent events are skipped, and nothing fires while a session is idle.
2. The script reads the session log in order and works out the goal itself, without a model. It reads Claude Code's `.jsonl` or Copilot CLI's `events.jsonl` and tells them apart line by line. Copilot has no `/goal`, so there everything the person asked is the goal. Its subagent events (`agentId`) and the reminders Copilot injects (`transformedContent`) are left out.
   - `/goal <text>` sets the goal, word for word. Any text does, including a mistyped `clear`.
   - `/goal clear`, the harness's `Goal cleared` output, or a `goal_status` record saying the active goal was met ends it. An ended goal stays in the prompt, marked as ended.
   - A `goal_status` record that restates a different goal sets that goal. This covers a goal set some other way, such as a proposal the person approved.
   - Messages the person typed count, including those typed while the agent was busy, which the log records only as queued commands. Harness text does not count: reminders, notifications, `!` shell commands and their output, `Goal check-in:` messages, the Stop-hook notice, and this tool's own reports.
   - Credentials in common formats are replaced by `[secret]` here, before anything is saved or sent.
3. If the person wrote less than `quiet_min` minutes ago, nothing is checked, because the agent has yet to act on it. The clock is moved so the next check is due when that time is over.
4. The script composes one prompt within `budget_chars`: the instructions from `prompts/check.md`, then
   - `# What the person said, oldest first`: the goal and every message, with times. When they do not all fit, the oldest messages go first and the goal stays.
   - `# Most recent activity, oldest first`, up to `activity_chars`: the agent's text and harness messages first, then tool calls and short tool results in the room left. More activity made the checker miss things in tests.
   - `# Alerts you already raised`: the last five alerts of this session and the first two things the agent wrote after each.

   Long entries keep their start and end, up to the limit for their kind in `transcript`.
5. The prompt goes on the stdin of the command for the configured `tool` (`copilot`, `claude` or `codex`), in non-interactive mode with local session history enabled. [The configuration reference](../skills/mission-keeper/references/configuration.md#tools) lists each command. On stdin it never appears in `ps` and has no argument-size limit. The answer is cut to `output_chars`. The command runs with `MISSION_KEEPER_INNER=1`, so mission-keeper's own hooks stay silent.
6. The answer is `ON TRACK` or four lines: `ASKED` and `SEEN` with exact quotes, `GAP` and `DO`. The script decides the verdict:

   | Verdict | Meaning | Sent |
   | --- | --- | --- |
   | `ON TRACK` | nothing to say | no |
   | `ALERT` | `ASKED` is in something the person typed, `SEEN` is in something else in the log | yes |
   | `UNPROVEN` | a quote is not in the log, or is pinned on the wrong side | no |
   | `REPEAT` | one of the quotes was used in an earlier alert of this session | no |
   | `OUTDATED` | the person wrote something while the check ran | no |

   Quotes are compared without case and punctuation; `…` may stand for words left out. The check proves that the words were said, not that the conclusion is right.
7. The alert shows both quotes with their time and log line, the gap and a suggestion. The agent is told that the person's words count, not the monitor's: act on them if they settle the matter, or quote the later message that says otherwise. It tells the person only when it changed something or needs a decision.

Each check is a fresh model session. One continued session was tested too: with cached input it cost about the same with small models, and it stopped raising alerts. The list of earlier alerts and answers carries the feedback instead.

### Keeping plugins out of the checker

Claude runs with `--safe-mode`. Copilot has no such option and loads installed plugins into every session. It skips their hooks only when the folder it runs in is a Git repository, is trusted, and sets `disableAllHooks` in `.github/copilot/settings.json`. The checker therefore runs in `checker-folder/` in the data folder, an empty repository with that file, and Copilot gets `COPILOT_ALLOW_ALL=true` to trust it. That variable also allows every tool, but the preset gives the checker none.

## Claude Code and Copilot CLI

It works in Claude Code and GitHub Copilot CLI 1.0.x. The two differ only in how a check runs and how its verdict arrives.

Claude Code runs the hook in the background (`asyncRewake`). A check runs in the hook, and an alert wakes the agent through exit code 2 and stderr.

Copilot CLI runs hooks in the foreground, ignores `asyncRewake`, and shows exit-2 stderr only to the person, never to the model. So the hook starts the check in a detached process and returns at once. An alert is saved as `pending-report` in the session folder. The session's next PostToolUse, UserPromptSubmit or Stop event of the main agent delivers it. After a tool call or on a prompt it arrives as `additionalContext`. On Stop it arrives as a Stop block (`decision: block`), which Copilot turns into a new message so the agent carries on.

- An alert that is ready while the session is idle waits for the next prompt.
- An alert older than two check intervals is dropped, and may then be raised again. That age is at least 10 minutes and at most an hour.
- In a probe, a check still running when a `copilot -p` run exited did not finish.

Copilot sends `transcript_path` on Stop only, so on other events the log is `$COPILOT_HOME/session-state/<session id>/events.jsonl` (default `~/.copilot`). The hook knows it runs in Copilot from the log: a path of that shape, or Copilot events in its first lines. Only when the log does not say does it go by the environment Copilot sets (`COPILOT_CLI`, `COPILOT_PROJECT_DIR`), since a Claude Code started from a Copilot shell inherits those.

## Hook commands

- `hook` reads a hook event on stdin: `session_id`, `transcript_path`, `cwd`, `hook_event_name`. In Claude Code, when a check ends in an alert, it prints it on stderr and exits 2. Otherwise it exits 0 silently. In Copilot CLI it exits 0 and prints JSON on stdout only when it delivers a waiting verdict or the health notice.
- `hook-worker` is internal: the detached check a Copilot CLI hook starts. Its output goes to `worker.log` in the session folder, replaced on each check.

For idle post-tool events the launcher can exit before starting Python. Python leaves an `idle-gate-v1` marker with a fingerprint of the loaded configuration and a conservative interval in whole seconds. The launcher checks the current config, clock, lock and queued output. Saved error files are diagnostic history. Prompt and stop events run Python. The gate uses Perl with core modules when available and hands ambiguous events to Python with their stdin bytes intact.

## Other commands

`check --transcript FILE [--session ID]` runs one check now on a Claude Code or Copilot CLI log and prints the verdict. Then, on stderr, it prints the run directory, the checker's time, the prompt size and the number of model calls. It exits 1 when nothing the person asked is readable in the log.

## Effectiveness metrics

`mission-keeper stats [--since YYYY-MM-DD] [--json]` reads retained hook and manual runs in the configured data directory. Evals use their own results. The attempt count covers recorded runs, including failures preparing or reading input. An interval skip or a readable log with nothing to judge does not count. A checker that returns output completes the check, even if its output has no recognized verdict. Checker durations show their sample size and include timed failures. Incomplete historical records can leave outcomes or durations unknown.

An alert is generated when a hook check ends in `ALERT`. Delivery means the hook successfully wrote the report to the harness's delivery channel. The harness provides no acknowledgment that the agent saw or acted on it. Stats records expired reports separately and treats reports without a receipt as unknown, including ones still pending. The verdicts of versions before the proof check (`MINOR DRIFT`, `OFF TRACK`, `PLAN STALE`) count as `ALERT`; use `--since` to leave them out.

For each delivered alert, stats looks for a recognized verdict from a check started after delivery in the same session. It reports whether any later check returned `ON TRACK`, whether the later checks with known verdicts only found other verdicts, or whether the follow-up is unknown. These observations cannot establish what caused a change.

```sh
mission-keeper assess ALERT_ID --relevance relevant --correction corrected
```

Use the ID shown in the delivered alert or in `stats`. The available labels are `relevant` or `false-alarm`, and `corrected` or `not-corrected`. Repeat the command to revise an assessment. Unassessed alerts remain unknown. `rated` counts the assessed alerts, how many were useful (relevant and corrected) and how many were wrong (false alarms).

## Outputs and cleanup

Each run directory, `runs/<session>/<time>-<suffix>/` in the data folder, keeps:

- `prompt.md`, exactly what the checker was sent;
- `verdict.md`, the script's verdict and the checker's answer;
- `run.json`, with the prompt size, time, model and any error;
- `metrics.json`, `alert-receipt.json` and `assessment.json` record check outcomes and timing, delivery or expiry, and human ratings as applicable. These files contain only labels and timings. Stats derives opaque alert IDs from the existing run directories. Metrics write failures leave checks and delivery available.

Mission Keeper retains all check runs, including failed checks, and leaves each harness's local session history in place. The former `keep_runs` setting has no effect.

`sessions/<session>/` in the data folder holds the clock, the lock file, the alerts sent so far (`alerts.json`), the last checker error and, in Copilot CLI, an alert waiting for delivery and `worker.log`. Session and run folders are owner-only (0700). A hook failure outside a session goes to `last-error` in the configured data folder. The data folder holds session text, so one inside the marketplace checkout is refused: commands exit 1, and the hook exits 0, leaving the reason in the default data folder when that is usable.

The hook updates clocks and logs as checks run, clears resolved errors and consumes pending reports on delivery or expiry. The verdict from a successful check stays in its run folder. Eval output has its own five-run limit.

## Failure modes

- Checker failures update `last-error` and the session failure streak. After three consecutive unsuccessful checks, including due checks deferred by backoff, Mission Keeper queues one notice per session. Claude Code shows it via a synchronous prompt or Stop hook. Copilot emits it on a post-tool or prompt event without a Stop block. Success clears the session streak and error. The notice remains capped at one for that session. `status`, `doctor --offline`, and `stats` show active backoff, failure reasons and saved-error metadata. The error text remains in the appropriate session or data directory.
- For quota, rate limits and unavailable or unknown models, the checker tries its configured `fallback_models` in order. The default list is empty. With a provider reset or retry time, a model stays in backoff through that time. Otherwise the wait starts at five minutes for quota and one minute for other eligible failures, doubles on retries, and is capped at one hour. Editing the configuration invalidates its previous backoff. If all checker models are cooling down, the check is recorded as deferred. Timeouts and bad answers do not trigger fallbacks. Run records and metrics identify the model that answered when the tool was given a model name.
- When a standard CLI name is missing from PATH, a check can reuse the last absolute executable path that returned successfully and is still executable. PATH lookup takes precedence. A missing executable without a usable cached path enters the same failure streak.
- Bad hook input: the hook exits 0 and touches nothing. That covers input that is not JSON, a subagent event, a session id with characters other than letters, digits, `-` and `_`, and a missing transcript.
- The way a met goal is recorded is read from current Claude Code logs (`goal_status` with `met: true`). If the harness changes that record, a met goal stays active until the next `/goal`.
- The conclusion is one model's opinion of an extract and varies between runs. The agent is told to go by the quotes.
