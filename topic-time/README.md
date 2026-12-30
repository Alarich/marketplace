# topic-time

Topic-time estimates how long you and your AI agents spent on a topic, from the local session archive.

## Why

Answer "how long did I spend on X?" for a feature, ticket or area of the code. Agent logs hold the timestamps, but nobody adds them up by topic.

## How it works

Reports number mirrored hosts in local directory order. Times are UTC. A failed sync shows the attempt time when available, and older sessions still count.

- It searches the archived sessions for your keywords, case-insensitive, and keeps sessions where the keywords are dense enough. A ticket key such as `DEMO-1` does not match `DEMO-10`.
- For each kept session it adds up assistant-active time, Assistant(A), plus an estimate of your own hands-on and supervised time.
- It reads only the archive mirror that the `session-archive` plugin writes. It never reads live harness folders. Session-analyzer's metadata is used when present.
- Costs are API-retail estimates priced from aiusage's cached LiteLLM list, except where a Pi or OpenCode log states its own cost. A model without a price shows `?`, and a total that leaves one out shows `≥$X`, with one notice line naming the cache path and `aiusage sync --refresh-pricing`.
- With Jira turned on, it expands Jira-shaped keywords to subtasks and adds issue metadata. `worklogs` fetches Jira and Tempo worklogs.
- A skill, `topic-time`, lets the agent run it for you. It works from code defaults; optional setup is available with `init`.

## Install

Use Python 3.12 or newer as `python3`.

Claude Code

```text
/plugin marketplace add https://github.com/alarich/marketplace
/plugin install topic-time@ai-dev-tools
```

GitHub Copilot CLI

```sh
copilot plugin marketplace add https://github.com/alarich/marketplace
copilot plugin install topic-time@ai-dev-tools
```

Codex

```sh
codex plugin marketplace add https://github.com/alarich/marketplace
codex plugin add topic-time@ai-dev-tools
```

Register the marketplace once per client. Start a new session after installation.

It needs the archive mirror that the `session-archive` plugin writes. Jira features need Jira credentials (see Configuration), and optionally Tempo credentials. `topic-time` below means the executable `<plugin root>/bin/topic-time`. The plugin root is `~/.claude/plugins/cache/ai-dev-tools/topic-time/<version>/` in Claude Code, `~/.copilot/installed-plugins/ai-dev-tools/topic-time/` in Copilot CLI and `~/.codex/plugins/cache/ai-dev-tools/topic-time/<version>/` in Codex.

## Usage

```sh
topic-time doctor      # check built-in defaults and archive readiness
topic-time init        # optional, to create config.json for overrides
topic-time paths
topic-time report --keywords pricing,usage
```

- `report` renders a readable Markdown table report by default in every context, including pipes and agent command runners. Use `--json` for machine-readable output.
- `report` and `candidates` search the raw logs with up to 8 processes and parse only the sessions that may match. Pass `--workers N` (1 to 16) to change that. See [how the search works](docs/archives.md#search).
- `candidates` lists matching sessions, `time` adds up active time for given session ids, and `show <sid>` prints one session's metadata and sampled prompts.
- Use `--since YYYY-MM-DD` and `--before YYYY-MM-DD` with `report` or `candidates` to select sessions by start date. The `--before` date is excluded.
- `worklogs` fetches Jira and Tempo worklogs, including native Jira entries in day mode. See [docs/jira.md](docs/jira.md).
- Jira is off by default, so every keyword is free text and a word like `gpt-5` is never sent to Jira. Pass `--jira` (or set config `jira.expand: true`) to expand Jira-shaped keywords to subtasks with the `jira` CLI and add issue metadata; `--no-jira` overrides the config.

Session file read failures appear on stderr even when other sessions can still be reported. Use `--debug` for malformed-record details. Pi uses entry IDs to identify copied fork history when the archived parent is readable. Otherwise it uses the fork header timestamp and warns when that timestamp is unusable. Codex recognizes fork task starts at whole-second precision and warns when it cannot identify the replay boundary.

How your own time is estimated: [docs/human-time.md](docs/human-time.md).

## Configuration

Config is `~/.config/ai-dev-tools/topic-time/config.json` and data is `~/.local/share/ai-dev-tools/topic-time/` by default. `AI_DEV_TOOLS_CONFIG_HOME` and `AI_DEV_TOOLS_DATA_HOME` replace the `ai-dev-tools` folders; otherwise `XDG_CONFIG_HOME` and `XDG_DATA_HOME` are honored. Every key has a built-in default, `{}` is valid, and unknown keys warn instead of failing. `init --force` replaces an existing config only after the new file is written. `doctor` accepts a missing default config, checks configured log writability, and reports a missing archive separately. An explicit `--config` must resolve to a valid file. By default topic-time reads session-archive's data folder, session-analyzer's data folder, and aiusage's pricing cache when present. See [skills/topic-time/references/configuration.md](skills/topic-time/references/configuration.md) for every key and a worked example.

Jira credentials never go in the config. `report` takes the server and login from `JIRA_BASE_URL` and `JIRA_EMAIL`, or else from the `jira` CLI's config file (`~/.config/.jira/.config.yml`), and the token only from `JIRA_API_TOKEN`. Subtask expansion runs the `jira` CLI with its own login. `worklogs` reads `JIRA_BASE_URL`, `JIRA_EMAIL`, `JIRA_API_TOKEN` and the optional `TEMPO_API_TOKEN` from the environment only. Keep real ticket prefixes, project names, people names, issue provider details, and classifier rules only in your config file, never in the repo.

## Data

Local-only files:

```text
~/.config/ai-dev-tools/topic-time/config.json
~/.local/share/ai-dev-tools/topic-time/report/
~/.local/share/ai-dev-tools/topic-time/logs/
```

Topic-time only reads the archive. By default it keeps no index or copy. With `--cache-search` it saves digests for repeated searches. For OpenCode, topic-time decompresses the database snapshot to a private temporary file and deletes it once opened. See [archive details](docs/archives.md).

## Limits

- Archive partial availability is normal. Incomplete or failed sync metadata, offline or unresolvable optional hosts, and absent harnesses are informational. Reports run against the current mirror. Mention them only as possible undercount when relevant work exists solely on hosts that are unreachable now.
- Keyword searches skip old checker sessions of mission-keeper, a removed plugin: headless sessions whose working folder is its data folder (`.../ai-dev-tools/mission-keeper/...` or `.../mission-keeper/data/...`). Their prompts quote the watched session, so counting them would count that work twice. `show <sid>` still opens them.
- Your own time is inferred from log timestamps, not measured. It does not see editor, browser or meeting time.

## Development

Run `devtools/validate --plugin topic-time` from the marketplace root. Tests live in the repo's `tests/topic-time/` folder. Run `devtools/validate` from the repo root before handing off changes.
