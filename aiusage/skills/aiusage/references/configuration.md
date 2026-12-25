# aiusage configuration

All configuration lives in one file, `<config home>/aiusage/config.json`. The config home is `$AI_DEV_TOOLS_CONFIG_HOME`, else `$XDG_CONFIG_HOME/ai-dev-tools`, else `~/.config/ai-dev-tools`. `aiusage paths` prints the resolved path.

Without a default config file, aiusage runs with its built-in local-only defaults and leaves the config path untouched. The file only needs the keys you change. An explicit `--config` path must exist. Unknown keys are ignored with a one-line warning. The agent reads and edits this file itself: run `aiusage init` to create it, edit it with the user's answers, then run `aiusage doctor`, which prints the config path, keys that differ from defaults, and pricing cache status.

## Ask at setup

The defaults enable all six built-in readers on this machine. If the user wants to customize the setup, ask:

- Whether to also collect usage from any remote machines over SSH (`hosts`), and if so, each host's display name and `ssh` command.
- Whether to leave out this machine (`local: false`) when collecting only from remote hosts.

## Keys

| Key | Type | Default | What it does and when to change it |
| --- | --- | --- | --- |
| `local` | boolean | `true` | Collect AI tool usage on this machine. Set to `false` only if this machine only aggregates remote SSH hosts. |
| `local_name` | string | This machine's hostname | The name this machine's usage is stored under. Set it to the current name on a computer whose hostname changes with the network, as macOS can do; otherwise each new name counts as another machine. Use the same value in session-archive. |
| `hosts` | array of objects | `[]` | Remote SSH hosts to collect from. Each object has `name` (non-empty string, unique), `ssh` (string starting with `ssh`, e.g. `"ssh example-workstation"`; `StrictHostKeyChecking=accept-new` and `ConnectTimeout=5` are added unless the command sets them), and optional `enabled` (boolean, default `true`). |
| `tools` | non-empty array of objects | All 6 built-in tools (`claude`, `codex`, `copilot`, `opencode`, `pi`, `pi-codex`) | Readers to run on each host. Each object has `name` (one of the built-in tool names) and `detect` (shell test command run before invoking the reader). Trim the list only if you want to skip an installed tool. |
| `tools[].reader` | string | none | Reads a folder instead of a built-in tool. The only value is `"usage-log"`, for a workflow runner that logs its own model calls ([format](../../../docs/accounting.md#usage-logs)). `name` is then free, but not a built-in tool's name, and becomes the tool name in reports. If every entry in `tools` has a `reader`, the default tools run too. |
| `tools[].path` | string | none | The log folder, required with `reader`. Starts with `/` or `~`, which each host expands to its own home folder. |
| `pricing.source` | string | `"litellm"` | Must be `"litellm"`. Prices come only from the fetched LiteLLM price list; there are no built-in rates. A usage log's own `cost_usd` is used as it is. |
| `pricing.refresh_days` | integer >= 1 | `7` | Days before `sync` refreshes the cached LiteLLM price list. Raise or lower to control fetch frequency. |
| `logging.enabled` | boolean | `false` | Appends internal sync/command log lines to `aiusage.log`. Turn on when debugging sync runs. |
| `logging.path` | path string | `<data home>/aiusage/logs` | Directory for `aiusage.log` when logging is enabled. Relative paths resolve against the config file's folder. |

The session-archive mirror needs no key here. If it exists, `sync` uses it, at the location that session-archive's own config gives ([details](../../../docs/accounting.md#session-archive)). Use the same host names in both plugins.

`init` writes the built-in defaults to `config.json` and creates `<data home>/aiusage` with mode `0700`. `--force` overwrites an existing config.

## Worked example

Synthetic values for collecting this machine plus one SSH host, with logging enabled:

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
  "tools": [
    {
      "name": "claude",
      "detect": "test -d ~/.claude/projects"
    },
    {
      "name": "codex",
      "detect": "test -d ~/.codex/sessions"
    },
    {
      "name": "copilot",
      "detect": "test -d \"${COPILOT_HOME:-$HOME/.copilot}/session-state\""
    }
  ],
  "pricing": {
    "source": "litellm",
    "refresh_days": 7
  },
  "logging": {
    "enabled": true
  }
}
```

To count a runner's usage log beside the default tools, this is the whole file:

```json
{
  "tools": [
    {
      "name": "example-runner",
      "reader": "usage-log",
      "path": "~/.local/state/example-runner-usage",
      "detect": "test -d ~/.local/state/example-runner-usage"
    }
  ]
}
```

If `tools` already lists built-in tools, append the entry to that list.

## Environment

`AI_DEV_TOOLS_CONFIG_HOME` and `AI_DEV_TOOLS_DATA_HOME` move the config and data homes. `--config PATH` reads another config file and `--db PATH` overrides the SQLite database path for one command.
