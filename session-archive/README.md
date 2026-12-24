# session-archive

A local mirror of raw AI assistant session files from every supported tool, on this machine and on SSH hosts.

## Why

AI tools rotate or delete old session logs. session-archive keeps a copy of every one.

## How it works

`session-archive sync` copies session files from this machine and SSH hosts into one local folder, with an optional S3 backup. A normal `sync` runs source→local, local→S3, then S3→local reconciliation. The S3→local leg prints its pull plan and proceeds with the full reconcile. session-analyzer and topic-time read this mirror.

Default roots per tool:

| Harness | Default source | Archive namespace |
| --- | --- | --- |
| `claude-code` | `~/.claude/projects` | `hosts/<host>/projects/` legacy layout |
| `pi` | `~/.pi/agent/sessions` | `hosts/<host>/harnesses/pi/sessions/` |
| `codex` | `~/.codex/sessions` | `hosts/<host>/harnesses/codex/sessions/` |
| `copilot` | `~/.copilot/session-state` | `hosts/<host>/harnesses/copilot/sessions/<session>/events.jsonl.gz` |
| `opencode` | `${XDG_DATA_HOME:-~/.local/share}/opencode/opencode.db` | `hosts/<host>/harnesses/opencode/latest/opencode.db.gz` |

Raw stores are scoped by host and harness. OpenCode is archived as one latest SQLite snapshot per host. If a new snapshot lacks sessions or messages that the old one had, the old one stays beside it ([details](docs/remote-requests.md#opencode-snapshots)).

If the archive volume treats different names as identical (for example, `Work` and `work`), sync skips the conflicting paths, continues with other sessions and exits with an error. Use a volume that distinguishes those names to preserve both.

## Install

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

Register the marketplace once per client. Start a new session after installation.

## Usage

`session-archive` below means the executable `<plugin root>/bin/session-archive`. Claude Code installs the plugin in `~/.claude/plugins/cache/ai-dev-tools/session-archive/<version>/`, and Copilot CLI in `~/.copilot/installed-plugins/ai-dev-tools/session-archive/`.

```sh
session-archive doctor
session-archive paths
session-archive sync
session-archive report
```

Without a config file, `doctor` and `sync` use local-only defaults. Run `session-archive init` to create a config for custom paths, SSH hosts, or S3.

`sync --limit N` is a smoke-test pull. It limits local mirror downloads, skips S3 and leaves the completion timestamp unset.

The plugin ships no scheduler. To sync on a schedule, clone the repository and have cron call `<clone>/session-archive/bin/session-archive sync --quiet`. An installed plugin's folder changes with each version.

S3 is optional. With no enabled S3 sink, sync says nothing about S3. A sink that is enabled but has missing or invalid S3 env is skipped with an `S3 push and S3→local backstop skipped` warning, printed even under `--quiet`, and the local mirror still runs. Each host's `.meta/last-sync.json` records the S3 outcome under `s3`. `--require-s3` fails the run after the local mirror when S3 can't run. It can't be combined with `--limit`.

Cron does not read your shell profile, so S3 variables exported there are missing in a cron job. Give the job the variables from a file only you can read, and add `--require-s3` if a missing S3 setup should fail the run:

```cron
0 14 * * *  . "$HOME/.config/ai-dev-tools/session-archive/s3.env" && <clone>/session-archive/bin/session-archive sync --quiet --require-s3 >> <log> 2>&1
```

Here `s3.env` (mode 600) holds `export AI_ARCHIVE_S3_...=...` lines for the variables your config names.

## Configuration


Config is `~/.config/ai-dev-tools/session-archive/config.json` by default. `AI_DEV_TOOLS_CONFIG_HOME` and `AI_DEV_TOOLS_DATA_HOME` replace the `ai-dev-tools` folders; otherwise `XDG_CONFIG_HOME` and `XDG_DATA_HOME` are honored. Every key has a built-in default, `{}` is valid, unknown keys warn instead of failing, and an S3 sink without `"enabled": true` is off. `init --force` overwrites an existing config. See [skills/session-archive/references/configuration.md](skills/session-archive/references/configuration.md) for every key and a worked example.

Store real bucket names, hostnames, SSH aliases, source overrides, and credential env var names only in your config file. Secret values stay in environment variables, not JSON.

## Data

The data folder, which is also the archive mirror (`hosts/` inside), is `~/.local/share/ai-dev-tools/session-archive/` by default. Local-only files:

```text
~/.config/ai-dev-tools/session-archive/config.json
~/.local/share/ai-dev-tools/session-archive/          # mirror (hosts/), report/, s3-ledger/, .lastsync
~/.local/share/ai-dev-tools/session-archive/logs/
```

Copilot's root is `session-state/`, not `~/.copilot`. Only each session's `events.jsonl` is mirrored, and `~/.copilot/config.json`, which holds GitHub auth tokens, is outside the root and never read. Like every harness, Copilot is archived by default once its root exists, and its logs go to the S3 sink when one is enabled. Those logs include prompts, tool output and file contents. Set `{"copilot": {"enabled": false}}` under `harnesses` to opt out.

Keep real hosts, bucket names, credentials, and archive contents out of git.

[docs/remote-requests.md](docs/remote-requests.md) explains `s3-ledger/`, S3 backoff and shared SSH connections.

## Limits

Missing roots are recorded as absent/skipped and do not fail other harnesses. Unreadable folders are reported while other sessions are archived. `report` places sessions by their last change at the source, or by archive time when that is unknown. An optional host that is offline, unresolvable, or temporarily unreachable is informational too. The mirror keeps usable data from prior successful syncs and other hosts. Only new work on the unreachable host may be missing.

Sync compares source size and modification time to detect same-size edits, checks existing gzip files before skipping them, and keeps the previous archive through incomplete transfers. If a session becomes shorter at its source, sync keeps the longer archive, since a rewrite looks the same as lost data. It prints how many it kept and records `files_kept_longer` in `last-sync.json`. It preserves nested Pi paths. The S3 backstop verifies the gzip and checks its size and digest when supplied. If size metadata is missing, it can restore a missing archive, and the push downloads the object to measure it before replacing it. S3 push compares content digests for equal-size sessions, and the backstop can replace a corrupt gzip even when its sidecars remain intact. A source-verified OpenCode snapshot stays in the mirror after an upload error. When its source is unavailable, S3 can replace a stale local snapshot, but not one that S3 never received. Sync uploads that one later, or reports `s3_conflict` and keeps both copies if S3 changed too.

## Development

Run `devtools/validate --plugin session-archive` from the marketplace root. The tests check mirroring and reconciliation in an isolated synthetic archive.
