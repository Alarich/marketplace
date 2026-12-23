# session-archive configuration

All configuration lives in one file, `<config home>/session-archive/config.json`. The config home is `$AI_DEV_TOOLS_CONFIG_HOME`, else `$XDG_CONFIG_HOME/ai-dev-tools`, else `~/.config/ai-dev-tools`. `session-archive paths` prints the resolved path.

Every key has a built-in default, so the file only needs the keys you change; `{}` is a valid config. Unknown keys are ignored with a one-line warning. The agent reads and edits this file itself: run `session-archive init` to create it, edit it with the user's answers, then run `session-archive doctor`, which prints the config path, keys that differ from defaults, and S3 env status.

The archive exists so sessions are never lost across machines; there is no prune or forget command. Mirror directories are created with mode `0700`.

## Ask at setup

Explain plainly before enabling: **whole sessions are copied verbatim — prompts, tool output, and file contents** — into the local mirror (and to S3 if an S3 sink is enabled). Then ask:

- Which harnesses to archive (`claude-code`, `pi`, `codex`, `copilot`, `opencode`; all five default to enabled) and whether any harness uses a non-default root or database path.
- Which sources to include: this machine (`local`, default `true`) and any remote machines over SSH (`hosts`: display name and `ssh` command).
- Whether to enable an S3-compatible backup sink (`sinks` entry with `"type": "s3", "enabled": true`); S3 is off by default, and credentials stay in environment variables rather than `config.json`.

## Keys

| Key | Type | Default | What it does and when to change it |
| --- | --- | --- | --- |
| `local` | boolean | `true` | Archive sessions from this machine. Set to `false` only when archiving solely from remote SSH hosts (or test fixtures). |
| `hosts` | array of objects | `[]` | Remote SSH hosts to mirror. Each object has `name` (non-empty string), `ssh` (e.g. `"ssh devbox"`), and optional `enabled` (boolean, default `true`). An entry named like this machine's hostname is skipped. Names that differ only in case or punctuation otherwise collide and are rejected. |
| `harnesses.<id>.enabled` | boolean | `true` | Enables or disables one built-in harness (`claude-code`, `pi`, `codex`, `copilot`, `opencode`). Set to `false` to opt out of a harness. |
| `harnesses.<id>.root` | path string | Harness standard root | Overrides the source directory for a JSONL harness (`claude-code`, `pi`, `codex`, `copilot`). Relative paths resolve against the config file's folder. |
| `harnesses.opencode.db_path` | path string | `$XDG_DATA_HOME/opencode/opencode.db` when that variable is an absolute path, else `~/.local/share/opencode/opencode.db` | Overrides the SQLite database path for `opencode`. Set it if cron or non-login SSH does not see your `XDG_DATA_HOME`. |
| `sinks` | array of objects | Local mirror in `<data home>/session-archive`, S3 disabled | Destination sinks. A `"type": "local"` sink accepts an optional `path` (overrides mirror root). It cannot be disabled, because every sync writes the mirror and S3 uploads are made from it. A `"type": "s3"` sink defaults `enabled` to `false` (an S3 sink without `enabled: true` is off) and names the credential env vars: `endpoint_env`, `bucket_env`, `access_key_env`, `secret_key_env`, `region_env`. |
| `sources` | array of objects | Standard local source | Optional legacy/fixture source entries (`type`: `"claude-code"` or `"fixture"`, `name`, `path`, `enabled`). Fixture sources are for synthetic tests only. |
| `logging.enabled` | boolean | `false` | Appends internal sync/command log lines to `session-archive.log`. |
| `logging.path` | path string | `<data home>/session-archive/logs` | Directory for internal logs when logging is enabled. Relative paths resolve against the config file's folder. |

SSH paths expand a leading `~/` or `$HOME/` against the remote account home. `$XDG_DATA_HOME/` works for `db_path`. Other dollar signs remain literal.

A source or sink marked `"optional": true` and `"available": false` is skipped. Configure the S3 endpoint with its final HTTPS URL. The client treats redirects as S3 errors.

With no config file, doctor and sync use the built-in local-only defaults. Use an existing file when supplying `--config`.

`init` writes the built-in defaults to `config.json` and creates `<data home>/session-archive` with mode `0700`. `--force` overwrites an existing config.

## Worked example

Synthetic values archiving this machine and one SSH host, opting out of `pi`, overriding `codex`'s root, and leaving S3 disabled until credentials are configured:

```json
{
  "local": true,
  "hosts": [
    {
      "name": "example-workstation",
      "ssh": "ssh example-workstation",
      "enabled": true
    }
  ],
  "harnesses": {
    "claude-code": { "enabled": true },
    "pi": { "enabled": false },
    "codex": { "enabled": true, "root": "~/synthetic-codex/sessions" },
    "copilot": { "enabled": true },
    "opencode": { "enabled": true }
  },
  "sinks": [
    {
      "name": "local-mirror",
      "type": "local",
      "enabled": true
    },
    {
      "name": "s3-compatible",
      "type": "s3",
      "enabled": false,
      "endpoint_env": "AI_ARCHIVE_S3_ENDPOINT_URL",
      "bucket_env": "AI_ARCHIVE_S3_BUCKET",
      "access_key_env": "AI_ARCHIVE_S3_ACCESS_KEY_ID",
      "secret_key_env": "AI_ARCHIVE_S3_SECRET_ACCESS_KEY",
      "region_env": "AI_ARCHIVE_S3_REGION"
    }
  ],
  "logging": {
    "enabled": false
  }
}
```

## Environment

`AI_DEV_TOOLS_CONFIG_HOME` and `AI_DEV_TOOLS_DATA_HOME` move the config and data homes. `--config PATH` reads another config file and `--archive-root PATH` overrides the mirror root for one command. S3 credentials live only in the environment variables named by the S3 sink.
