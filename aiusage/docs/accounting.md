# How aiusage counts tokens and cost

Cost is a notional figure at LiteLLM API rates for every tool, except where a [usage log](#usage-logs) states its own. It is not what any vendor billed.

## Sync, re-sync and repricing

Sync allows up to three minutes per reader because even a short date range can require scanning the full session history.

An incomplete scan normally fills only missing rows. The narrow exception for Codex gaps below lets growing totals advance. Those new rows remain provisional until a complete scan replaces them. Reports and trends disclose provisional usage and counters in the displayed windows, including with `--no-sync`. An incomplete collection does not refresh the auto-sync marker. Explicit `sync --quiet` suppresses reader warnings and per-model missing-price warnings, while still printing execution failures such as timeouts. Incomplete collections return a nonzero exit status.

When NUL-only lines are the sole Codex issue, a scan can advance today’s or an already provisional row if every token category and the cost hold steady or increase, and at least one token category grows. Activity counters must also retain coverage and never decrease to advance. Updated rows stay provisional. A partial scan cannot replace verified historical rows, even with `--reingest`.

A Codex line filled entirely with NUL bytes has no recoverable timestamp or usage. Sync reports the number of these gaps and keeps the scan partial. It exits 3 only when every affected reader returned usable daily rows and there were no other collection errors. Mixed text and NUL bytes, malformed JSON, gaps without usable rows and execution failures still exit 1. Live smoke accepts exit 3 with a visible warning only if the resulting database renders a weekly report with a window total. It never rewrites the source logs.

A complete scan refreshes current usage. It also repairs historical rows when it replaces provisional totals, finds more billed tokens, or finds more 1-hour cache writes at the same token total. When it repairs a usage row, it refreshes the matching shape counters such as turns and tool counts. A later complete scan can also add shape observations when token totals stay the same and none of the established counters decrease. When a complete scan's totals for a date exactly match the stored totals but it names other models, it removes the provisional rows it relabeled. With any other total those rows stay and may overlap the new ones, because their logs could be gone. A historical legacy rollup stays in place until the new per-model breakdown covers its totals or a complete `--reingest` replaces it.

Use `aiusage sync --reingest` for deliberate historical overwrites such as repricing. A complete scan with `--reingest` overwrites stored usage and shape counters using the logs available now. Historical rows can shrink if logs were deleted, except those of a [usage log](#usage-logs) and usage that the [session archive](#session-archive) still has.

Every sync also reprices stored rows whose cost is 0 or NULL once their model has a LiteLLM price, for a model that LiteLLM listed late. Rows with a non-zero cost keep their ingest-time price.

## Session archive

[session-archive](https://github.com/alarich/marketplace/tree/main/session-archive) keeps copies of session logs, also of logs that were pruned and of machines that are gone. When its mirror exists, `sync` uses it as one more source for every built-in tool, so an empty database gets the full history with `aiusage sync --days N`. Nothing needs configuring. The mirror is only read. Its location comes from session-archive's own config.

**When it is read.** After the live logs, sync lists the archived files, which takes about a second. It opens them only if one that can hold usage from the synced dates is new or changed since a sync covered those dates, and is not simply the copy of a log that sync has just read. The first sync over a long period therefore takes minutes, and later ones do not. Files are remembered in the `archive_files` table by size and time. `report` and `trend` sync first, so they can trigger this too. A log whose stored last-write time is older than the synced dates is not opened.

**How duplicates are prevented.** The live and archived logs are read request by request and matched on the same ids that each reader uses for live logs, across files, hosts and forks. If copies differ, the one with the most tokens counts. A request in several places belongs to the live log's host first, and to a desktop app's copy of an SSH session (a project named `ssh-…`) last.

The database holds daily totals, not requests, so these rules decide what is added to it:

- A stored host and an archive folder are the same host when their names differ only in case or punctuation. A host that has no row yet gets the name from the config or database, or else the folder's name.
- Rows are only added or raised, never lowered.
- A stored total that equals all the usage a host has, or that of its live logs, shows which requests it counts. If a request can be in the rows of several hosts and no total shows where, it is not added.
- If a stored row is higher than the logs explain, for example because its host has no archive folder, nothing is added for that tool on that day. The row could already count it under another name.
- Rows from a host in another time zone can have usage on the day before or after. A day is not raised for usage that its neighbours have too much of.

Sync prints how many tokens it left out for these reasons, and which hosts' rows caused it. It also says when stored rows already count the same requests under several hosts. If a configured host could not be read, sync uses the archive without its live logs, and compares them the first time that the host can be read again.

A damaged archived file gives a warning and exit status 1 once. Its readable part and all other files still count. It is read again when it changes.

`--reingest` also reads the archive, so usage from pruned logs is put back after the live logs overwrite the stored rows. If the archive cannot be read completely, the higher stored rows stay.

## Prices

Apart from the costs in [usage logs](#usage-logs), prices come only from the LiteLLM price list, fetched into `cache/litellm_pricing.json` in the data folder and reused for `pricing.refresh_days`. aiusage has no built-in rates. A few labels with no LiteLLM entry of their own are aliased to a listed model: `gpt-5.3-codex-spark` to `gpt-5.3-codex`, `codex-auto-review` to `gpt-5.5`, and `gpt-5.5-fast` to the priority-tier rates of `gpt-5.5`. Fast mode stays unpriced when the cached list lacks priority input or output rates, or the priority rate for cache reads of a model that discounts them. A model without a cache read or write rate pays its input rate for those tokens. Reingest affected dates to correct old fast-mode charges that used standard prices. Other aliases borrow their fetched rates.

- A fetch failure falls back to the cached list, whatever its age, and the report says the list may be stale.
- With no cached list, sync still stores the tokens, with a cost of 0. The top of the report says the prices are unknown, gives the fetch error, and tells you to check network access and rerun `aiusage sync --refresh-pricing`. The next successful sync reprices those rows.
- A row with tokens and a cost of 0 counts as unpriced. Its cost shows as `?`, ratios that need a cost (`Out/$`, `$/Mtok`, `Δ$ %`) show `?` or `—`, and a total that includes unpriced rows shows as a lower bound, `≥$X`. The unpriced models are listed once at the top of the report with their token counts.
- The last fetch error is kept in `cache/litellm_pricing.last_error.json` until a fetch succeeds. `aiusage doctor` prints it with the age of the cached list.

## Usage logs

Some workflow runners start coding tools without saved sessions, so no other reader sees those calls. The `usage-log` reader reads the log such a runner writes itself: files named `usage-YYYY-MM.jsonl`, append-only, one JSON object per model call, in the file of the month in its `time`. Set one up with a `tools` entry that has a `reader` and a `path`, see [configuration](../skills/aiusage/references/configuration.md).

| Field | How it is used |
| --- | --- |
| `v` | Format number, `1`. Lines with another number are skipped with a warning. |
| `id` | Unique per call. A repeated id counts once, also across files and hosts. If its lines differ, the last one counts, but another host cannot change a call that is already stored. |
| `time` | End of the call, ISO 8601 with a time zone. The call counts on that moment's local date. |
| `workflow` | Used by `report --by-workflow`. Null, for a call outside a workflow, shows as `(none)`. |
| `harness`, `provider`, `model` | Either of the last two can be null. For the harness `pi`, a `provider/model` name is split. A null model is stored as `unknown`. |
| `session_logged` | `true` means the tool also saved a session, which its own reader counts. The call is left out, also when an earlier line had it stored, and `sync` reports how many were. |
| `input`, `cache_read`, `cache_write_5m`, `cache_write_1h`, `output` | Token counts. `input` excludes cache tokens, and `output` includes reasoning. |
| `requests`, `tool_calls` | Stored as assistant turns and tool uses, for days on which every call has them. |
| `tokens_estimated` | `true` when the counts are estimates. `report --by-workflow` says how many calls that is. |
| `cost_usd` | API list price calculated by the runner, or null. |
| `cost_source` | `derived` means the runner priced `input` as cache writes, because the provider charges them and the tool does not report them. Those tokens are then stored as cache writes instead of input. |

Other fields are ignored. Failed calls count like any other.

Each call is stored by its id in the `logged_calls` table, and the daily rows are sums of it. A stored call changes only when a later line with the same id differs, and is removed only when that line has `session_logged`. Deleting old log files, repeating a sync or `--reingest` therefore cannot shrink or double the history, and new calls are added even when another line is damaged. Only calls inside the synced dates are read, so sync a long enough period before deleting files.

Cost uses the log's `cost_usd` when every call of a date, provider and model has one. aiusage's own calculation can be too low for OpenAI models: it prices summed tokens, but long requests have a higher price. If one call has no cost, the whole group is priced from the LiteLLM list like any other row, so the two methods are never mixed in one row. Rows with the log's cost are marked `cost_from_log` in `daily_usage`, and neither repricing nor `--reingest` changes their cost. A logged cost of 0 counts as a known price.

## Claude

The Claude reader deduplicates streamed lines on `(requestId, message.id)`, or on `message.id` alone when a gateway returns no request id. Older Claude Code versions logged a placeholder count first and the final count on a later line, so the reader keeps the copy with the most tokens, on the date of the first copy. A complete sync raises stored days that counted the placeholder, while their logs exist. The reader then:

- Bills the top-level `usage` numbers to the executor model. Claude Code nests advisor calls in `usage.iterations`. Each iteration whose type is not `message` or `fallback_message` is billed under its own `model`, so advisor tokens are counted once, under the advisor model. When another model takes over a request, the top-level numbers repeat its `fallback_message` iteration. The first model's attempt is not counted.
- Emits `cache_creation_1h_tokens`, the 1-hour-TTL share of `cache_creation_tokens`, summed from the `message` iterations, or from `usage.cache_creation` when that is larger. It is stored as `daily_usage.cache_create_1h_tokens`, a subset of `cache_create_tokens`. It is priced with LiteLLM's `cache_creation_input_token_cost_above_1hr`, or 2x the input rate when that field is missing. The rest is priced at the 5-minute rate.
- Counts each `tool_use` block once by its id, including blocks on repeated lines. `Agent`, `Task` and `subagent` count as `agent_calls`.
- Counts each tool result once by its tool-use id, including results in copied transcripts.
- Counts as `user_prompts` only typed prompts, once each when a transcript is copied. It skips tool results, meta records, compaction summaries, tagged command, system-reminder and task-notification records, and anything in a subagent transcript, including those a workflow started, whose user records are the parent's brief.

## Reader warnings

The readers require inclusive `YYYYMMDD` dates. The JSONL readers group events by local date. Sync includes the next UTC calendar date so hosts ahead of UTC can contribute usage after their local midnight. Reports end on the later of the local and UTC dates. OpenCode uses UTC day boundaries and reads its SQLite database in read-only mode. A message whose own timestamp is malformed is dated by its database row. It uses an absolute `XDG_DATA_HOME` when configured and defaults to `~/.local/share`. Forking an OpenCode session copies its messages. A message with the same times, model and tokens as another is counted once. Invalid OpenCode message rows are skipped with a count of the affected rows. A missing root or invalid argument returns a JSON error. A directory or file access failure produces an incomplete scan warning. The readers skip symbolic links and avoid opening named pipes as session streams. A damaged line does not discard the rest of the file. The Claude reader dates a damaged line, one with invalid UTF-8, or usage without a valid timestamp, by the records around it. Inside the requested dates, one that shows part of a response or has invalid UTF-8 makes the scan incomplete, and one that cannot be identified prints a note only. So does an unfinished last line, which a live session may still be writing. Check the warnings before treating totals as complete, especially before using `--reingest`.

## Codex

Codex compresses older logs in place, from `.jsonl` to `.jsonl.zst`. The reader reads both and counts a session once while both forms exist. Reading compressed logs needs Python 3.14, the zstd library or the `zstd` command on the machine that holds them. Without one, or when a compressed log is damaged, the scan is incomplete.

The reader uses event dates for accounting and reads earlier context to determine the model. A resumed session can live in an older directory. The reader includes those files even when their modification times were preserved during a restore. A narrow report can therefore still require reading a long history.

The Codex reader also reads `archived_sessions`, where Codex moves the threads you archive. It counts each `token_count` record's `last_token_usage` once. `output_tokens` already include `reasoning_output_tokens`, so reasoning is not added again. A malformed usage record inside the requested dates makes the scan incomplete.

OpenAI charges 1.25 times the input price for cache writes since GPT-5.6. The reader uses Codex's `cache_write_input_tokens` when it is above 0. Codex can log 0 for every request. Until a session reports a write, the reader therefore counts all uncached input of a GPT-5.6 or later request as cache writes, if its prompt has at least 1,024 tokens. This is slightly high, because OpenAI writes only up to the last cache breakpoint, which the log does not show. Reports print a note when they include such estimates. Rows stored before this rule keep their old split until a `--reingest`.

Some clients also emit `token_usage_record` telemetry for the same calls. The reader ignores that stream to avoid double counting. Usage visible only in telemetry is therefore absent from the estimate.

A fork can replay its parent's history. The reader prefers the fork header's payload timestamp and falls back to the outer timestamp. A numeric `task_started.started_at` at or after the fork's whole second ends replay. Within that second, the record's own timestamp must not be earlier than the fork. A missing cutoff or an unrecognized boundary can leave usage ambiguous. The reader warns and skips ambiguous usage to avoid double counting. The stats distinguish `replayed_fork_usage` from `repeated_usage`, consecutive identical usage records with usable timestamps. A record that repeats the last replayed one, or repeats the running total after a model switch, also counts as repeated.

Rows stored by earlier versions may count reasoning twice and include fork replays, repeats and messages copied by OpenCode forks. A normal `sync` preserves established historical token totals against smaller rescans. Correcting them needs a deliberate `aiusage sync --reingest --days N` over the affected window. It corrects only hosts whose live logs are read; rows that come from the archive alone are never lowered.

## Pi

Both Pi readers match copied message IDs against a readable parent log inside the session store. That distinguishes new messages even when their timestamps equal or precede the fork time. Without comparable IDs, only messages strictly after the fork timestamp qualify. The readers warn when incomplete parent history or IDs missing at the fork cutoff make replay detection uncertain. A clean truncated copy can contain a replayed ID absent from its parent, which is indistinguishable from a new message with clock skew.

The `pi` and `pi-codex` readers select different transports. Activity on the other supported transport is normal. Usage from other providers is not counted. Inside the requested dates it prints a note and the scan stays complete. A missing provider or an unknown one starting with `openai` or `codex` may be a renamed key and makes the scan incomplete.

## GitHub Copilot CLI

`tools` is an explicit list when set in `config.json`, so older configs created before Copilot support need this entry added (or `tools` omitted to use the built-in defaults, see `skills/aiusage/references/configuration.md`):

```json
{"name": "copilot", "detect": "test -d \"${COPILOT_HOME:-$HOME/.copilot}/session-state\""}
```

Copilot uses LiteLLM’s `github_copilot/` namespace when ordinary model and provider lookups find no usable rates. A failed compaction with no `compactionTokensUsed` field has no usage to import. Failed compactions that report tokens still count. Malformed metrics and successful compactions with missing metrics still trigger a warning. Usage with no known model is skipped and makes the scan incomplete.

The reader checks event dates even when the file has an older modification time, as can happen after restoring a backup. It takes token counts from Copilot CLI session logs (`session-state/<session>/events.jsonl` in `COPILOT_HOME`, by default `~/.copilot`): one `session.usage_record` per model request, plus compaction usage. The cost is not what GitHub billed, whether the requests went through a Copilot subscription or BYOK. BYOK means bring your own key: your own provider key. Copilot logs a cost of 0 for it, and aiusage ignores that field.

- Model ids lose Copilot's reasoning-effort suffix (`-minimal`, `-low`, `-medium`, `-high`, `-xhigh`), so `gemini-4-neon-xhigh` is priced as `gemini-4-neon`. `-max` is kept, because it is part of real model ids.
- Copilot's `inputTokens` include cache reads and cache writes. Both are taken out of input, so each token is priced once.
- Copilot labels BYOK traffic by transport rather than vendor, so the provider is inferred from the model name: `claude-*` is `anthropic`, `gemini-*` is `gemini`, and everything else is recorded as `openai`.
- A model with no LiteLLM price shows its cost as `?`, and `sync` warns once per tool: `no price for <provider>/<model>`.

## Preview a reingest

Run `aiusage sync --reingest --preview --db /path/to/closed-backup.db --days 30` on a standalone backup. Use the same configuration, tools and dates as the intended sync. This runs the configured probes and readers, including SSH and temporary archive extraction. Use only a trusted configuration. The database copy stays in memory. Preview skips logs, freshness updates and price downloads. An actual sync can differ if sources or prices change.

The JSON output groups daily model rows by host and tool, including activity counters without usage totals. If cached prices are unavailable, check token counts before interpreting cost changes. Added, changed and removed count rows, including changes to activity counters. Unpriced counts all rows with unknown cost after the scan, including unchanged rows. Deltas compare stored tokens and known costs across the database, since repricing can affect older dates. A nonzero sync status means the plan is incomplete or failed. Check stderr before applying it.
