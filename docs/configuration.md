# Configuration

Plugin settings and runtime state live outside the checkout on Linux and macOS. Most configurable plugins use `<config home>/<plugin>/config.json`. Their code supplies defaults for omitted keys, and their skill's `references/configuration.md` documents the settings with a synthetic worked example. See the Configuration section of [Tool development](tool-development.md) for the plugin contract.

- Config home: `$AI_DEV_TOOLS_CONFIG_HOME`, else `$XDG_CONFIG_HOME/ai-dev-tools`, else `~/.config/ai-dev-tools`.
- Data home: `$AI_DEV_TOOLS_DATA_HOME`, else `$XDG_DATA_HOME/ai-dev-tools`, else `~/.local/share/ai-dev-tools`.

```text
<config home>/
  <tool>/config.json                 # real local config
  session-analyzer/profiles/default.json, projects.json   # optional
  drive-backup/recovery/             # optional, uploaded unencrypted
<data home>/
  aiusage/                           # aiusage.db, report/, cache/litellm_pricing.json and
                                     #   cache/litellm_pricing.last_error.json (no built-in prices)
  session-archive/                   # archive mirror (hosts/), report/, .lastsync
  session-analyzer/                  # sessions.db, report/
  topic-time/                        # report/, logs/
  gitlab-report/                     # archived plugin, same layout
  github-report/                     # cache/, reports/, .lastsync
  drive-backup/                      # password, recovery-settings/, failures, temporary sqlite-exports/
  t3-watchdog/                       # watchdog-state.json, watchdog.lock, logs/
  <tool>/logs/                       # optional logs, off by default
```

## First run

AI Usage, Session Archive, Session Analyzer, Topic Time and GitHub Report run with built-in defaults when the default JSON file is absent. Use `paths` to see the resolved locations and `doctor` to check prerequisites. Use `init` when you want an editable config file. For these five tools, a missing file explicitly selected with `--config PATH` is an error for reports, sync, and diagnostics that require reading it. `init` can create a file at its supported target. GitHub Report also lets `paths` show locations for a prospective config file.

Skill Guard and Drive Backup prompt for setup because they need user configuration. With your consent, the agent reads the plugin's configuration reference, runs `init`, edits the config with your answers, and runs `doctor`. Skill Guard needs user rules to do work. Drive Backup needs a Google Drive connection in rclone and a list of files. Its timer reads only `~/.config/ai-dev-tools/drive-backup/config.json`, because systemd does not see the shell's variables.

`init --force` replaces an existing config on tools that support the flag. Session Analyzer also resets `profiles/default.json` with that flag.

## Paths and cooperating tools

The tools ignore relative values of `AI_DEV_TOOLS_CONFIG_HOME`, `AI_DEV_TOOLS_DATA_HOME`, `XDG_CONFIG_HOME` or `XDG_DATA_HOME`, as the XDG spec requires for its variables, because a relative home would move with the current directory. Only the two `AI_DEV_TOOLS_*` home overrides expand `~` or `~/` for the current user. XDG homes must be absolute. With a relative `HOME`, tilde overrides are ignored and the tools require absolute storage overrides or XDG homes. Spaces are part of the path, so a space before the leading slash makes an override relative and a trailing space is preserved.

Where supported, pass `--config PATH` for tests or alternate profiles. A different config alone does not isolate state. Set both home overrides for a separate trial and use those same roots for cooperating tools. Relative path values inside a config resolve against the config file's folder. A relative `--archive-root` on the command line resolves against the current directory. Tools that write refuse `--output`, `--db`, `--archive-root`, session-archive's `sinks[].path`, and GitHub Report config and `paths` values that resolve inside the repo checkout. topic-time only reads the archive and does not check it. These checks apply when a tool runs from the clone, the folder holding `.claude-plugin/marketplace.json`. A copy in a harness's plugin cache has no checkout beside it to protect.

