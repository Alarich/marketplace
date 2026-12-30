# session-archive

A local mirror of raw AI assistant session files from every supported tool, on this machine and on SSH hosts.

## Why

AI tools rotate or delete old session logs. session-archive keeps a copy of every one.

## How it works

`session-archive sync` copies session files from this machine and SSH hosts into one local folder. session-analyzer and topic-time read this mirror.

Default roots per tool:

| Harness | Default source | Archive namespace |
| --- | --- | --- |
| `claude-code` | `~/.claude/projects`, without `memory/` | `hosts/<host>/projects/` legacy layout |
| `pi` | `~/.pi/agent/sessions` | `hosts/<host>/harnesses/pi/sessions/` |
| `codex` | `~/.codex/sessions` and `archived_sessions` | `hosts/<host>/harnesses/codex/sessions/` |
| `copilot` | `~/.copilot/session-state` | `hosts/<host>/harnesses/copilot/sessions/<session>/events.jsonl.gz` |
| `opencode` | `${XDG_DATA_HOME:-~/.local/share}/opencode/opencode.db` | `hosts/<host>/harnesses/opencode/latest/opencode.db.gz` |
| `antigravity` | `~/.gemini/antigravity-cli/conversations` | `hosts/<host>/harnesses/antigravity/conversations/<id>.db.gz` |

Raw stores are scoped by host and harness. A Claude session's folder, with its tool results, is archived too. Codex compresses older logs to `.jsonl.zst`; both forms share one archive entry. OpenCode is archived as one latest SQLite snapshot per host. If a new snapshot lacks sessions or messages that the old one had, the old one stays beside it ([details](docs/opencode-snapshots.md)).

Prompt histories, Copilot's session store and session files, and Antigravity's brain folder are archived too ([details](docs/coverage.md)).

If the archive volume treats different names as identical (for example, `Work` and `work`), sync skips the conflicting paths, continues with other sessions and exits with an error. Use a volume that distinguishes those names to preserve both.

## Install

Use Python 3.12 or newer as `python3`.

Claude Code

```text
/plugin marketplace add https://github.com/alarich/marketplace
/plugin install session-archive@ai-dev-tools
```

GitHub Copilot CLI

```sh
copilot plugin marketplace add https://github.com/alarich/marketplace
copilot plugin install session-archive@ai-dev-tools
```

Codex

```sh
codex plugin marketplace add https://github.com/alarich/marketplace
codex plugin add session-archive@ai-dev-tools
```

Register the marketplace once per client. Start a new session after installation.

## Usage

`session-archive` below means the executable `<plugin root>/bin/session-archive`. The plugin root is `~/.claude/plugins/cache/ai-dev-tools/session-archive/<version>/` in Claude Code, `~/.copilot/installed-plugins/ai-dev-tools/session-archive/` in Copilot CLI and `~/.codex/plugins/cache/ai-dev-tools/session-archive/<version>/` in Codex.

```sh
session-archive doctor
session-archive paths
session-archive sync
session-archive report
session-archive prune      # lists archived sessions unused for 14 days
```

Without a config file, `doctor` and `sync` use local-only defaults. Run `session-archive init` to create a config for custom paths, SSH hosts or the Windows home under WSL.

`sync --limit N` is a smoke-test pull. It limits downloads into the mirror and leaves the completion timestamp unset.

`prune --delete` removes the listed sessions from this machine once each is proven identical to its archived copy. See [docs/prune.md](docs/prune.md) for what it keeps and why.

The plugin ships no scheduler. To sync on a schedule, clone the repository and have cron call `<clone>/session-archive/bin/session-archive sync --quiet`. An installed plugin's folder changes with each version.

## Configuration

Config is `~/.config/ai-dev-tools/session-archive/config.json` by default. `AI_DEV_TOOLS_CONFIG_HOME` and `AI_DEV_TOOLS_DATA_HOME` replace the `ai-dev-tools` folders; otherwise `XDG_CONFIG_HOME` and `XDG_DATA_HOME` are honored. Every key has a built-in default, `{}` is valid, and unknown keys warn instead of failing. `init --force` overwrites an existing config. See [skills/session-archive/references/configuration.md](skills/session-archive/references/configuration.md) for every key and a worked example.

Store real hostnames, SSH aliases and source overrides only in your config file.

## Data

The data folder, which is also the archive mirror (`hosts/` inside), is `~/.local/share/ai-dev-tools/session-archive/` by default. Local-only files:

```text
~/.config/ai-dev-tools/session-archive/config.json
~/.local/share/ai-dev-tools/session-archive/          # mirror (hosts/), report/, .lastsync
~/.local/share/ai-dev-tools/session-archive/logs/
```

Copilot's root is `session-state/`, not `~/.copilot`. Beside it, only `session-store.db` is read. `~/.copilot/config.json`, which holds GitHub auth tokens, is never read. Like every harness, Copilot is archived by default once its root exists. Its logs include prompts, tool output and file contents. Set `{"copilot": {"enabled": false}}` under `harnesses` to opt out.

Keep real hosts, credentials, and archive contents out of git.

Sync never copies the mirror off this machine. The `drive-backup` plugin can.

## Limits

Commands for one SSH host share a connection, which closes when sync ends. Sharing is skipped when the `ssh` command or your SSH config already sets it, when no short enough socket folder can be created, or when the first connection fails. Each command then connects on its own.

Compressed Codex logs need a zstd decoder: Python 3.14, the zstd library or the `zstd` command. `doctor` shows which one was found, and sync reports an error without one.

Missing roots are recorded as absent/skipped and do not fail other harnesses. Unreadable folders are reported while other sessions are archived. `report` places sessions by their last change at the source, or by archive time when that is unknown. An optional host that is offline, unresolvable, or temporarily unreachable is informational too. The mirror keeps usable data from prior successful syncs and other hosts. Only new work on the unreachable host may be missing.

Sync compares source size and modification time to detect same-size edits, checks existing gzip files before skipping them, and keeps the previous archive through incomplete transfers. If an append-only session becomes shorter, sync keeps the longer archive. A prefix adds nothing. Other complete shorter transfers are preserved as private gzip files with a .rewrite- suffix and a content hash. These belong to the same private archive and require the same retention and access controls. Readers and prune use only the original .gz file. No alternate is restored automatically or collected for a pruned log. It prints how many it kept and records `files_kept_longer` in `last-sync.json`. It preserves nested Pi paths.

## Development

Run `devtools/validate --plugin session-archive` from the marketplace root. The tests check mirroring in an isolated synthetic archive.
