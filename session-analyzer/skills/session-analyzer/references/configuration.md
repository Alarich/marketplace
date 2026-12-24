# session-analyzer configuration

All configuration lives in one file, `<config home>/session-analyzer/config.json`. The config home is `$AI_DEV_TOOLS_CONFIG_HOME`, else `$XDG_CONFIG_HOME/ai-dev-tools`, else `~/.config/ai-dev-tools`. `session-analyzer paths` prints the resolved path.

The default config file is optional. Every key has a built-in default, so a config file only needs the keys you change. `{}` is valid. Unknown settings are ignored with a one-line warning. A harness ID under `harnesses` must match a built-in adapter, and a typo there fails configuration validation. To customize settings, run `session-analyzer init` and edit the file with the user's choices. `session-analyzer doctor` prints the config source, keys that differ from defaults, and archive readiness.

## Ask at setup

The analyzer works from defaults whenever `session-archive` uses its default mirror path. Ask only when customizing:

- Whether their session archive mirror lives somewhere other than the default `session-archive` data folder (`archive_root`).
- Whether they want to exclude any built-in analyzer harness (`claude-code`, `pi`, `codex`, `copilot`, `opencode`; all default to enabled).

## Keys

| Key | Type | Default | What it does and when to change it |
| --- | --- | --- | --- |
| `archive_root` | path string | `<data home>/session-archive` | Path to the `session-archive` mirror. Change only if the mirror lives elsewhere. |
| `data_dir` | path string | `<data home>/session-analyzer` | Where `sessions.db` and saved reports are written. |
| `projects` | path string | `<config home>/session-analyzer/projects.json` | Optional private project-classification rules file. |
| `profile` | path string | `<config home>/session-analyzer/profiles/default.json` | Custom sentiment, frustration and band-threshold profile. Built-in defaults apply when the default file is absent. |
| `harnesses.<id>.enabled` | boolean | `true` | Enables or disables one built-in adapter (`claude-code`, `pi`, `codex`, `copilot`, `opencode`). Disabling a harness deletes its rows on the next `sync`. |
| `logging.enabled` | boolean | `false` | Appends internal sync/command log lines to `session-analyzer.log`. |
| `logging.path` | path string | `<data home>/session-analyzer/logs` | Directory for internal logs when logging is enabled. |

Configured paths must be non-empty strings. An explicit `--config`, `--profile`, `profile`, or `projects` path must point to an existing file. Relative paths resolve against the config file's folder. `init` writes the built-in defaults to `config.json`, writes `profiles/default.json` if missing, and creates `<data home>/session-analyzer` with mode `0700`. Re-running `init` restores a missing default profile and preserves the existing config. `--force` overwrites `config.json` and resets `profiles/default.json`.

Profile sections `frustration`, `sentiment`, and `bands` must be JSON objects. Marker lists may be empty. Every entry in a marker list must be a non-blank string. `match` is `word` or `substring`. The built-in profile uses `word`, so `stop` does not match `stopwatch`. A profile file with custom markers and no `match` keeps `substring`, so word stems still work; set `"match": "word"` to change it, then run `sync`. A band has finite numeric `good` and `mid` thresholds and a `direction` of `higher_better` or `lower_better`. For `higher_better`, `good` must be at least `mid`. For `lower_better`, `good` must be at most `mid`.

## Worked example

Synthetic values with `pi` disabled and logging enabled:

```json
{
  "harnesses": {
    "claude-code": { "enabled": true },
    "pi": { "enabled": false },
    "codex": { "enabled": true },
    "copilot": { "enabled": true },
    "opencode": { "enabled": true }
  },
  "logging": {
    "enabled": true
  }
}
```

## Environment

`AI_DEV_TOOLS_CONFIG_HOME` and `AI_DEV_TOOLS_DATA_HOME` move the config and data homes. `--config PATH` reads another config file and `--profile PATH` overrides the profile for one command.
