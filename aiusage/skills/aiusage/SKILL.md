---
name: aiusage
description: Report and analyze local AI coding tool usage and API-rate cost across configured local/SSH hosts. Use whenever the user asks about AI spend, token usage, tool mix, cost trends, week/month comparisons, model efficiency, or wants to run aiusage. Also use for custom cuts of the data; prefer built-in reports first and query SQLite only when stock views cannot answer.
argument-hint: "[--days N] [--by-host]"
---

# aiusage: AI coding tool usage

## Running the tool

`aiusage` in the commands below means the executable `${CLAUDE_PLUGIN_ROOT}/bin/aiusage`. If that variable appears unexpanded, the plugin root is the folder two levels above this skill's real folder, after resolving symlinks such as `.agents/skills/<name>` (`<plugin root>/skills/aiusage/`). Use the full path unless `command -v aiusage` already finds it.

## Setup and configuration

Config lives at `<config home>/aiusage/config.json` (default `~/.config/ai-dev-tools/aiusage/config.json`; `aiusage paths` prints it). See [references/configuration.md](references/configuration.md) for every key, defaults, what to ask at setup, and a worked example. With no config file, aiusage uses its local-only defaults without writing a config. To customize them with the user's consent, run `aiusage init`, edit the file, then run `aiusage doctor`.

## Readiness check

Before sync, report or trend work, run:

```sh
aiusage doctor
```

If `doctor` fails, stop and show its output. Offer to fix the reported config issue (run `aiusage init` and edit `config.json` per [references/configuration.md](references/configuration.md)), then rerun `doctor`. Non-fatal warnings about individual hosts, tools, readers, or stale or partial data are informational. Do not stop for them.

## What this tool is

`aiusage` collects daily token counts and API-rate costs from configured local and SSH-host readers into a local SQLite database.

- Config: `config.json` in the plugin's config folder (`aiusage paths` prints it), by default `~/.config/ai-dev-tools/aiusage/config.json`
- Runtime DB, cache and reports: the plugin's data folder, by default `~/.local/share/ai-dev-tools/aiusage/`
- Default DB: `aiusage.db` in the data folder
- Optional logs: `logs/` in the data folder, disabled by default
- Reader scripts: `<plugin root>/readers/`

Costs are API-rate estimates from the fetched (or cached) LiteLLM price list, or a usage log's own `cost_usd`, not subscription spend. There are no built-in prices. A cost of `?` means the model has no price, and `≥$X` is a lower bound that leaves unpriced models out; never present either as `$0` or as an exact total. If the top of the report says `⚠ prices unknown`, tell the user that costs are unavailable, quote the reason from that line, and suggest checking network access and running `aiusage sync --refresh-pricing`. Token counts are still valid.

## Default behavior on bare `/aiusage` invocation

Run the readiness check. If it passes, run:

```sh
aiusage report
```

That command runs `sync` first when the sync TTL is older than 2h or missing, then prints the routine report and a trend section for the most-used model family to stdout. Reproduce the entire output verbatim. Run a separate `sync` only when the user asks to sync or force freshness.

Use `aiusage report --no-cache` when the user asks to force a fresh sync before rendering. Do not stop after `doctor` unless it fails. If auto-sync warns about unreachable or offline hosts or missing tool data, keep going and render the report from the current database.

## Stock invocations

```sh
aiusage                         # bare = report; auto-syncs if stale
aiusage report                  # last 7 days vs prior 7 days + trend of the most-used family
aiusage report --days 30        # last 30 days vs prior 30 days
aiusage report --days 30 --by-host
aiusage report --by-workflow    # calls, tokens and cost per workflow and model of usage-log tools
aiusage report --no-cache       # force fresh sync before rendering
aiusage report --no-sync        # render from the DB only: no SSH, readers or price fetch
aiusage dedupe-hosts            # list rows stored twice under hosts that share one store
aiusage dedupe-hosts --apply    # delete them; run after a sync so the right host is kept
aiusage sync                    # default sync window
aiusage sync --days 365         # one-time bootstrap: live logs plus the session archive, can take minutes
aiusage sync --reingest         # deliberate unconditional historical overwrite
aiusage trend --family haiku --weeks 8
aiusage trend --family opus --metric dollar_per_mtok
```

For short windows, `report` leads with a daily table with per-day cost, the cost on the same weekday a week earlier, delta and percent, trailing average, and trend. The **Out/$** column is output tokens per dollar. Higher means more visible output per dollar.

Pick `--days N` to match the user's timeframe:

- "this week" or "last 7 days": `--days 7`
- "last month" or "past 30 days": `--days 30`
- "this month so far": days since start of month
- "all time": first explain that stock reports are bounded by `--days`. Use a wide window only as an approximation, or query the DB directly for true full-history totals.

Comparison to the previous window is always on. There is no `--no-compare` flag.

## Expected partial availability

Some configured hosts will be unreachable on a given run, and not every host has every AI tool or reader. SSH, DNS or reader warnings, zero rows from a host or tool, stale per-host state, and partial sync messages are informational for normal reports. Continue with the report or trend using the available database rows. Mention them only as a possible undercount for usage that exists only on hosts that are unreachable or unreadable now.

Still stop for hard `doctor` failures, local DB read or write problems, invalid config, migration failures, or report commands that cannot render any usable output.

## Session archive

