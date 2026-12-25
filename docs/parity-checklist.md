# Feature checklist

See the [release checklist](release-checklist.md) for clean installation and first-use verification.

- Public repo has no private history or runtime state.
- Plugins ship no config files or `examples/`: defaults live in code and each JSON-configurable plugin’s skill documents every key in `references/configuration.md`; real configs live outside the repo under `<config home>/<tool>/config.json`.
- Runtime data lives outside the repo under `<data home>/<tool>/` or client-managed plugin storage; tools that write refuse output, DB and archive paths inside the repo checkout.
- Archive command is `session-archive` (`<plugin root>/bin/session-archive`).
- Docs/examples use synthetic names only.
- `devtools/validate.d/10-public-audit` and `devtools/validate` are public release gates.

## aiusage

Expected behavior:

- Bundled stdlib reader scripts for Claude Code, Codex, Copilot CLI, OpenCode, Pi, and Pi-Codex, plus usage logs of workflow runners.
- Local and SSH host collection with detect commands.
- Idempotent SQLite upserts by date/host/tool/provider/model.
- Sync status summary and ingest log statuses.
- Cost calculation only from the fetched LiteLLM price list or its cache (`cache/litellm_pricing.json`, with the last fetch error in `cache/litellm_pricing.last_error.json`), except costs a usage log states itself; no built-in prices, and a cost with no known price shows as `?`.
- Report, trend, `--by-host`, `--output`, `--db`, `--config`, `--days`, and `--tool` behavior.

Public-safe layout:

- Default DB/report/cache paths are under `<data home>/aiusage/`.
- Default config path is `<config home>/aiusage/config.json`.
- Optional internal logs are under `<data home>/aiusage/logs/`, disabled by default in config.
- A synthetic `fixture` reader exists for validation.

## session-archive

Expected behavior:

- Local Claude Code JSONL enumeration.
- SSH remote enumeration/download.
- Gzipped mirror layout with `.size` sidecars.
- Codex `archived_sessions`, Claude and Codex prompt histories, Copilot's session store and session files, and Antigravity conversations.
- Per-host metadata and offline report.
- `prune` as a dry run unless `--delete` is given.
- Universal `--no-cache`, `--debug`, `--quiet`, report `--days`, and `--output` behavior.

Public-safe layout:

- Default mirror/report paths are under `<data home>/session-archive/`; default config path is `<config home>/session-archive/config.json`.
- Optional internal logs are under `<data home>/session-archive/logs/`, disabled by default in config.
- Documentation uses generic AI session archive/source/sink language.

## session-analyzer

Expected behavior:

- `sync`, `commands`, `failures`, `rules`, `context`, `cache`, `report`, `forensics`, and `calibrate` subcommands.
- Archive walk over Claude parent/subagent JSONL/JSONL.GZ sessions plus archived Pi, Codex and Copilot JSONL/JSONL.GZ harness namespaces and OpenCode SQLite snapshots (child sessions folded into their root).
- SQLite index with `(host, harness, session_id)` metadata, daily aggregate quality metrics, supported-counter markers, skill/subagent usage, harness coverage, hashed error signatures, and command runs with their outcome, reason and times.
- Private project classification and profile support in its config folder (`projects.json`, `profiles/default.json`).
- Report windows with cost join from `<data home>/aiusage/aiusage.db`, project summaries, skill/subagent summaries, commands that lose time or are refused, and private-profile calibration.
- Command arguments only when they fail at least 3 times and in 2 sessions, without paths or secrets. No raw prompt text, raw tool output, raw branch/session names, real cwd paths, raw archive paths, or raw databases in the index. Names of commands, scripts, skills and project folders are readable, so the index stays local.

Public-safe layout:

- Default archive root is `<data home>/session-archive`.
- Default DB/report paths are under `<data home>/session-analyzer/`; default config path is `<config home>/session-analyzer/config.json`.
- Optional internal logs are under `<data home>/session-analyzer/logs/`, disabled by default in config.

## topic-time

Expected behavior:

- `report`, `candidates`, `time`, `show`, and `index` subcommands.
- Archive walk over Claude Code, Pi, Copilot, and Codex JSONL/JSONL.GZ sessions (subagent files and threads folded into their root) and OpenCode SQLite snapshots (child sessions folded into their root).
- Keyword matching across prompts, assistant text, tool use, tool results, cwd, and ticket-shaped branch names.
- Active-time and API-time gap math, idle dropping, tool-result credit, and model-think threshold.
- Bracketing, density, user-density, confidence tiers, branch attribution, token/cost metadata, de-overlapped per-keyword and per-parent attribution, and lower-bound report semantics.
- Estimated human time (`topic_time/human.py`): hands-on and supervised minutes from human input only (typed prompts, interrupts, tagged question/plan answers), strict `--human-cutoff`, all kept sessions merged on one timeline, and a 1 to 15 minute hands-on cutoff sweep.
- `topic-time worklogs` is topic-time-owned: importable logic lives in `topic-time/jira_worklogs.py` and is exposed as `topic-time worklogs`.
- Optional issue/worklog helper behavior remains outside the default archive-only path.

Public-safe layout:

- Default archive root is `<data home>/session-archive` and can be overridden by config or `--archive-root`.
- Default config path is `<config home>/topic-time/config.json`.
- Optional internal logs are under `<data home>/topic-time/logs/`, disabled by default in config.
- Examples use generic placeholder issue keys only.

## Commands to run

From this repo:

```sh
devtools/validate
devtools/validate.d/10-public-audit
```

Local smoke checks with your own config in the config home (`<tool>` is `<clone>/<tool>/bin/<tool>`):

```sh
aiusage report --days 7 --quiet
session-archive report --days 7 --quiet
session-analyzer report --days 7
github-report report --days 7 --quality
topic-time report --keywords aiusage
```
