# session-analyzer

session-analyzer shows what goes wrong in your AI coding sessions: which commands waste time, fail or get refused, how agents reacted, which working rules they broke and what filled their context.

## Why

You can fix the script, permission rule or instruction that slows your agents down, without reading the sessions.

## How it works

- It reads the archive mirror that the `session-archive` plugin writes, by default `~/.local/share/ai-dev-tools/session-archive`. It never reads live harness home directories.
- `sync` indexes that copy into a SQLite database, `sessions.db`, of counts, times and names, never the text.
- `commands` ranks shell commands and tools by time, time lost, failures with their reason, refusals and who refused them, blind repeats and use, and shows the folders they came from.
- `failures` lists the sessions that lost the most to one command, arguments that keep going wrong, what the agent did after a failure and whether that worked, and failed model requests.
- `rules` counts broken working rules that a log can prove, such as a check piped into `tail`, and compares them with the days before.
- `context` shows the largest tool results, compactions and files read again and again.
- `cache` shows what Claude Code sent again because its prompt cache was gone, why, and what that cost.
- `report` prints day-by-day quality numbers and the worst commands. Cost columns join from aiusage's `aiusage.db` in `~/.local/share/ai-dev-tools/aiusage/` when it exists. `cache` uses the prices saved there.
- The `session-analyzer` skill runs the commands for you, with built-in defaults if the mirror is in its default place.

## Install

Use Python 3.12 or newer as `python3`.

Claude Code

```text
/plugin marketplace add https://github.com/alarich/marketplace
/plugin install session-analyzer@ai-dev-tools
```

GitHub Copilot CLI

```sh
copilot plugin marketplace add https://github.com/alarich/marketplace
copilot plugin install session-analyzer@ai-dev-tools
```

Codex

```sh
codex plugin marketplace add https://github.com/alarich/marketplace
codex plugin add session-analyzer@ai-dev-tools
```

Register the marketplace once per client. Start a new session after installation.

## Usage

`session-analyzer` below means the executable `<plugin root>/bin/session-analyzer`. The plugin root is `~/.claude/plugins/cache/ai-dev-tools/session-analyzer/<version>/` in Claude Code, `~/.copilot/installed-plugins/ai-dev-tools/session-analyzer/` in Copilot CLI and `~/.codex/plugins/cache/ai-dev-tools/session-analyzer/<version>/` in Codex.

```sh
session-analyzer doctor
session-analyzer sync
session-analyzer commands                       # the last 7 days
session-analyzer commands --days 30 --folder app
session-analyzer commands --command "git push"  # one command in detail
session-analyzer failures --days 30             # what went wrong and what agents did next
session-analyzer rules --days 30                # broken working rules
session-analyzer context --days 30              # what fills the context
session-analyzer cache --days 30                # context paid for twice
session-analyzer report
session-analyzer forensics
session-analyzer init  # creates the profile that calibrate updates
session-analyzer calibrate --profile ~/.config/ai-dev-tools/session-analyzer/profiles/default.json --dry-run
```

`session-analyzer paths` prints the resolved locations. Rendered reports are saved under `<data_dir>/report` unless `--output PATH` is used.

The plugin ships no scheduler. A weekly cron entry can call a clone of the repository, whose path stays the same across versions:

```cron
7 22 * * 0  { <clone>/session-analyzer/bin/session-analyzer sync --quiet && <clone>/session-analyzer/bin/session-analyzer report --days 7; } >> <log> 2>&1
```

Reports require a sync with the selected profile. Days are local dates, as in aiusage. Report files must be outside the checkout. Daily ratio columns use the tool-call volume of the harnesses that support each ratio. Calibration preserves bands without qualifying observations.

## Configuration

Config is `~/.config/ai-dev-tools/session-analyzer/config.json` by default. `AI_DEV_TOOLS_CONFIG_HOME` and `AI_DEV_TOOLS_DATA_HOME` replace the `ai-dev-tools` folders; otherwise `XDG_CONFIG_HOME` and `XDG_DATA_HOME` are honored. The default config and profile files are optional; `init` creates both for customizing. A path supplied with `--config` or `--profile`, or as `profile` or `projects` in the config, must point to an existing file. Unknown settings warn. An unknown harness ID fails validation. `init --force` overwrites `config.json` and resets `profiles/default.json` to the defaults. See [skills/session-analyzer/references/configuration.md](skills/session-analyzer/references/configuration.md) for every key and a worked example.

## Data

The index stores counters, times, harness coverage, hashed error signatures and names: commands with their subcommand, your scripts, tools, skills, subagents and project folders. Those names are readable, so keep the index and reports on your computer. It also stores the names, without folders, of files that one agent read at least 5 times, and options and single words of commands that failed at least 3 times and in 2 sessions; paths are cut to their last part, and values that look like secrets are left out. It does not store other command arguments, prompt text, tool output, raw branch names, raw session names, real cwd paths, raw archive paths, raw databases or raw archive contents.

Local files:

```text
~/.config/ai-dev-tools/session-analyzer/config.json
~/.config/ai-dev-tools/session-analyzer/projects.json          # optional
~/.config/ai-dev-tools/session-analyzer/profiles/default.json  # optional
~/.local/share/ai-dev-tools/session-analyzer/
~/.local/share/ai-dev-tools/session-analyzer/logs/
```

To rebuild the index after a schema migration, or to roll back a bad one, stop the tool, remove the DB and report files under your `data_dir`, then run `session-analyzer sync`. The raw archives stay unchanged.

## Limits

Indexes Claude Code, Pi, Codex, Copilot CLI and OpenCode. Ratios skip [unsupported counters](docs/harness-coverage.md). Run `sync` after upgrading to reclassify guard refusals and rescore Pi skill prompts.

Hosts follow directory order. Failed syncs show UTC attempts when available. Older sessions count. Incomplete mirrors, absent harnesses and missing costs can undercount usage.

Sync warns about damaged records, unreadable session files and ambiguous fork history. If a previously indexed file or OpenCode snapshot becomes unreadable or is replaced by a nonregular entry, sync keeps the prior index and exits with an error. Re-run sync after repairing the file. Sync also keeps the prior index when a scan yields no sessions, when a previously indexed file is missing from the archive (for example an unmounted host folder), or when a damaged or empty file has fewer readable records than before. After removing files or changing `archive_root` on purpose, use `sync --allow-empty` to accept the smaller or empty index. An intact file that got shorter is indexed with a warning.

If the archive root is missing, run `session-archive sync` to create the mirror or set `archive_root` to an existing mirror. Invalid config, unreadable archive roots, unsafe paths or symlinks, and index or report write failures still cause errors.

## Development

Run `devtools/validate --plugin session-analyzer` from the marketplace root.
