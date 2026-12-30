# How topic-time reads each archive

Topic-time reads supported harness data that is already present in the archive. It does not read live `~/.pi`, `~/.copilot`, `~/.codex`, or OpenCode directories, and it does not mirror harness data itself. Session-archive produces the archive.

Claude Code, Pi, Copilot, Codex, and OpenCode archives are supported by default. Mixed reports show harness and source only when more than one harness contributes.

## Claude Code

Claude Code sessions are read from the legacy `hosts/<host>/projects/` layout. Subagent logs, including those of agents a workflow started (`<session>/subagents/workflows/<run>/`), are folded into their session. Each request is priced using the model that produced it. Claude Code repeats a request's usage on every record it writes for that request, so topic-time counts it once per session, using the largest count because earlier records can hold a partial one. As in aiusage, 1-hour cache writes use their own rate, fast mode is priced as `<model>-fast` (unknown when the list has no such entry), and advisor calls are added under the advisor's model.

The session's cwd, which `--cwd-match` tests, is the first one its log records. Sessions without one use session-analyzer's cwd or a path guessed from the project folder name.

Text that Claude Code adds to a session is not searchable: hook feedback, system reminders, task notifications, skill bodies, `!` command output and messages from other sessions. Prompts given to subagents and SDK sessions are searchable.

## Pi

Pi sessions are read from `hosts/<host>/harnesses/pi/sessions/<pi-session-dir>/`. Session-archive multi-harness sync owns producing that namespace. When the parent archive is readable, topic-time skips entries whose IDs are in that parent. An unmatched entry at or before the fork time could be copied history missing from a stale parent or genuine work recorded with a skewed clock. Topic-time retains the entry and warns once per affected fork. Refresh the parent archive and rerun before relying on those totals. When parent IDs are unavailable, topic-time uses the fork timestamp as a cutoff. Pi session names are searchable metadata. They do not attribute the whole session to a topic. A cost that Pi records on a reply is used as it is, unless it is 0.

## GitHub Copilot CLI

Copilot sessions are read from `hosts/<host>/harnesses/copilot/sessions/<session>/events.jsonl[.gz]`. Session id, start time, and cwd come from the log's `session.start` record.

- Only user prompts, assistant replies, tool calls, and tool results are searchable. Hook, system, instruction, and compaction-summary records are ignored, so injected text does not inflate keyword density.
- Token usage is attached to the assistant reply it produced and priced per request, so mixed-model Copilot sessions are priced per model. Models without a rate in the usual cache entries can use LiteLLM’s `github_copilot/` rate. Compaction usage contributes whenever Copilot reports it, including on failed compactions.
- A reply waiting on Copilot's `ask_user` tool counts as user think time, not agent time.

## Codex

Codex sessions are read from `hosts/<host>/harnesses/codex/sessions/YYYY/MM/DD/rollout-*.jsonl[.gz]`, one file per thread. Id, start time, and cwd come from the opening `session_meta` record.

- A subagent thread is one whose `session_meta` names another archived thread as its root `session_id` or, failing that, its `parent_thread_id`. It is folded into the outermost archived thread like a Claude Code subagent file, so it adds time, tokens and keyword matches, but not to the text-event and prompt counts that keyword density is divided by. A thread whose linked threads are not archived is reported as its own session.
- A forked thread first replays its parent's history. Topic-time skips that replay up to the first `task_started` at or after the fork.
- Searchable text is typed prompts, assistant replies (including `response_item/agent_message`), tool calls, and tool output. Injected user-role and developer-role context is ignored.
- Usage comes from `token_count` records, with `token_usage_record` used for threads without usable legacy usage. Codex often writes both formats for the same request. A `token_count` record that is empty or identical to the previous one is skipped, also when the previous one is the last a fork replayed. Codex `output_tokens` already include reasoning tokens.
- A `request_user_input` wait counts as user think time.

## OpenCode

OpenCode sessions are read from the `hosts/<host>/harnesses/opencode/latest/opencode.db.gz` snapshot.