| Plugin | Configuration and first useful run | State and dependencies |
| --- | --- | --- |
| `aiusage` | Read local session stores and use optional JSON for alternate stores, SSH sources, or pricing settings. | Writes `aiusage.db`, reports and the pricing cache. |
| `session-archive` | Sync local session stores. JSON can add SSH sources. | Writes the archive mirror under `hosts/`, reports and sync metadata. `prune --delete` removes archived local originals. |
| `session-analyzer` | Sync from a populated archive. Optional `projects.json` and `profiles/default.json` sit beside its config. | Writes `sessions.db` and reports. Joins costs from AI Usage when available. |
| `topic-time` | Read a populated archive. Jira and Tempo settings are optional. | Writes reports and can read Session Analyzer data and the AI Usage pricing cache. |
| `github-report` | Authenticate `gh`. JSON can customize provider and report settings. Use `--user LOGIN` to select another user. | Writes host- and configuration-scoped caches, reports and sync metadata. |
| `skill-guard` | Configure user rules. Optional `.claude/skill-guards.json` can replace same-name rules. Enforcement is restricted to the user tier. | Claude Code, Copilot CLI and Codex record per-session events and state in client plugin data, with the normal data home as fallback. |
| `drive-backup` | List files in `config.json`, connect Google Drive in rclone and run `schedule`. A session hook offers to install or update the timer with consent. | Uploads the listed files with restic and rclone. Keeps the backup password and cleaned copies of settings in its data directory, and three units in `~/.config/systemd/user/`. |
| `ccc` | The session hook offers to install or update `~/.local/bin/ccc` with consent. `ccc --default-harness NAME` saves which client plain `ccc` opens in `config.json`. The launcher uses that client's own configuration. | Resumes from client history, including `COPILOT_HOME` and `CODEX_HOME` when set. |
| `agent-defaults` | No plugin setup file. `git config agentDefaults.cleanWorktrees true` turns on the daily worktree cleanup. `install` adds the rules to the user-level instructions of the clients you name. Claude Code keeps the optional `deny_permission_prompts` and `keep_warm` in its own settings. | Writes those instruction files (including Antigravity's `config/AGENTS.md`). `agent-setup install` also writes external skills to `~/.agents/skills` and `~/.claude/skills`, Antigravity `config/skills.json` and `config/agents/`, and OpenSpec to the data home and `~/.local/bin`. |
| `devtools-kit` | No plugin configuration. A repository's settings are in its own `devtools/`. | Writes into the repository you name. The copied commands keep logs in `~/.local/state/devtools/`. |
| `review` | No plugin setup file. Remote reviews need the appropriate authenticated provider CLI. | Reads Git and provider data. Reports go to `~/.local/share/ai-dev-tools/review/` whatever the data home is, or to the folder you name. |
| `worker` | No setup file. | Stores nothing. Its check reads recent subagent sessions, and its evals write to `worker/evals/results/`. |
| `report` | The `html-report/` plugin accepts an optional `<config home>/report/palette.css`. | Writes standalone files to the chosen destination. |
| `t3-watchdog` | Runs from local-only defaults inside T3 Code (`detect` checks non-secret env var names). JSON can add Linux SSH peers, Driver provider/model pairs, `capacity_command`, and `notifier_command`. | Writes `watchdog-state.json`, `watchdog.lock`, and optional logs under `<data home>/t3-watchdog/`. Never reads `T3_ACP_MCP_AUTHORIZATION`. |

By default, Session Analyzer and Topic Time read the mirror at `<data home>/session-archive`. AI Usage reads it too, at the path in Session Archive's `sinks` if one is set. Session Analyzer joins costs from `<data home>/aiusage/aiusage.db`. Topic Time can read analyzer data under `<data home>/session-analyzer` and pricing from `<data home>/aiusage/cache/litellm_pricing.json`. If you move a mirror or database independently, update the tools that read it. Changing a home override does not move your existing data.

Session Analyzer supports optional `harnesses.<id>.enabled` controls for `claude-code`, `pi`, `codex`, `copilot`, and `opencode`. By default all built-in adapters are enabled. Unknown IDs and non-boolean flags are configuration errors.

Keep credentials in provider CLI authentication or environment variables. Where a setting needs a secret from the environment, configure its variable name.
