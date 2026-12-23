# topic-time configuration

All configuration lives in one file, `<config home>/topic-time/config.json`. The config home is `$AI_DEV_TOOLS_CONFIG_HOME`, else `$XDG_CONFIG_HOME/ai-dev-tools`, else `~/.config/ai-dev-tools`. `topic-time paths` prints the resolved path.

The default config file is optional. Every key has a built-in default, so the file only needs the keys you change; `{}` is a valid config. Unknown keys are ignored with a one-line warning. To store overrides, run `topic-time init` and edit the file with the user's consent. Run `topic-time doctor` to see config status and archive readiness.

## Ask at setup

The built-in defaults give a working free-text setup whenever `session-archive` uses its default mirror path. Ask only:

- Whether they want Jira expansion on by default (`jira.expand: true`) or only when passing `--jira` (default `false`). Remind them Jira credentials stay in environment variables or the `jira` CLI config, never in `config.json`.
- Whether they want to exclude any archived harness (`claude-code`, `pi`, `copilot`, `codex`, `opencode`; all default to enabled).
- Whether their session archive mirror lives somewhere other than the default `session-archive` data folder (`archive_root`).

## Keys

| Key | Type | Default | What it does and when to change it |
| --- | --- | --- | --- |
| `archive_root` | path string | `<data home>/session-archive` | Path to the `session-archive` mirror. Relative paths resolve against the config file's folder. |
| `session_analyzer_data` | path string | `<data home>/session-analyzer` | Optional metadata index folder from `session-analyzer`. |
| `harnesses.<id>.enabled` | boolean | `true` | Enables or disables reading archived sessions for one harness (`claude-code`, `pi`, `copilot`, `codex`, `opencode`). |
| `issue_providers` | array of objects | `[]` | Optional issue and worklog provider entries. Leave empty for free-text topic reports. |
| `jira.expand` | boolean | `false` | When `true`, Jira-shaped keywords are expanded to subtasks automatically (like `--jira`). `--no-jira` overrides it. |
| `classifier_rules` | array of objects | `[]` | Optional private activity classification rules (`{"label": "...", "pattern": "..."}`). |
| `defaults.density_threshold` | number | `0.03` | Minimum overall keyword match density for keeping a session. |
| `defaults.user_density_threshold` | number | `0.2` | Minimum user-prompt keyword match density for keeping a session. |
| `defaults.human_cutoff_min` | integer | `10` | Gap cutoff in minutes used for estimated hands-on human time (same as `--human-cutoff`). |
| `logging.enabled` | boolean | `false` | Appends internal command log lines to `topic-time.log`. |
| `logging.path` | path string | `<data home>/topic-time/logs` | Directory for internal logs when logging is enabled. |

`init` writes the built-in defaults to `config.json` and creates `<data home>/topic-time` with mode `0700`. `--force` overwrites an existing config.

## Worked example

Synthetic values enabling Jira expansion by default, disabling `pi`, and tuning the human cutoff:

```json
{
  "harnesses": {
    "claude-code": { "enabled": true },
    "pi": { "enabled": false },
    "copilot": { "enabled": true },
    "codex": { "enabled": true },
    "opencode": { "enabled": true }
  },
  "issue_providers": [],
  "jira": {
    "expand": true
  },
  "classifier_rules": [
    { "label": "Review", "pattern": "review|approval" }
  ],
  "defaults": {
    "density_threshold": 0.03,
    "user_density_threshold": 0.2,
    "human_cutoff_min": 5
  },
  "logging": {
    "enabled": false
  }
}
```

## Environment

`AI_DEV_TOOLS_CONFIG_HOME` and `AI_DEV_TOOLS_DATA_HOME` move the config and data homes. `--config PATH` reads another config file and `--archive-root PATH` overrides the archive mirror for one command. `JIRA_BASE_URL`, `JIRA_EMAIL`, `JIRA_API_TOKEN`, and optional `TEMPO_API_TOKEN` supply Jira/Tempo credentials.
