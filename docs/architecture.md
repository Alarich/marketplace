# Architecture notes

The tools in this repo are mostly standalone stdlib programs. Keep the public commands few while future refactors split large implementation files behind those stable CLIs.

## Commands

- Root `devtools/` is for repository/development tooling only (`validate`, `build`, `smoke`, `pi-pii-review`); each command runs the numbered items in its `devtools/<command>.d/`, with shared helpers in `devtools/lib/`.
- Each public tool is a plugin folder and exposes one primary executable at `<plugin root>/bin/<tool>`; in a clone the plugin root is `<clone>/<tool>/`.
- Additional behavior should be a subcommand of that executable unless the tool README documents why a second executable is necessary.

Current primary executables (paths relative to the clone):

| Tool | Executable |
| --- | --- |
| aiusage | `aiusage/bin/aiusage` |
| session-archive | `session-archive/bin/session-archive` |
| session-analyzer | `session-analyzer/bin/session-analyzer` |
| topic-time | `topic-time/bin/topic-time` |
| github-report | `github-report/bin/github-report` |
| gitlab-report (archived) | `gitlab-report/bin/gitlab-report` |
| agent-defaults | `agent-defaults/bin/agent-defaults`, `agent-defaults/bin/clean-worktrees` |
| devtools-kit | `devtools-kit/bin/devtools-kit` |
| ccc | `ccc/bin/ccc` |
| skill-guard | `skill-guard/bin/skill-guard` |
| drive-backup | `drive-backup/bin/drive-backup` |

## Future module boundaries

These are target boundaries for future cleanup, not a requirement to split all files immediately.

### aiusage

- `config`: config loading, path resolution, host/tool definitions.
- `db`: SQLite schema, migrations, upserts, query helpers.
- `pricing`: the fetched LiteLLM price list and its cache (no built-in prices; unknown costs show as `?`), model aliases/overrides.
- `shape`: aggregate usage-shape counters and efficiency driver classification.
- `sync`: local/SSH reader orchestration and ingest logging.
- `report`: report/trend queries and rendering.
- `lib/archive_source.py`: which session-archive files a sync reads, matching their requests with the live logs, and comparing them with stored rows. It lists the mirror itself, since the shared layout helper checks every path several times and would slow each sync.
- `readers/`: standalone remote-stream reader scripts.

### session-archive

- `config`: source/sink config, built-in harness definitions, and path validation.
- `harnesses`: Claude Code/Pi/Codex/Copilot source enumeration, the folders beside each root (`HARNESS_PARTS`), and OpenCode, Copilot and Antigravity SQLite snapshot semantics.
- `local`: local session enumeration and mirror writes.
- `remote`: SSH probes, remote JSONL enumeration, and safe remote snapshot transfer.
- `sync`: sync-leg orchestration, harness-scoped metadata, and safety caps.
- `report`: offline mirror reporting by host/harness.
- `prune`: deletion of local originals proven identical to their archived copy.

### session-analyzer

- `config`: config/profile/project path handling.
- `db`: SQLite schema and migrations.
- `sync`: archive indexing and aggregate metric extraction.
- `report`: summary rendering.
- `command_stats`: command names, outcomes, refusal reasons and the `commands` report.
- `cache_stats`: context that Claude Code sent again after losing its prompt cache, and the `cache` report.
- `failure_stats`: worst cases, arguments that keep failing, reactions to failures, failed model requests and the `failures` report.
- `rule_stats`: working rules that a log can prove and the `rules` report.
- `context_stats`: result sizes, repeated reads, compactions and the `context` report.
- `forensics`: longer lists of lost time and refusals.
- `profile_lib`: private profile classification helpers.

### topic-time

- `bin/topic-time`: command parsing and user-facing validation.
- `report.py`: adapter orchestration, candidate search, active/API time calculations, and JSON output shaping. This remains the main worker while extraction continues.
- `topic_time/adapters/`: explicit stdlib harness adapters that normalize raw archive formats (`claude-code`, `pi`, `copilot`, `codex`, `opencode`) before shared search/timing logic.
- `topic_time/jira.py`: Jira parent expansion, metadata fetch, and truncated-worklog fallback orchestration.
- `topic_time/http_retry.py`: capped waits and retries for Jira and Tempo requests, shared by the report and `worklogs`.
- `topic_time/human.py`: estimated human time (hands-on, supervised, cutoff sweep) from session timelines.
- `topic_time/render.py`: markdown/box-table rendering for report output.
- `jira_worklogs.py`: Jira/Tempo worklog retrieval used by the `worklogs` subcommand.

## Shared tooling inventory and gate

Shared modules are allowed only when they encode a real cross-tool contract, public-safety boundary, or drift-prone behavior. Usage count alone is not enough: a candidate must document the risk reduced by sharing, and it must either be used by three or more tools or be a two-tool safety, public-boundary, or layout-contract exception. Helpers whose only benefit is saving a few lines stay local.

