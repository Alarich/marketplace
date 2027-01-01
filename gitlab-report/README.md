# gitlab-report

gitlab-report builds local GitLab productivity and review-quality reports for the user `glab` is signed in as. It is archived: it still works, but it is no longer developed and is installed only when you ask for it.

## Why

You get one view of your GitLab output and review quality, without dashboards or queries.

## How it works

- It pulls merge requests, commits and reviews through the `glab` CLI, which must be installed and signed in. It reports on the user `glab api user` returns, on the host `glab` uses by default. There is no host or team setting.
- It caches them under `~/.local/share/ai-dev-tools/gitlab-report/` and prints a Markdown report that compares this period with the last one.
- Config is read from `~/.config/ai-dev-tools/gitlab-report/config.json`.
- After `glab auth login`, run `gitlab-report doctor` and `gitlab-report report --days 7`. The skill runs these commands for you. Use `init` to customize defaults.

## Install

Use Python 3.12 or newer as `python3`.

Claude Code

```text
/plugin marketplace add https://github.com/alarich/marketplace
/plugin install gitlab-report@ai-dev-tools
```

GitHub Copilot CLI

```sh
copilot plugin marketplace add https://github.com/alarich/marketplace
copilot plugin install gitlab-report@ai-dev-tools
```

Codex

```sh
codex plugin marketplace add https://github.com/alarich/marketplace
codex plugin add gitlab-report@ai-dev-tools
```

Register the marketplace once per client. Start a new session after installation.

## Usage

`gitlab-report` below means the executable `<plugin root>/bin/gitlab-report`. The plugin root is `~/.claude/plugins/cache/ai-dev-tools/gitlab-report/<version>/` in Claude Code, `~/.copilot/installed-plugins/ai-dev-tools/gitlab-report/` in Copilot CLI and `~/.codex/plugins/cache/ai-dev-tools/gitlab-report/<version>/` in Codex.

```sh
gitlab-report init
gitlab-report doctor
gitlab-report paths
gitlab-report report --days 30
```

- `init [--force]` writes `config.json` from the built-in defaults and creates the data folder (mode 0700) with `cache/`, `reports/` and `logs/`. An existing config is kept and its paths are initialized unless `--force` is passed.
- `paths [--config PATH]` prints the resolved config, data, cache, reports, logs, last-sync, provider command and state namespace.
- `doctor [--config PATH]` prints the config path and the keys changed from defaults, checks config shape and writable local folders, that `glab` is installed, and that it is signed in. It prints the user and host reports will use, or says to run `glab auth login`.
- `sync [--user LOGIN] [--days N] [--quality] [--no-filter] [--exclude-paths GLOBS]` warms the local caches. `--user` reports on another GitLab username on the same host instead of the signed-in user. `--days` accepts 1 to 183, because sync also prepares a prior comparison window. Recent days and days cached unfinished are fetched again. Commit queries use the profile email when published and fall back to the profile name. Add other Git author emails or names through `commit_authors` in the config. Forced sync (`--no-cache`) refreshes the profile, projects, event and commit history, and incomplete diffs. A push also refreshes that project's older days.
- `report [--user LOGIN] [--days N] [--quality] [--no-filter] [--exclude-paths GLOBS] [--exclude-threshold N] [--output [PATH]]` prints Markdown to stdout. It syncs first when local JSON is missing, stale, or was built with a different path-filter state. If sync fails but local JSON exists, it renders that with a warning. If sync fails and there is no local JSON, it exits non-zero. Without `--user` it uses the signed-in login. If glab is unreachable, it can reuse the last verified default login for the same provider scope and render existing reports. `--output` without a path writes a copy under `reports/<state-namespace>/` in the data folder. Explicit paths inside the repo checkout are refused, so reports do not end up public by accident.

GitLab limits requests per minute (100 on the free plan). Dates are fetched as ranges and details in batches. A sync that reaches the limit waits a minute and continues, for up to 30 minutes in all. One that stops early keeps its cache. Cache and report files are replaced atomically.

Current-window syncs filter paths by default for the filtered LOC rows. `--no-filter` gives raw stats only. `--exclude-paths GLOBS` replaces the comma-separated glob set. `--exclude-threshold N` counts commits at or below `N` changed lines unfiltered, without fetching their diffs when GitLab lists their size. Prior-window data stays raw. Raw totals retain aggregate commit stats when GitLab omits patch lines. Filtered totals use available patches. The report flags omitted patches and raw totals estimated from patches when commit statistics are unavailable.

Reports show UTC windows, deltas, project totals and daily lines. Authored MRs count by merge time even without recent user events. Reviews combine recorded activity and dated notes. Coverage depends on reviewer and approver filters and MR IDs in the user's events. Reviews on other MRs can be missed. See the [GitLab Events API](https://docs.gitlab.com/api/events/) and [GitLab Merge Requests API](https://docs.gitlab.com/api/merge_requests/). `--quality` adds a panel with revert, self-merge, cycle-time, independent-review, human-discussion, churn, survival, rework, stale-MR and ticket-linkage rows. Quality discussion notes are refreshed after 24 hours or on a forced sync.

## Configuration

All settings live in `~/.config/ai-dev-tools/gitlab-report/config.json`, and every key has a built-in default, so a working setup needs no edits: the user and host come from the signed-in `glab`. The full key list, the questions to ask at setup and a worked example are in [skills/gitlab-report/references/configuration.md](skills/gitlab-report/references/configuration.md); agents edit the file from that reference.

`AI_DEV_TOOLS_CONFIG_HOME` and `AI_DEV_TOOLS_DATA_HOME` replace the `ai-dev-tools` folders. Otherwise `XDG_CONFIG_HOME` and `XDG_DATA_HOME` are honored. Unknown keys are ignored with a one-line warning. A `--config` file or `paths` value inside the repo checkout is refused. Credentials stay with `glab auth login`. Do not put tokens in config.

## Data

All files stay local:

```text
~/.config/ai-dev-tools/gitlab-report/config.json
~/.local/share/ai-dev-tools/gitlab-report/cache/
~/.local/share/ai-dev-tools/gitlab-report/reports/
~/.local/share/ai-dev-tools/gitlab-report/.lastsync
~/.local/share/ai-dev-tools/gitlab-report/logs/
```

Keep real GitLab hosts, people names, project names, ticket prefixes, commit SHAs, generated reports and credentials out of public files.

## Limits

The provider is the host selected by `glab`. Cache and freshness follow the host the provider reports. Settings edits keep the cache. Offline reports use the last observed host unless `GITLAB_HOST` selects another. Each sync window covers up to 183 days, with an additional prior window for comparison. Path-filtered line counts apply to the current window.

## Development

Run `devtools/validate --plugin gitlab-report` from the marketplace root. `tests/gitlab-report/test_gitlab_report_flow.py` and `devtools/validate.d/65-smoke-gitlab-report` run against `tests/fixtures/gitlab-report/fake-glab`. `GITLAB_REPORT_TODAY=YYYY-MM-DD` pins today's date for those tests only.
