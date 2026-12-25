# What is archived besides session logs

All paths are below `hosts/<host>/harnesses/`. Folders beside a harness root are found next to it, also when you set a custom `root`.

| Source | Archive |
| --- | --- |
| `~/.codex/archived_sessions/` | `codex/sessions/YYYY/MM/DD/`, like any other Codex log |
| `~/.claude/history.jsonl` | `claude-code/history/history.jsonl.gz` |
| `~/.codex/history.jsonl` | `codex/history/history.jsonl.gz` |
| `~/.gemini/antigravity-cli/history.jsonl` | `antigravity/history/history.jsonl.gz` |
| `~/.copilot/session-store.db` | `copilot/store/latest/session-store.db.gz` |
| `~/.copilot/session-state/<session>/`, other than `events.jsonl` | `copilot/session-files/<session>/` |
| `~/.gemini/antigravity-cli/conversations/<id>.db` | `antigravity/conversations/<id>.db.gz` |
| `~/.gemini/antigravity-cli/brain/<id>/` | `antigravity/brain/<id>/` |

session-analyzer, topic-time and aiusage read none of these except the Codex logs. `report` counts sessions, so it leaves out histories, the Copilot store and session files, brain files and kept copies.

- **Codex** moves a log to `archived_sessions/` when you archive its thread. The log keeps its archive entry.
- **Prompt histories** also hold prompts of sessions whose logs are gone.
- **The Copilot store** also lists sessions whose folder is gone. `~/.copilot/config.json`, which holds tokens, is never read.
- **Copilot session files** include plans, checkpoints, `workspace.yaml`, `session.db`, `files/` and `research/`. Left out are rewind snapshots and `*-survival-pending.json`, which hold copies of repository files, and lock files. Session folders not named by a UUID keep only their log.
- **Antigravity's** `antigravity-oauth-token` is in the parent folder, where only `history.jsonl` is read.

## Old versions

If a new copy lacks lines or database rows that the archived one has, the archived one stays beside it as `<name>-kept-<content hash>`. A text file that was only shortened does not replace its longer archive. For `workspace.yaml` only the latest version is kept. Rows are compared by their keys, so a changed row does not keep an old copy.

## Databases

A database is copied with SQLite's backup, which includes its write-ahead log, and only when the database or that log has changed. SSH hosts need `python3` for this. Without it, sync reports how many databases it could not archive and saves the rest.
