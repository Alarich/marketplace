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

Mission Keeper's idle hook went from 67 ms to 27 ms by skipping Python when no check is due and no report is waiting (median of 25 runs). Skill Guard's log append at 38 ms is now the slowest common hook.

## Sessions from every computer

**session-archive, aiusage.** Collect the sessions of all of a person's computers in one archive. SSH hosts already work, so the open parts are a guided way to give each computer SSH access (a private network such as Tailscale, one key, one `hosts` entry), and SSH hosts that run Windows without a POSIX shell. T3 Code links can carry out that setup on a linked computer, but they are not made for copying gigabytes of logs.
