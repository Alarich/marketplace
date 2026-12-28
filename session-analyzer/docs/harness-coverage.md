# Harness coverage

`session-analyzer sync` indexes archived harness namespaces only. It does not read live harness home directories.

## Supported inputs

- Claude Code legacy archive: `hosts/<host>/projects/**/*.jsonl[.gz]`. Records that a fork or resumed transcript copies from an earlier one count once per host, for the first transcript read. The copy still gets its own session row. A response written as several records counts once, with its largest token total. Subagent logs, including those of workflow runs in `<sid>/subagents/workflows/<run>/`, count toward the parent session. Their prompts come from the parent agent, so they do not count as user prompts. Neither does text that Claude Code inserts itself, such as meta records, compaction summaries, system reminders, task notifications and slash-command records.
- Pi archive: `hosts/<host>/harnesses/pi/sessions/<pi-session-dir>/*.jsonl[.gz]`. System messages are ignored. A skill invocation counts as one prompt, and only the arguments the user supplied contribute to sentiment and frustration. Pi records the extension’s reason, so only known timer and skill guard messages count as hook blocks.
- Codex archive: `hosts/<host>/harnesses/codex/sessions/**/*.jsonl[.gz]`. Assistant-role messages and `agent_message` response items count as assistant events. Web searches and tool-discovery requests count as tool calls, and tool-discovery responses count as results. State snapshots and inter-agent turn metadata contribute no tool or token counters. Token counts come from `token_count` events, as in aiusage, and `output_tokens` already include reasoning. Cache writes are counted apart from input, and estimated like in aiusage when a log does not report them. Supplementary `token_usage_record` telemetry can overlap those events, so the analyzer does not add it. Usage present only in that telemetry is omitted. A forked thread's replay is skipped until a task start at or after the fork. Repeated identical `token_count` events are counted once. The provider comes from the session header's `model_provider`, or `openai` when it is absent. A PreToolUse denial counts as a hook block, including one in a failed script’s error header. Other calls count as tool errors when their output headers report a nonzero exit code or a failed call. Commands run inside a code-mode script count only through the script's own result.
- GitHub Copilot CLI archive: `hosts/<host>/harnesses/copilot/sessions/<session>/events.jsonl[.gz]`. The session id is the folder name. An assistant turn is one model request (`session.usage_record`), because one reply can span several messages. Compaction adds tokens but no turn. Copilot's `inputTokens` include cache reads and writes, so both are taken out of input. Subagents share the log of their session and count toward it, but their prompts do not count as user prompts, and neither does text that Copilot inserts. Calls that Copilot makes itself to fetch background results, and commands that the user runs, are not tool calls. A call that a permission rule or a hook denied counts as a hook block.
- OpenCode archive: `hosts/<host>/harnesses/opencode/latest/opencode.db.gz`. Only the latest snapshot is read. `sync` unpacks it to a private temporary file, which it deletes as soon as SQLite has it open, so it needs free space there for the whole database. Child sessions (subagents) count toward the session that started them, and their prompts do not count as user prompts. Each assistant message is a turn. Output includes reasoning tokens. A prompt that holds only inserted text does not count.

In every indexed harness, a tool error counts on the day its call started, or on the day of the result when the call is unknown to the Pi or Codex reader.

In Copilot and OpenCode, a shell command that exits with a nonzero code is a tool error, as in Codex. `apply_patch` counts as one edit, or as one write when it only adds files. Listing a folder with the read tool counts as a read. An edit is blind when the read tool did not open that file earlier in the session, so a file read only through the shell counts as blind.

## Commands

`commands` covers every harness. A run's time is the difference between the request and its result, except in Codex, which reports it. For a Codex script that runs shell commands, the commands inside are used, and the first nonzero exit code among them makes the run a failure. Commands that a person runs with `!` are left out. Refusals are recognised by the text that the harness writes, so a new wording counts as a failure until it is added to `lib/command_stats.py`.

## Failures

`cache` covers Claude Code only: the other logs do not say how long a cache lasts.

`failures` covers every harness, with these limits:

- **Reactions:** a reaction is the next call that the same agent starts after the failure. Calls that were already running are skipped, and subagents are followed separately. "Then worked" means that the same command or tool succeeded within the next 20 calls, which says little for commands like `cat`.
- **Arguments:** in a chain of commands, a failure counts against an argument only when the error names it, since nothing else shows which part failed. Failed tests and refusals of the whole call do not count.
- **Model requests:** Claude Code, Pi, Copilot CLI and OpenCode log failed requests. Codex logs none that the index can count. Retries that a harness makes on its own are mostly not logged.

## Rules

`rules` covers every harness. It counts only what one call or reply proves, so the real numbers are higher:

- **Checks** are known test runners and linters, and scripts or tasks with a word like `test`, `lint` or `validate` in their name. Builds, and checks that run inside a container, are left out.
- **Waits:** Codex hands a long command to the background after some seconds, so few of its sleeps count. Its own `sleep` tool is not counted.
- **Replies:** only the first text after a prompt that the user typed. A Codex final answer after a progress note is not looked at.

To add a rule, add a function and a row to `RULES` in `lib/rule_stats.py`.

## Context

Result sizes are the characters of tool output that the log holds for the model, in every harness. Images have no size. Reads count when a read tool or a shell command that changes nothing, such as `cat` or `sed -n`, returned text; "nothing new" compares the text itself.

| Harness | Tokens before a compaction | After | Time |
| --- | --- | --- | --- |
| Claude Code, Copilot CLI | yes | yes | yes |
| Codex | from the last token count | from the next token count | not logged |
| OpenCode | what the summary request read | not logged | yes |
| Pi | yes | not logged | not logged |

A Codex thread that starts from a shortened history has no compaction of its own there.

## Forks and copies

History that a fork repeats counts once per host, and the fork keeps its own session row with what happened after the fork.

- Copilot copies the events with their ids and times, and changes only the session's own start. Events with a known id are skipped.
- OpenCode copies the messages under new ids but keeps their times. A message is a copy when it is older than its own session and another session holds the same one. A finished reply with the same times, model and tokens is a copy as well.

Sessions are read oldest first, so the original keeps the shared history. If the original is no longer in the archive, its oldest fork counts it.

## Unsupported counters

| Harness | Not supported | Why |
| --- | --- | --- |
| Pi | `edits_blind`, `thinking_blocks`, `redacted_blocks` | Not indexed. |
| Codex | The same, and `reads`, `edits`, `writes`, `agents` | Codex reads and edits files through its shell and patch tools. |
| Copilot | `thinking_blocks`, `redacted_blocks` | Some replies used reasoning tokens but left no reasoning in the log. |
| Copilot, OpenCode | `cache_creation_tokens` | Copilot logs zero for providers that do not report cache writes, and OpenCode logs zero for models that charge for them. Those tokens stay in `input_tokens`. A write that is reported is stored. |
| OpenCode | `hook_blocks` | A call blocked by a plugin looks like a failed one. Blocked and rejected calls count as tool errors. |

## Identity and ratios

Session identity is `(host, harness, session_id)`, so the same session id on the same host in two harnesses stays two sessions. Reports stay compact for Claude-only archives. They add a short `Harness coverage:` line when several harnesses contributed. Ratio columns such as Blind% and Hook% count only rows whose harness declares the underlying counters as supported, so an unsupported counter is not read as a measured zero.

## Disabling a harness

Set `harnesses.<id>.enabled` to `false` in the config. Supported ids are `claude-code`, `pi`, `codex`, `copilot` and `opencode`. The next `sync` skips that harness and deletes its existing rows and aggregate metrics, so reports and other SQLite readers never see stale data for it.
