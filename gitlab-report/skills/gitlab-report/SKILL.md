---
name: gitlab-report
description: Generate local GitLab productivity and quality reports for the user glab is signed in as. Use when the user asks for their GitLab output, productivity, MR/commit/review counts, current-vs-previous comparisons, or quality-panel signals.
---

# gitlab-report

Use `gitlab-report` for deterministic GitLab productivity reports. It needs the `glab` CLI, signed in, and reports on the user `glab` is signed in as, on `glab`'s default host. Real local configuration lives in `config.json` in the plugin's config folder (by default `~/.config/ai-dev-tools/gitlab-report/config.json`). Generated cache and report state lives in the plugin's data folder (by default `~/.local/share/ai-dev-tools/gitlab-report/`). `gitlab-report paths` prints both.

## Running the tool

`gitlab-report` in the commands below means the executable `${CLAUDE_PLUGIN_ROOT}/bin/gitlab-report`. If that variable appears unexpanded, the plugin root is the folder two levels above this skill's real folder, after resolving symlinks such as `.agents/skills/<name>` (`<plugin root>/skills/gitlab-report/`). Use the full path unless `command -v gitlab-report` already finds it.

## Setup and configuration

The first report works from defaults after `glab auth login`. Create the optional file with `gitlab-report init` only when the user wants to customize the report. With their consent, use [references/configuration.md](references/configuration.md) to collect and save their settings, then run `gitlab-report doctor`. The usual config path is `~/.config/ai-dev-tools/gitlab-report/config.json`. Use `gitlab-report paths` to resolve overrides.

## Readiness check

Before running a live report, run:

```sh
gitlab-report doctor
```

It prints the user and host reports will use, the config path and the keys changed from defaults. If it fails, tell the user the next step it names: correcting the config path when an explicit override is missing, installing `glab` when it is not found, or `glab auth login` when it is not signed in. Then run `gitlab-report doctor` again.

## Common commands

```sh
gitlab-report paths
gitlab-report report --days 7
gitlab-report report --days 30 --quality
gitlab-report report --days 30 --no-filter
gitlab-report report --user example-user --days 30
gitlab-report sync --days 30 --no-cache
```

Without `--user` the tool reports on the signed-in user; `--user` names another GitLab username on the same host. Reports apply path filtering by default for the filtered LOC rows and columns. Pass `--no-filter` for raw-only line counts or `--exclude-paths GLOBS` to override the default exclude globs.

## Reporting rules

- Reproduce the Markdown tables from stdout verbatim.
- Add at most a short interpretation after the tables, and only when it adds something.
- Mention saved output only when `--output` was used.
- Treat warnings about stale or failed sync as coverage caveats.
- Do not invent private config values or missing provider data.

## Privacy reminders

Keep real people, projects, commit exclusions, generated reports, provider details, and credentials in the plugin's config and data folders only, never in a repository.
