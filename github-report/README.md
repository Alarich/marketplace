# github-report

github-report builds local GitHub productivity and review-quality reports for the login `gh` is signed in as.

## Why

It gives one view of your GitHub output and review quality.

## How it works

- It pulls pull requests, commits and reviews through `gh api`. The `gh` CLI must be installed and signed in with `gh auth login`. It reports on the login `gh api user` returns, on the host `gh` uses by default (`GH_HOST` when set). There is no host or team setting.
- It caches them under its data folder and prints a Markdown report that compares this period with the last one.
- Config is read from `~/.config/ai-dev-tools/github-report/config.json`. Cache and report state go under `~/.local/share/ai-dev-tools/github-report/`.
- After `gh auth login`, run `github-report doctor` and `github-report report --days 7`. The skill runs these commands for you. Use `init` to customize defaults.

## Install

Use Python 3.12 or newer as `python3`.

Claude Code

```text
/plugin marketplace add https://github.com/alarich/marketplace
/plugin install github-report@ai-dev-tools
```

GitHub Copilot CLI

```sh
copilot plugin marketplace add https://github.com/alarich/marketplace
copilot plugin install github-report@ai-dev-tools
```

Codex

```sh
codex plugin marketplace add https://github.com/alarich/marketplace
codex plugin add github-report@ai-dev-tools
```

Register the marketplace once per client. Start a new session after installation.

## Usage

`github-report` below means the executable `<plugin root>/bin/github-report`. The plugin root is `~/.claude/plugins/cache/ai-dev-tools/github-report/<version>/` in Claude Code, `~/.copilot/installed-plugins/ai-dev-tools/github-report/` in Copilot CLI and `~/.codex/plugins/cache/ai-dev-tools/github-report/<version>/` in Codex.

```sh
github-report init
github-report doctor
github-report paths
github-report report --days 30
```

- `init [--force]` writes `config.json` from the built-in defaults and creates the data folder (mode 0700) with `cache/`, `reports/` and `logs/`. Existing config is kept unless `--force` is passed.
- `paths [--config PATH]` prints the resolved config, data, cache, reports, logs, last-sync, provider command and state namespace.
- `doctor [--config PATH]` prints the config path and the keys changed from defaults, checks config shape and writable local folders, that `gh` is installed, and that it is signed in. It prints the login and host reports will use, or says to run `gh auth login`.
- `sync [--user LOGIN] [--days N] [--quality] [--no-filter] [--exclude-paths GLOBS]` warms the local caches. `--user` reports on another GitHub login on the same host instead of the signed-in one. `--days` accepts 1 to 183, because sync also prepares a prior comparison window.
- `report [--user LOGIN] [--days N] [--quality] [--no-filter] [--exclude-paths GLOBS] [--exclude-threshold N] [--output [PATH]]` prints Markdown to stdout. It syncs first when local JSON is missing, stale, or was built with a different path-filter state. If sync fails but matching local reports exist, it renders those with a warning, including reports already marked partial. If sync fails and there is no local JSON, it exits non-zero. Without `--user` it uses the signed-in login. Caches follow the host selected by gh. If gh is unreachable, a report can reuse the last verified host for the invocation directory and the saved login for that host. Set `GH_HOST` to select a host explicitly. `--output` without a path writes a copy under `reports/<state-namespace>/` in the data folder. Explicit paths inside the repo checkout are refused, so reports do not end up public by accident, and so is the active config file.

Cache and report files are replaced atomically. Each rebuild searches GitHub again and refreshes discussion counts for quality reports. Short search responses and unavailable repositories, PRs or discussion data produce marked partial reports and are retried on the next sync. Each sync pins the current and comparison windows to its UTC start date. The revert rate covers PRs in repositories whose default branches were scanned.

Current-window syncs filter paths by default for the filtered LOC rows. `--no-filter` gives raw stats only. `--exclude-paths GLOBS` replaces the comma-separated glob set. Raw reports and the prior window use aggregate commit totals without fetching later file pages.

A report has current-window metrics, previous-window metrics, the deltas between them, a per-repository breakdown and a daily lines-of-code chart. `--quality` adds a panel with revert, self-merge, cycle-time, independent-review, human-discussion, churn, survival, stale-PR and ticket-linkage rows.

The numbers are a local productivity signal, not a performance review by themselves. Read them with project context, holidays, support load and review duties in mind.

How repositories are found, rate limits, and what counts as a review, approval or revert: [docs/github-semantics.md](docs/github-semantics.md).

## Configuration

All settings live in `~/.config/ai-dev-tools/github-report/config.json`, and every key has a built-in default, so a working setup needs no edits: the user and host come from the signed-in `gh`. The full key list, the questions to ask at setup and a worked example are in [skills/github-report/references/configuration.md](skills/github-report/references/configuration.md); agents edit the file from that reference.

`AI_DEV_TOOLS_CONFIG_HOME` and `AI_DEV_TOOLS_DATA_HOME` replace the `ai-dev-tools` folders. Otherwise `XDG_CONFIG_HOME` and `XDG_DATA_HOME` are honored. Unknown keys are ignored with a one-line warning. A `--config` file or `paths` value inside the repo checkout is refused. Credentials stay with `gh auth login`. Do not put tokens in config.

## Data

All files stay local:

```text
~/.config/ai-dev-tools/github-report/config.json
~/.local/share/ai-dev-tools/github-report/cache/
~/.local/share/ai-dev-tools/github-report/reports/
~/.local/share/ai-dev-tools/github-report/.lastsync
~/.local/share/ai-dev-tools/github-report/logs/
```

Cache filenames contain repository names, so `doctor`, `sync` and `report` keep the default data folder private to your account (mode 0700). Folders you set under `paths` keep their mode; only the state folders created inside them are made private.

Keep real GitHub hosts, organizations, people, repository names, ticket prefixes, commit SHAs, generated reports and credentials out of public files.

## Limits

It counts commits on each repository's default branch only, by committer date, so unmerged branch work is missing and there is no rebase or amend rework row. Filtered LOC reads up to GitHub's 3,000-file limit per commit. Plain conversation comments do not count as reviews. Search allows 30 calls a minute, so busy accounts sync slower. The full list is in [docs/github-semantics.md](docs/github-semantics.md#limits-of-the-github-api).

## Development

Run `devtools/validate --plugin github-report` from the marketplace root. `tests/github-report/test_github_report_flow.py` and `devtools/validate.d/66-smoke-github-report` run against `tests/fixtures/github-report/fake-gh`. `GITHUB_REPORT_TODAY=YYYY-MM-DD` pins today's date for those tests only.
