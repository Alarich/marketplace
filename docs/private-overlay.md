# Private overlay

Keep personal settings and runtime data in the config and data homes described in [Configuration](configuration.md). The paths below show a possible layout using the default homes. Each plugin creates only the files and directories it uses.

```text
~/.config/ai-dev-tools/
  aiusage/config.json
  session-archive/config.json
  session-analyzer/config.json
  session-analyzer/profiles/default.json
  session-analyzer/projects.json
  topic-time/config.json
  github-report/config.json
  gitlab-report/config.json
  mission-keeper/config.json
  skill-guard/config.json
  drive-backup/config.json
  drive-backup/recovery/   # uploaded to Google Drive without encryption
  wrangler/config.json
  report/palette.css
~/.local/share/ai-dev-tools/
  aiusage/             # database, pricing cache and reports
  session-archive/     # raw session mirror, reports and sync metadata
  session-analyzer/    # metadata database and reports
  topic-time/          # reports, search prefilter
  github-report/       # cache, reports and sync metadata
  gitlab-report/       # cache, reports and sync metadata
  mission-keeper/      # raw extracts, model outputs and session state
  drive-backup/        # backup password and cleaned copies of settings
  skill-guard/         # session events and state when client plugin data is unavailable
```

AI Usage, Session Archive, Session Analyzer, Topic Time, GitHub Report and GitLab Report can leave their JSON files absent and run on defaults. A missing file explicitly chosen with `--config PATH` is an error when running a report or sync. Mission Keeper and Skill Guard use their user configuration to enable checks. Drive Backup does nothing without its own. Wrangler settings and the report palette are optional. Some tools can write optional logs under their data directories.

Claude Code and Copilot CLI can store Skill Guard session events and Tab Status terminal state under client-managed plugin data. Skill Guard uses the marketplace data home as a fallback. Tab Status requires a recognized client plugin data directory for persistence. The ccc launcher can live in `~/.local/bin` and uses client-managed history. Review has no managed database, and Report writes to a destination you choose.

Keep real hosts, SSH aliases, project names, provider account names, worklog rules, classifier patterns, generated reports, databases and archives out of Git. Session and checker data can contain private text, including tool commands, prompts and plan excerpts. Normal Mission Keeper checks send selected excerpts to the configured model provider. Use CLI authentication or environment variables for secrets. Use synthetic values in tracked examples and fixtures, including any project rules published with a repository.

The checkout can hold a private audit list at the ignored path `.private/public-audit-forbidden.json`. Set `PUBLIC_AUDIT_FORBIDDEN_CONFIG` to use an alternate private file.
