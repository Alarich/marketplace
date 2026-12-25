# Roadmap

Planned work that is not started. Each item names the plugin it belongs to, or **general** when it spans the marketplace. Remove an item when it ships, and record it in that plugin's CHANGELOG.md.

## Hook performance: compiled Rust binaries (evaluated, not adopted)

**general.** Reconsider only if a hook's cost becomes noticeable again. A standard-library Rust prototype of a since removed plugin's most common hook took 3.4 ms against 8.9 ms for the improved script. Saving about 5 ms per call does not justify four builds per release, platform selection inside self-contained plugin folders and unsigned macOS binaries.

Measured on Linux x86-64 on 2026-12-23, median of 31 runs with synthetic payloads:

| Hook scenario | Median ms, before → after | Child processes, before → after |
|---|---:|---:|
| Skill Guard append, ignored Bash command | 38.28 → 38.15 | 1 → 1 |
| Skill Guard append, recorded Bash command | 44.98 → 44.70 | 4 → 3 |
| Skill Guard append, slash prompt | 44.03 → 43.68 | 4 → 3 |
| Skill Guard Stop, configured | 53.83 → 53.18 | 1 → 1 |
| Skill Guard Stop, unconfigured | 5.33 → 5.23 | 0 → 0 |

Skill Guard's log append at 38 ms is the slowest common hook.

## Sessions from Windows computers without WSL

**session-archive.** Every other computer is reached over SSH, as `session-archive/skills/session-archive/references/add-a-computer.md` describes. A Windows computer whose SSH server opens PowerShell or `cmd` is not, because listing and copying need a POSIX shell.

## A lean worker for Copilot CLI, Codex and Pi

**worker.** Find out what is best in each client. First measure what a subagent there starts with: instructions, skill list, tools and MCP tools. Then, only where the waste is large, build a lean agent in that client's own format and compare it with the client's default on the jobs in `worker/evals/`. The current worker can't be reused as it is, because its tool list and copied instructions belong to Claude Code. This needs Codex and Copilot quota.