Plugins are self-contained, so a shared helper is not imported from root `lib/` at runtime. Root `lib/` holds the source; `devtools/build` copies it into each plugin listed for it in `devtools/lib/shared-helpers.txt`, and `devtools/build --check` (run by `devtools/validate`) fails when a copy drifts.

| Candidate surface | Affected tools | Risk / contract | Threshold | Decision | Target / tests |
| --- | --- | --- | --- | --- | --- |
| Session archive mirror layout traversal: host roots, legacy Claude project JSONL discovery, harness JSONL discovery, OpenCode snapshot detection, `.jsonl`/`.jsonl.gz` opening, and cwd-slug conversion | `session-archive` producer; `session-analyzer` and `topic-time` consumers | Consumers must agree on same-host Pi parent lookup and reject files replaced by symlinks or pipes between enumeration and opening | Three-tool layout and safety contract | Share now | Canonical `lib/session_archive_layout.py`, copied into `session-analyzer/lib/` and `topic-time/lib/`; pytest coverage for synthetic path shapes, missing roots, symlinks, gzip opening, lazy handles, producer mirror paths, and consumer harness coverage |
| zstd decoding of compressed Codex logs with whatever decoder the machine has | `session-archive`, `aiusage` | A log that one tool reads and the other skips makes usage totals silently too low | Two tools, one shared source format | Share now | Canonical `lib/zstd_stream.py`, copied into `session-archive/lib/` and `aiusage/lib/`; aiusage sends it along with the reader, so a remote host needs no installation |
| Config and data home resolution: `AI_DEV_TOOLS_*_HOME` / XDG / default fallbacks, per-tool config and data dirs, config-relative path values | All seven Python tool plugins and their cross-plugin defaults | Plugins read each other's data roots; divergent resolution would make one tool miss another's DB, mirror, or pricing cache | Seven-tool path contract | Share now | Canonical `lib/aidt_paths.py`, copied into each tool plugin's `lib/`; tests run against temporary homes |
| SessionStart setup-consent hook | Plugins that need configuration; default-working plugins stay silent | Plugins that need setup must stay silent once configured and otherwise ask once, point at their `references/configuration.md`, and suggest disabling if unused | Marketplace-wide config contract | Share now | Canonical `lib/setup-check`, copied into configured plugins' `hooks/`; `devtools/validate.d/16-plugin-hooks` checks wiring and rejects it for default-working plugins |
| JSON config object loading | All public tools | Config roots must be objects, but each tool owns different defaults (in code), precedence, and env-secret handling | Three or more tools, but no single shared runtime contract yet | Defer | Keep tool-local until a future proposal preserves per-tool config schemas/defaults/env-secret behavior with characterization tests |
| Public-safe output path checks | `aiusage`, `github-report`, `session-analyzer`, `session-archive` | Command-line report, DB and archive paths must not land inside the repo checkout (github-report also checks its config `paths`), but the checked flags and error text differ by command | Public-boundary contract exists, exact shared API still unclear | Defer | Keep command-local; future extraction must include inside/outside repo and symlink tests |
| Logging config and append-only internal logs | `session-archive`, `topic-time` | Logging must remain opt-in and outside the repo; message formats and failure handling are tool-specific | Two tools with public-boundary risk, but behavior is not identical | Defer | Keep local until a narrow logging-path contract is proven |
| Doctor write probes and path diagnostics | All public tools | Similar setup checks, but each doctor validates different providers/state and has distinct warning semantics | Three tools, insufficient shared contract | Defer | Keep local; future shared code must not own `doctor` lifecycle |
| Report output capture/write helpers | `session-archive`, `session-analyzer`, `github-report`, `topic-time` | Similar `--output` shapes, but stdout/stderr, default filenames, and error text are CLI contracts | Three tools, output semantics differ | Keep local | Characterize per tool; no shared report lifecycle |
| Simple freshness timestamps | `session-archive`, `github-report`, `topic-time` | Low-complexity cache/archive freshness checks | Three tools, mostly line-count reduction | Keep local | Leave local unless drift creates a concrete bug |
| Previous generic XDG config/provider helpers | Validation smoke only | Implied shared config loading and provider abstractions that did not match tool-owned config/provider contracts | No public-tool runtime contract | Removed from runtime surface | The shared `aidt_paths.py` is a path contract only; it does not load config or own defaults, precedence or providers. Config/provider/cache frameworks remain rejected; future generic helpers need a new inventory-approved contract |
| Shared CLI framework, sync/report lifecycle, provider/cache framework, pricing/GitHub/active-time/quality abstractions | All tools | Would centralize domain behavior and weaken standalone tools | Rejected by design | Keep local | Future changes need a separate proposal with stronger contracts |