- Topic-time decompresses the snapshot into a private directory under the system temporary directory (`TMPDIR`), opens it read-only, and deletes the file as soon as the connection is open.
- It queries only the `session`, `message`, and `part` tables. It never reads the snapshot's account and credential tables.
- A copy is left behind only if the process is killed between decompressing and opening. A later run with the same temporary directory removes copies at least an hour old once no process holds their lock. Repeated discovery reopens a snapshot if a sync replaced it.
- Child sessions are folded into their root session.
- A forked session starts with copies of the original's messages. Topic-time counts and searches them only in the oldest session of the snapshot that holds them, so a fork is matched on its own messages.
- Usage comes from each assistant message's tokens, with reasoning added to output, and is priced per message. When OpenCode's own cost is non-zero, topic-time uses that cost.
- A `question` tool wait counts as user think time.

## Session discovery

Discovery reads metadata first. The JSONL adapters classify entries with `scandir` relative to a validated directory and reject symlinks before opening candidate logs. Headers and OpenCode snapshot metadata are read live. Commands scoped to a session id parse only matching session files. Reports and candidates stream sessions and apply safe descriptor filters before full parsing. The `--since` and `--before` dates filter by session start, with an inclusive lower bound and exclusive upper bound. Pass `--debug` to print stderr counters such as `descriptors_discovered`, `sessions_parsed`, `sessions_skipped_descriptor`, and `files_opened`. Stdout stays valid for the selected output mode.

## Search

`topic-time report` and `candidates` read the archive in two steps and keep no index by default.

1. **Raw search.** Worker processes decompress each log and look for the keywords in the raw text, stopping at the first hit in a session. The search allows for JSON escapes, letter case and slash commands, so it can pass a session that parsing then rejects, but should not miss one. A log that cannot be read in full counts as a hit, so its error is still reported. OpenCode sessions are searched through the snapshot's records. Session-analyzer's cwd and the cwd guessed from a project folder are searched too.
2. **Parsing.** Only sessions with a hit are parsed, largest first. Claude Code and Codex sessions are split by file, so one large session with many subagents uses every process. Workers return times, counts, usage and short snippets instead of the text itself.

A keyword that contains `"`, `{`, `}` or a line break, or starts with `:`, can match text that exists only after parsing, so such a search parses every session.

The default is 8 processes, or the CPU count if lower. `--workers N` accepts 1 to 16. Small archives, and systems where processes cannot start, are read in one process. Sessions that the raw search ruled out give no `--debug` parser warnings. The `sessions_skipped_search` debug counter shows how many there were. The report's notice about models without a price names only models used in matching sessions.

Measured on a busy 16-core machine with a 9 GB compressed archive of 9,551 sessions, against parsing every session with four processes: a rare phrase took 36 seconds instead of 11 minutes, and a search that matched 1,882 sessions took under 3 minutes instead of 14. The results were identical. `rg -z` took 33 to 37 seconds for the raw search alone, against 18 for the same search in Python with 8 processes, because it starts a `gzip` for every file. So topic-time does not use ripgrep.

## Not read

Topic-time does not read Antigravity conversations, prompt histories, or Copilot's session store and session files. `--debug` names an archived tool that it does not support.

## Repeat a search

Pass `--cache-search` to `report` or `candidates` on both runs. Topic Time stores up to 65,536 digests of negative results in `search-misses.v2` under its local data folder. Cached searches remove the old unkeyed `search-misses.bin` even after a rollback. Each entry depends on the keywords and complete compressed bytes. Changing either makes the entry unusable. The cache holds no plaintext paths, queries or session text. A random key in `search-misses.key` prevents someone with just the cache file from checking guessed keywords. Keep both files private. Anyone with both can check guesses. Delete both to discard old entries and rotate the key. An unreadable or damaged key disables caching until you remove it.

The raw search inflates at most 1 MiB per chunk. Each run still lists sessions and reads compressed files. Only a previous miss can skip decompression. Matching sessions still go through parsing. Plain logs, gzip files over 8 MiB, database snapshots and searches that require parsing use their normal paths. A missing or damaged cache causes a fresh scan.
