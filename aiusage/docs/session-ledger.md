# Session ledger

`aiusage session SESSION_ID` reads one local Claude Code session from `~/.claude/projects`, or from `--root`. It reads the main transcript, `<session>/subagents/agent-*.jsonl`, the agents a workflow started in `<session>/subagents/workflows/<run>/agent-*.jsonl`, and their `.meta.json`.

It writes one row per API request into the `request_usage` table. A forked agent's transcript repeats its parent's requests. Each is stored once, under the first transcript that holds it (main first), with the usage of the copy that has the most tokens. Each row has:

- session, agent, and parent agent, resolved from the spawning `Agent` call or from the `Workflow` result that names the run
- description, type, requested model and actual model; without metadata, a workflow agent takes the workflow's name and the type `workflow`
- request start (`api-request` record) and end (last streamed line)
- executor tokens with cache writes split by TTL, advisor tokens, and advisor costs by model

It then prints per-agent cost, wall time and model time, plus cost by model. Model time is the union of request spans. Without an id it lists stored sessions. It is local only and never syncs hosts.

The ledger skips special files and keeps readable requests when a transcript or metadata file is damaged. A partial-session warning on stderr summarizes the affected records. Missing timestamps can leave a request without a complete timing span.

When no readable requests are available, the command can show the existing ledger without refreshing pricing. A partial refresh adds newly observed rows. It can also complete a stored request from an individually readable one when no counter or cost drops and at least one counter grows. A complete refresh replaces each request it reads.

Both keep stored requests that the transcript no longer holds, because it may have been shortened. A complete refresh removes two kinds of duplicate: a request first stored without its request or message ID because the record was damaged, once it is read with its IDs, and a copy that an earlier version stored under another agent, if no token count in it exceeds the kept row.

Older rows contain a single attributed advisor aggregate. A complete refresh from the raw transcript recovers the breakdown by model.
