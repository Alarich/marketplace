# Harness coverage

`session-analyzer sync` indexes archived harness namespaces only. It does not read live harness home directories.

## Supported inputs

- Claude Code legacy archive: `hosts/<host>/projects/**/*.jsonl[.gz]`. Records that a fork or resumed transcript copies from an earlier one count once per host, for the first transcript read. The copy still gets its own session row. A response written as several records counts once, with its largest token total. Subagent logs, including those of workflow runs in `<sid>/subagents/workflows/<run>/`, count toward the parent session. Their prompts come from the parent agent, so they do not count as user prompts. Neither does text that Claude Code inserts itself, such as meta records, compaction summaries, system reminders, task notifications and slash-command records.
- Pi archive: `hosts/<host>/harnesses/pi/sessions/<pi-session-dir>/*.jsonl[.gz]`
- Codex archive: `hosts/<host>/harnesses/codex/sessions/**/*.jsonl[.gz]`. Assistant-role messages and `agent_message` response items count as assistant events. Web searches and tool-discovery requests count as tool calls, and tool-discovery responses count as results. State snapshots and inter-agent turn metadata contribute no tool or token counters. Token counts come from `token_count` events, as in aiusage, and `output_tokens` already include reasoning. Cache writes are counted apart from input, and estimated like in aiusage when a log does not report them. Supplementary `token_usage_record` telemetry can overlap those events, so the analyzer does not add it. Usage present only in that telemetry is omitted. A forked thread's replay is skipped until a task start at or after the fork. Repeated identical `token_count` events are counted once. The provider comes from the session header's `model_provider`, or `openai` when it is absent. A call counts as a tool error when its output header reports a nonzero exit code or a failed call. Commands run inside a code-mode script count only through the script's own result.
- OpenCode archive: `hosts/<host>/harnesses/opencode/latest/opencode.db.gz` is detected and reported as present but unsupported. Detailed SQLite indexing is out of scope on purpose.

In every indexed harness, a tool error counts on the day its call started, or on the day of the result when the call is unknown to the Pi or Codex reader.

Copilot sessions (`hosts/<host>/harnesses/copilot/`) are archived for topic-time but not indexed here yet.

## Identity and ratios

Session identity is `(host, harness, session_id)`, so the same session id on the same host in two harnesses stays two sessions. Reports stay compact for Claude-only archives. They add a short `Harness coverage:` line when several harnesses or unsupported coverage contributed. Ratio columns such as Blind% and Hook% count only rows whose harness declares the underlying counters as supported, so an unsupported counter is not read as a measured zero.

## Disabling a harness

Set `harnesses.<id>.enabled` to `false` in the config. Supported ids are `claude-code`, `pi`, `codex` and `opencode`. The next `sync` skips that harness and deletes its existing rows and aggregate metrics, so reports and other SQLite readers never see stale data for it.
