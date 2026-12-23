# Jira metadata and worklogs

## Report enrichment

Jira is off by default: every keyword is free text, so an uppercase-looking word such as `gpt-5` never becomes a Jira query. Turn it on per run with `--jira`, or always with `"jira": {"expand": true}` in the config; `--no-jira` overrides the config for one run.

With or without Jira, a keyword shaped like a key does not match inside a longer key: `DEMO-1` does not match `DEMO-10` or `XDEMO-1`.

With Jira on, `topic-time report`:

- expands each Jira-shaped keyword (`ABC-123`) to its subtasks with `jira issue list`, which uses the `jira` CLI's own login;
- fetches issue metadata and worklog totals over Jira REST. The server and login come from `JIRA_BASE_URL` and `JIRA_EMAIL`, with each missing setting filled from the corresponding `server:` or `login:` line of the `jira` CLI's config file (`~/.config/.jira/.config.yml`). The API token comes only from `JIRA_API_TOKEN`, and the server must use https;
- adds the per-key views below.

If the `jira` CLI, credentials or network access are unavailable, the report falls back to archive-only output with a short warning.

Machine-readable reports include two per-key views:

- `per_keyword_breakdown` is over-counted: a session counts for every key it mentions.
- `per_keyword_unique` splits time without overlap, weighted by mentions. A matched child supersedes its own matched parent. Unrelated issues share credit according to mentions regardless of keyword order.

When Jira parent metadata is available, `per_parent_unique` rolls the unique splits up to each requested parent key as `parent_key`, time fields, and `cost_usd`. The field is omitted when metadata is unavailable, so consumers do not read misleading totals keyed by subtask.

The User column, coverage ratio and daily cadence count every worklog dated within `--since` and the exclusive `--before`, or all of them when neither is given. That includes days without assistant activity, such as meetings before an agent took over. The `Window:` line shows the assistant-active days.

## The worklogs subcommand

`topic-time worklogs` fetches paginated Jira worklogs and optional Tempo enrichment using local credentials:

```sh
export JIRA_BASE_URL=https://jira.example.invalid
export JIRA_EMAIL=person@example.invalid
export JIRA_API_TOKEN=...
export TEMPO_API_TOKEN=...   # optional except for --day mode
topic-time worklogs --issues <issue-key-1>,<issue-key-2>
topic-time worklogs --day 2026-05-01
topic-time worklogs --day 2026-05-01 --issues <known-issue-key>
```

The subcommand reads Jira credentials only from environment variables, so private Jira site and login details do not need to appear in repo files.


Day mode uses Tempo's dated worklog IDs for Tempo entries and checks native Jira entries against their Jira author and start date. Native discovery depends on the Jira worklog search index, which can lag or omit results. Day mode reports that limitation. Add `--issues` to a day query to fetch known issues directly and include their matching worklogs under the same date and author filters. The command returns a partial-result status when discovery fails or a known Tempo worklog is missing from Jira. Issue mode enriches the latest 45-day range of Tempo-linked entries when the history is longer.

## Requests and rate limits

Day mode turns Tempo's issue IDs into keys with one Jira search per 100 IDs. It looks up an ID on its own only when that search is rejected or leaves the ID out. The report's own worklog fetch skips Tempo because the report does not show Tempo fields.

Every Jira and Tempo REST request waits and retries on HTTP 429 and 503, for as long as `Retry-After` asks or else with growing random delays. One wait lasts at most 15 seconds and a run waits at most 30 seconds in total. After that, or when the server asks for a longer wait, the request counts as failed and the usual partial-result warnings apply.
