# Your time: hands-on and supervised

Assistant(A) is agent-active time. It excludes the person's reading and typing. Time before a shell command you ran yourself, and between it and your next input, is also excluded. After a tool result, up to 75 seconds before your input still counts as agent time. Reports also estimate the person's own time, following the open-source agent-hours tool (`topic_time/human.py`). Both figures are inferred from log timestamps, not measured.

## Human input

Human input is a prompt the person typed or queued, an interrupt, or an answer to an agent question or plan approval.

- Claude Code records are judged by `origin` / `promptSource`. Older logs fall back to rejecting injected text.
- Codex prompts count only in threads a person drives. That excludes `exec` and threads another agent starts.
- Pi, Copilot and OpenCode logs carry no such signal, so every root prompt counts there.
- Subagent messages are automated: its prompts, plan approvals and results never count, and neither do task notifications. Only the person's answer to a subagent's own question tool counts (`AskUserQuestion`, `ask_user`, `request_user_input`, `question`).
- For Claude Code, decision results that Claude Code wrote itself, such as validation errors and hook denials, do not count. The other adapters count every answer to a question.
- Answers alone do not make a session human-driven.

## Hands-on

Hands-on is the gap from the agent's latest event to the next human input. The event is a reply, tool call or tool result. If you send input during an unfinished tool call, only estimated typing time counts, even when a parallel tool has already returned.

Subagent activity, in the foreground or background, is never something you read or a sign that the agent stopped, so the gap starts at the main agent's latest event. A subagent's question to you is the exception and starts a wait like the main agent's. Pi logs do not mark subagents. A Codex subagent whose main thread is not archived is a session of its own with no human time.

The count is length-aware. Each gap has a budget made of three parts:

- 20 s orientation.
- Reading the agent's last reply before your input at 238 words a minute, the mean silent-reading rate for non-fiction (Brysbaert 2019). Progress messages during a run are watched, which is supervised time, so they are not re-read. Model thinking is not part of the reply.
- Typing your input at 52 words a minute, the mean of 136 million keystrokes (Dhakal et al. 2018). Words past 150 count as pasted and are read instead.

A gap within the larger of `--human-cutoff` and twice the budget counts in full. The cutoff defaults to 10 minutes, config `defaults.human_cutoff_min`. A longer gap is time away and earns only the budget, since the output was still read and the reply still written. The speeds are population means, not calibrated to you.

## Supervised

Supervised is the agent's active time between two inputs. It counts only when the agent had stopped: its last event was a reply, or a question or plan waiting on you. A message sent mid-run is hands-on, not proof you watched the run.

The time is weighted by how fast the person reacted when the agent stopped, after subtracting the time to read its last reply and type the input: 100% within 30 s, 50% within 5 min, else 0. A reaction slower than the cutoff earns nothing. Supervised time credits at most the 30 minutes before the reaction and skips silent stretches longer than the cutoff.

## Totals and output

- Totals put all kept sessions on one timeline, so parallel sessions count once. Per-session rows can add up to more than the total.
- Free-text reports show Hands-on and Supervised columns per session. Every report that keeps a session prints a "Your time (uncalibrated estimate)" line. It also prints the hands-on total at 1, 2, 3, 5, 10 and 15 minute cutoffs plus the one in use, marked `*`, which shows how much the figure depends on the cutoff. Supervised time is not swept.
- JSON has per session `hands_on_min` and `supervised_min`. The top level has `total_hands_on_min`, `total_supervised_min`, `per_day_hands_on`, `per_day_supervised`, `hands_on_by_cutoff_min` (keyed by cutoff, e.g. `"10"`, `"7.5"`) and `human_cutoff_min`. The totals are sums of the per-day maps, and session rows are summed the same way.
- Human time is split at UTC midnight. The agent `per_day_*` maps put each gap on its start date.
- Plan approvals (`ExitPlanMode`) are decision waits like `AskUserQuestion`. They count as human time, are left out of Assistant(A), and stop the dominant-bracket extension. Another tool that runs beside a question still counts as agent time until it returns.

## Limits

Nothing here sees editor, browser or meeting time, and the weights are not calibrated against measured time.
