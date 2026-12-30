# aiusage

Aiusage reports what your AI coding tools use and cost, at API prices, across your machines.

## Why

See what your AI coding tools cost, at API prices, across all your machines. Each tool keeps its own logs on each machine, and none of them adds the numbers up for you.

## How it works

- `sync` runs a reader per tool over its local usage logs, and over SSH on configured hosts. Readers exist for `claude`, `codex`, `copilot`, `opencode`, `pi` and `pi-codex`. A `usage-log` reader covers workflow runners that keep their own log of model calls.
- If the session-archive plugin has a mirror, `sync` also counts sessions that only exist there, each request once. An empty database can be rebuilt with `sync --days 365`. See [when it is read](docs/accounting.md#session-archive).
- Rows go into a local SQLite database, `aiusage.db`, priced from a cached LiteLLM price list. Copilot also checks the `github_copilot/` model namespace.
- `report` and `trend` print daily, weekly and per-model views from that database.
- A skill, `aiusage`, lets the agent run reports and custom queries. It works from code defaults; optional setup is available with `init`.
- Session-analyzer joins costs from `aiusage.db`, and topic-time prices requests from the pricing cache, when they are present.

Counting rules per tool: [docs/accounting.md](docs/accounting.md).

## Install

Use Python 3.12 or newer as `python3`.

Claude Code

```text
/plugin marketplace add https://github.com/alarich/marketplace
/plugin install aiusage@ai-dev-tools
```

GitHub Copilot CLI

```sh
copilot plugin marketplace add https://github.com/alarich/marketplace
copilot plugin install aiusage@ai-dev-tools
```

Codex

```sh
codex plugin marketplace add https://github.com/alarich/marketplace
codex plugin add aiusage@ai-dev-tools
```

Register the marketplace once per client. Start a new session after installation.

`aiusage` below means the executable `<plugin root>/bin/aiusage`. The plugin root is `~/.claude/plugins/cache/ai-dev-tools/aiusage/<version>/` in Claude Code, `~/.copilot/installed-plugins/ai-dev-tools/aiusage/` in Copilot CLI and `~/.codex/plugins/cache/ai-dev-tools/aiusage/<version>/` in Codex.

## Usage

```sh
aiusage init        # write default config.json and create the data folder (0700)
aiusage doctor
aiusage paths
aiusage sync --days 30
aiusage report
```

- `report` and `trend` auto-sync unless a successful sync from the last two hours covers the requested dates and configured sources in the current database. They SSH to every enabled host, write rows and may refresh the LiteLLM price cache. Pass `--no-sync` to render from the local database only, with no SSH, no readers and no price fetch. Opening the database with `--no-sync` still applies schema migrations. `--no-sync` and `--no-cache` cannot be combined.
- For a historical audit, use `aiusage report --read-only --db /path/to/snapshot.db` or the same flags with `trend`. Use a closed SQLite backup that will stay unchanged during the report. Never point this mode at a live database. It bypasses SQLite locking, rejects journal, WAL or shared memory files, and requires a compatible schema. Migrate a separate copy with `--no-sync` if needed. Output goes to stdout only. The audit ignores local configuration, including `--config`. There is no sync, price refresh, migration or log write.
- `trend` prints a per-model multi-week table for one model family, by default the family with the most tokens in the displayed ISO weeks. `report` ends with the same table for that family.
- `report --by-workflow` prints calls, tokens and cost per workflow and model, for tools read with `usage-log`. In `report` such a tool has its own rows, and in `trend` its own row under each week.
- `sync --reingest` allows a complete scan to overwrite stored history. Preview it with `--preview --db BACKUP`, see [docs/accounting.md](docs/accounting.md).
- `dedupe-hosts` lists rows stored twice under hosts that share a home directory, and `--apply` deletes the copies: [docs/hosts.md](docs/hosts.md).

`report` also prints an efficiency-driver table:

- `Out/$`: output tokens per dollar.
- `Ctx/Out`: input plus cache tokens per output token.
- `Out/Turn`: output tokens per measured assistant turn, or `—` when unsupported.
- `Tools/100k`: tool uses per 100k output tokens, or `—` when unsupported.
- `Driver`: conservative heuristic (`mixed`, `unknown`, `context-heavy`, `tool-heavy`, etc.).

These metrics explain the shape of cost and process. They are not task-success or quality scores.

## Configuration

Config is `~/.config/ai-dev-tools/aiusage/config.json` and data is `~/.local/share/ai-dev-tools/aiusage/` by default. `AI_DEV_TOOLS_CONFIG_HOME` and `AI_DEV_TOOLS_DATA_HOME` replace the `ai-dev-tools` folders; otherwise `XDG_CONFIG_HOME` and `XDG_DATA_HOME` are honored. When the default config file is absent, aiusage uses built-in defaults without creating it. Override only the keys you need. To add a usage log, give a `tools` entry a `reader` and a `path`; the default tools stay on. An explicit `--config` path must exist, and unknown keys warn. `init --force` overwrites an existing config. The tool reads only this machine unless SSH hosts are configured. See [skills/aiusage/references/configuration.md](skills/aiusage/references/configuration.md) for every key and a worked example.

## Data

Local-only files:

```text
~/.config/ai-dev-tools/aiusage/config.json
~/.local/share/ai-dev-tools/aiusage/aiusage.db
~/.local/share/ai-dev-tools/aiusage/cache/litellm_pricing.json
~/.local/share/ai-dev-tools/aiusage/cache/litellm_pricing.last_error.json
~/.local/share/ai-dev-tools/aiusage/report/
~/.local/share/ai-dev-tools/aiusage/logs/
```

## Limits

- Codex and Copilot include resumed sessions based on event dates. Readers warn about incomplete scans and retain usable records from damaged logs. A sync that finds usable Codex usage with only NUL-filled gaps exits 3 and leaves the freshness marker unchanged. Check [accounting](docs/accounting.md) before interpreting missing fork activity or reingesting historical rows.
- Not every configured host is reachable on every run, and not every host has every supported AI tool. Unreachable hosts, failed probes, and incomplete reads leave the collection eligible for retry. `report` and `trend` still render from available SQLite rows and disclose provisional totals.
- Cost is a notional figure at LiteLLM API rates, or a usage log's own list price, not what any vendor billed.
- A model missing from the LiteLLM list shows its cost as `?`, and a sum that leaves such models out is shown as a lower bound (`≥$12.34`). Reports list unpriced models with the price list fetch time when known. Collection warnings identify the affected tool and dates separately. When no price list could be fetched and none is cached, the top of the report says so, with the fetch error and how to retry; `doctor` shows the cache age and the last fetch error.

## Development

Run `devtools/validate --plugin aiusage` from the marketplace root. The accounting and end-to-end tests live in `tests/aiusage/`.