When the session-archive plugin has a mirror, `sync` also adds usage that only the mirror still has, such as pruned sessions or old machines. It prints `reading the session archive for <tool>` when it opens the files, which can take minutes the first time. A note that tokens "were not added" means the rows of the named hosts may already count them. It is not an error. Mention it as a possible undercount if it falls in the reported period. Never add the numbers by hand. Rules: `<plugin root>/docs/accounting.md`, Session archive.

## When to use `trend` instead of `report`

- Week against prior week, or current state: `aiusage report`.
- Custom long range, a non-default family, or model-version drift: `aiusage trend`.

```sh
aiusage trend                                   # most-used family by tokens, out_per_dollar
aiusage trend --family haiku --weeks 8
aiusage trend --family opus --metric dollar_per_mtok
aiusage trend --family gpt-5 --metric cost
```

`--family` accepts aliases (`opus`, `haiku`, `sonnet`, `fable`, `claude`, `codex`, `gpt-5`) or a model-name prefix. Each row is one ISO week; a `usage-log` tool also gets its own row under each week.

`--metric` choices:

- `out_per_dollar`: output tokens per dollar. Higher is better.
- `dollar_per_mtok`: cost per million billed-equivalent tokens. Lower is better.
- `cost`: raw weekly spend.
- `cache_pct`: cache-read share. Higher is better when cache reads are discounted.

## Universal flags

| Flag | Behavior |
|---|---|
| `--days N` | Window in days for `sync` and `report`; `trend` uses `--weeks`. |
| `--no-cache` | Bypass the sync TTL gate. Does not delete cached data. |
| `--read-only --db PATH` | Report or trend on a closed standalone SQLite backup only. Keep it unchanged. No sync, migrations, log writes or `--output`. |
| `--no-sync` | `report`/`trend` only: skip the auto-sync and render from the stored DB. Opening the DB still runs migrations. Cannot combine with `--no-cache`. |
| `--reingest` | Sync-only: unconditionally overwrite historical rows from the live logs, then add back what only the session archive has. Use only for deliberate re-pricing or repair. |
| `--debug` | Verbose stderr. |
| `--quiet` | Suppress non-error stderr. |
| `--output [PATH]` | Save report/trend to PATH or default report directory while also writing stdout. |
| `--config PATH` | Override the config path. |
| `--db PATH` | Override SQLite DB path. |

## Custom cuts by direct DB query

Prefer stock commands first. For questions the stock report cannot answer, query the DB that `aiusage paths` prints with SQLite.

Core tables:

```sql
daily_usage (
  date, host, tool, provider, model,
  input_tokens, output_tokens, cache_create_tokens, cache_read_tokens,
  cache_create_1h_tokens, cost_usd, last_ingested_at, source_raw,
  partial,                    -- 1 when the row comes from an incomplete scan
  cost_from_log               -- 1 when cost_usd comes from a usage log
)

logged_calls (                -- single calls from usage logs, already summed in daily_usage
  tool, id, host, date, workflow, provider, model,
  input_tokens, output_tokens, cache_create_tokens, cache_create_1h_tokens,
  cache_read_tokens, requests, tool_calls, tokens_estimated,
  logged_cost_usd, counted_cost_usd
)

daily_usage_shape (
  date, host, tool, provider, model,
  sessions, assistant_turns, user_prompts,
  tool_uses, tool_results, tool_errors, hook_blocks,
  read_calls, edit_calls, write_calls, bash_calls,
  agent_calls, search_calls, other_tool_calls,
  supported_counters, last_ingested_at
)

ingest_log (
  started_at, host, tool, since, until, status, rows_written, error
)
```

`archive_files` only remembers which archived files a sync has covered.

Useful queries:

```sql
-- Top 5 most expensive days overall
SELECT date, ROUND(SUM(cost_usd),2) AS cost FROM daily_usage
GROUP BY date ORDER BY cost DESC LIMIT 5;

-- Daily cost trend for a specific tool
SELECT date, ROUND(SUM(cost_usd),2) FROM daily_usage
WHERE tool='claude' AND date >= date('now','-30 day')
GROUP BY date ORDER BY date;

-- Tool share in a window
SELECT tool, ROUND(SUM(cost_usd),2) AS cost,
       ROUND(100.0*SUM(cost_usd)/(SELECT SUM(cost_usd) FROM daily_usage WHERE date>=date('now','-30 day')),1) AS pct
FROM daily_usage WHERE date>=date('now','-30 day')
GROUP BY tool ORDER BY cost DESC;

-- Per-host per-tool spend
SELECT host, tool, ROUND(SUM(cost_usd),2) FROM daily_usage
WHERE date>=date('now','-30 day')
GROUP BY host, tool ORDER BY host, SUM(cost_usd) DESC;
```

## Rendering rule

Reproduce the tool's stdout verbatim, then add one or two short factual observations. Keep them numeric and tied to the output, for example "cost fell 18% week-over-week" or "model X had the best Out/$ in this window." Ignore non-fatal host, tool or reader warnings unless they explain an obvious undercount. Do not speculate about why usage changed unless the user supplied that context.

## Metric interpretation

- **Out/$**: higher is better. Most useful within one model or family.
- **$/Mtok**: lower is better.
- **Cache%**: higher is better when cache reads are discounted.
- **Δ Cache%** is percentage points (`+0.3pp`, not `+0.3%`).
- **Ctx/Out**: higher means more context consumed per output token.
- **Out/Turn**: higher means larger assistant outputs per interaction.
- **Tools/100k**: higher means tool-heavy work shape.
