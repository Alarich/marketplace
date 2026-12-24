# gitlab-report configuration

All configuration lives in one file, `<config home>/gitlab-report/config.json`. The config home is `$AI_DEV_TOOLS_CONFIG_HOME`, else `$XDG_CONFIG_HOME/ai-dev-tools`, else `~/.config/ai-dev-tools`. `gitlab-report paths` prints the resolved path. With no default file, report, sync and doctor use built-in defaults. An explicit `--config` on those commands must point to an existing file.

Every key has a built-in default, so the file only needs the keys you change; `{}` is a valid config. Unknown keys are ignored with a one-line warning. The agent reads and edits this file itself: run `gitlab-report init` to create it, edit it with the user's answers, then run `gitlab-report doctor`, which prints the config path and the keys that differ from the defaults.

The user and host are not configured: reports cover the user `glab` is signed in as, on `glab`'s default host. Sign-in stays with `glab auth login`; never put tokens in the config. To report on another username on the same host, pass `--user LOGIN` on the command line.

## Ask at setup

Nothing is required. `init` plus a signed-in `glab` gives a working setup. Ask only:

- Alternate Git author emails or names to include for their GitLab username, if any (`commit_authors`).
- Whether they use `--quality` reports. If so, ask for review bot usernames to leave out (`quality.review_bot_usernames`), their ticket key format if it is not `ABC-123` (`quality.ticket_regex`), and how release merge requests are titled or branched (`quality.release_title_patterns`, `quality.release_branch_prefixes`).
- Whether `glab` is installed somewhere other than on `PATH` (`provider.command`).

## Keys

| Key | Type | Default | What it does and when to change it |
| --- | --- | --- | --- |
| `provider.command` | string | `"glab"` | Command used for GitLab access. A path or a command with arguments; `~` expands. Change when `glab` is not on `PATH` or a wrapper is needed. |
| `commit_authors` | object mapping GitLab usernames to arrays of strings | `{}` | Additional Git author emails or names to pass to GitLab’s commit author filter for each username. GitLab also returns partial matches, so commits whose email only contains the given one, or whose name only contains it inside a longer word, are skipped with a note. To match several addresses, end an entry with `@` (`ann@`) or start it with one (`@example.com`). Results are deduplicated by commit ID. |
| `provider.timeout_sec` | positive integer | `30` | Timeout for each `glab` call. Raise it for slow hosts. |
| `quality.review_bot_usernames` | string array | `[]` | Bot usernames left out of the human-review and human-discussion metrics. Add review bots used on the user's projects. |
| `quality.excluded_commits` | object, SHA prefix (7–40 hex) → reason string | `{}` | Commits whose line counts are suppressed (generated code, vendored imports, outliers). The commit still counts. |
| `quality.ticket_regex` | regex string | `"\\b[A-Z]{2,}-\\d+\\b"` | Pattern for commit-to-ticket linkage metrics. Change when ticket keys use another shape. |
| `quality.release_title_patterns` | regex string array | `[]` | Merge request titles matching any pattern are left out as release MRs. |
| `quality.release_branch_prefixes` | string array | `[]` | Merge requests whose source branch starts with any prefix are left out as release MRs. |
| `paths.data_dir` | path string | `<data home>/gitlab-report` | Root for cache, reports, logs and `.lastsync`. The data home is `$AI_DEV_TOOLS_DATA_HOME`, else `$XDG_DATA_HOME/ai-dev-tools`, else `~/.local/share/ai-dev-tools`. |
| `paths.cache_dir` | path string | `<data_dir>/cache` | Provider response cache. |
| `paths.reports_dir` | path string | `<data_dir>/reports` | Where `--output` saves reports. |
| `paths.log_dir` | path string | `<data_dir>/logs` | Log folder when logging is on. |
| `paths.lastsync_path` | path string | `<data_dir>/.lastsync` | Sync freshness ledger. |
| `logging.enabled` | boolean | `false` | Appends one line per `sync` or `report` run to `gitlab-report.log`. |

Relative paths resolve against the config file's folder. Paths, and the config file itself, inside the plugin's source checkout are refused so private data cannot be committed.

`init` writes the `provider`, `quality`, `commit_authors` and `logging` defaults (leaving `paths` out, so it follows the data home) and creates the data folder with mode 0700. `--force` overwrites an existing config.

## Worked example

Synthetic values for a user whose `glab` lives outside `PATH`, who uses quality reports and wants logging on:

```json
{
  "commit_authors": {
    "example.user1": ["alias@example.invalid"]
  },
  "provider": {
    "command": "~/tools/glab",
    "timeout_sec": 60
  },
  "quality": {
    "review_bot_usernames": ["example-review-bot"],
    "excluded_commits": {
      "0123abcd": "generated client"
    },
    "ticket_regex": "\\b(PROJ|OPS)-\\d+\\b",
    "release_title_patterns": ["^Release ", "^Bump version"],
    "release_branch_prefixes": ["release/", "hotfix/"]
  },
  "logging": {
    "enabled": true
  }
}
```

## Environment

`AI_DEV_TOOLS_CONFIG_HOME` and `AI_DEV_TOOLS_DATA_HOME` move the config and data homes. `--config PATH` reads another config file for one command. `GITLAB_REPORT_TODAY=YYYY-MM-DD` pins today's date, for tests only.
