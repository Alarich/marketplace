---
name: github-report
description: Generate local GitHub productivity and quality reports for the login gh is signed in as. Use when the user asks for their GitHub output, productivity, pull request/commit/review counts, current-vs-previous comparisons, or quality-panel signals.
---

# github-report

Use `github-report` for deterministic GitHub productivity reports. It needs the `gh` CLI, signed in, and reports on the login `gh` is signed in as, on `gh`'s default host. Real local configuration lives in `config.json` in the plugin's config folder (by default `~/.config/ai-dev-tools/github-report/config.json`). Generated cache and report state lives in the plugin's data folder (by default `~/.local/share/ai-dev-tools/github-report/`). `github-report paths` prints both.

## Running the tool

`github-report` in the commands below means the executable `${CLAUDE_PLUGIN_ROOT}/bin/github-report`. If that variable appears unexpanded, the plugin root is the folder two levels above this skill's real folder, after resolving symlinks such as `.agents/skills/<name>` (`<plugin root>/skills/github-report/`). Use the full path unless `command -v github-report` already finds it.

## Setup and configuration

The first report works from defaults after `gh auth login`. Create the optional file with `github-report init` only when the user wants to customize the report. With their consent, use [references/configuration.md](references/configuration.md) to collect and save their settings, then run `github-report doctor`. The usual config path is `~/.config/ai-dev-tools/github-report/config.json`. Use `github-report paths` to resolve overrides.

## Readiness check

Before running a live report, run:

```sh
github-report doctor
```

It prints the login and host reports will use, the config path and the keys changed from defaults. If it fails, tell the user the next step it names: correcting the config path when an explicit override is missing, installing `gh` when it is not found, or `gh auth login` when it is not signed in. Then run `github-report doctor` again.

## Common commands

```sh
github-report paths
github-report report --days 7
github-report report --days 30 --quality
github-report report --days 30 --no-filter
github-report report --user example-login --days 30
github-report sync --days 30 --no-cache
```

Without `--user` the tool reports on the signed-in login; `--user` names another GitHub login on the same host. Reports apply path filtering by default for the filtered LOC rows and columns. Pass `--no-filter` for raw-only line counts or `--exclude-paths GLOBS` to override the default exclude globs.

## Reporting rules

- Reproduce the Markdown tables from stdout verbatim.
- Add at most a short interpretation after the tables, and only when it adds something.
- Mention saved output only when `--output` was used.
- Treat warnings about stale or failed sync, or skipped repositories, as coverage caveats.
- Commit counts cover each repository's default branch only; say so when it matters.
- Do not invent private config values or missing provider data.

## Privacy reminders

Keep real people, organizations, repositories, commit exclusions, generated reports, provider details, and credentials in the plugin's config and data folders only, never in a repository.
