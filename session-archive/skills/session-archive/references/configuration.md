# session-archive configuration

All configuration lives in one file, `<config home>/session-archive/config.json`. The config home is `$AI_DEV_TOOLS_CONFIG_HOME`, else `$XDG_CONFIG_HOME/ai-dev-tools`, else `~/.config/ai-dev-tools`. `session-archive paths` prints the resolved path.

Every key has a built-in default, so the file only needs the keys you change; `{}` is a valid config. Unknown keys are ignored with a one-line warning. The agent reads and edits this file itself: run `session-archive init` to create it, edit it with the user's answers, then run `session-archive doctor`, which prints the config path and the keys that differ from defaults.

The archive exists so sessions are never lost across machines, and no command deletes archived sessions. `prune` only removes this machine's originals ([details](../../../docs/prune.md)). Mirror directories are created with mode `0700`.

## Ask at setup

Explain plainly before enabling: **whole sessions are copied verbatim — prompts, tool output, and file contents** — into the local mirror. Then ask:

- Which harnesses to archive (`claude-code`, `pi`, `codex`, `copilot`, `opencode`, `antigravity`; all default to enabled) and whether any harness uses a non-default root or database path.
- Which sources to include: this machine (`local`, default `true`) and any remote machines over SSH (`hosts`: display name and `ssh` command).
- Under WSL, whether to include sessions of tools installed on the Windows side (`hosts`: display name and `home`).

## Keys

| Key | Type | Default | What it does and when to change it |
| --- | --- | --- | --- |
| `local` | boolean | `true` | Archive sessions from this machine. Set to `false` only when archiving solely from remote SSH hosts (or test fixtures). |
| `local_name` | string | This machine's hostname | The name this machine's sessions are stored under. Set it to the current name on a computer whose hostname changes with the network, as macOS can do; otherwise each new name counts as another machine. Use the same value in aiusage. |
| `hosts` | array of objects | `[]` | Other homes to mirror, usually remote SSH hosts. Each object has `name` (non-empty string), `ssh` (e.g. `"ssh devbox"`), and optional `enabled` (boolean, default `true`). The `ssh` command may end in `env HOME=/other/home` to read another home on that host ([how](add-a-computer.md)). For another home folder on this machine, give `home` (absolute path) instead of `ssh`, for example the Windows home seen from WSL. Its tools are read from their standard folders, custom `harnesses` roots do not apply to it, and `prune` never touches it. Copies that Claude Desktop keeps of its SSH sessions (`ssh-<session id>` folders) are skipped once the original is archived from another host. An entry named like this machine's hostname is skipped. Names that differ only in case or punctuation otherwise collide and are rejected. |
| `harnesses.<id>.enabled` | boolean | `true` | Enables or disables one built-in harness (`claude-code`, `pi`, `codex`, `copilot`, `opencode`, `antigravity`), including its prompt history and other [extra files](../../../docs/coverage.md). Set to `false` to opt out of a harness. |
| `harnesses.<id>.root` | path string | Harness standard root | Overrides the source directory of a harness other than `opencode`. Extra files such as `history.jsonl`, `archived_sessions/`, `session-store.db` and `brain/` are looked for beside it. Relative paths resolve against the config file's folder. |
| `harnesses.opencode.db_path` | path string | `$XDG_DATA_HOME/opencode/opencode.db` when that variable is an absolute path, else `~/.local/share/opencode/opencode.db` | Overrides the SQLite database path for `opencode`. Set it if cron or non-login SSH does not see your `XDG_DATA_HOME`. |
| `sinks` | array of objects | Local mirror in `<data home>/session-archive` | Where the archive is written. A `"type": "local"` sink accepts an optional `path` (overrides mirror root). It cannot be disabled, because every sync writes the mirror. |
| `sources` | array of objects | Standard local source | Optional legacy/fixture source entries (`type`: `"claude-code"` or `"fixture"`, `name`, `path`, `enabled`). Fixture sources are for synthetic tests only. |
| `logging.enabled` | boolean | `false` | Appends internal sync/command log lines to `session-archive.log`. |
| `logging.path` | path string | `<data home>/session-archive/logs` | Directory for internal logs when logging is enabled. Relative paths resolve against the config file's folder. |
| `prune.days` | whole number | `14` | How many days a local session must be unchanged before `prune` lists it. `--days` overrides it for one command. |

SSH paths expand a leading `~/` or `$HOME/` against the remote account home. `$XDG_DATA_HOME/` works for `db_path`. Other dollar signs remain literal.

A source or sink marked `"optional": true` and `"available": false` is skipped.

With no config file, doctor and sync use the built-in local-only defaults. Use an existing file when supplying `--config`.

`init` writes the built-in defaults to `config.json` and creates `<data home>/session-archive` with mode `0700`. `--force` overwrites an existing config.

## Worked example

Synthetic values archiving this machine, its Windows side and one SSH host, opting out of `pi` and overriding `codex`'s root:

```json
{
  "local": true,
  "hosts": [
    {
      "name": "example-workstation",
      "ssh": "ssh example-workstation",
      "enabled": true
    },
    {
      "name": "example-laptop-windows",
      "home": "/mnt/c/Users/example"
    }
  ],
  "harnesses": {
    "claude-code": { "enabled": true },
    "pi": { "enabled": false },
    "codex": { "enabled": true, "root": "~/synthetic-codex/sessions" },
    "copilot": { "enabled": true },
    "opencode": { "enabled": true },
    "antigravity": { "enabled": true }
  },
  "sinks": [
    {
      "name": "local-mirror",
      "type": "local",
      "enabled": true
    }
  ],
  "logging": {
    "enabled": false
  },
  "prune": {
    "days": 14
  }
}
```

## Environment

`AI_DEV_TOOLS_CONFIG_HOME` and `AI_DEV_TOOLS_DATA_HOME` move the config and data homes. `--config PATH` reads another config file and `--archive-root PATH` overrides the mirror root for one command.
