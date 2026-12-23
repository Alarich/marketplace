# Roadmap

Planned work that is not started. Each item names the plugin it belongs to, or **general** when it spans the marketplace. Remove an item when it ships, and record it in that plugin's CHANGELOG.md.

## Hook performance: compiled Rust binaries (evaluated, not adopted)

**general.** Reconsider only if a hook's cost becomes noticeable again. A standard-library Rust prototype of Tab Status's most common hook took 3.4 ms against 8.9 ms for the improved script. Saving about 5 ms per call does not justify four builds per release, platform selection inside self-contained plugin folders and unsigned macOS binaries.

Measured on Linux x86-64 on 2026-12-23, median of 31 runs with synthetic payloads:

| Hook scenario | Median ms, before → after | Child processes, before → after |
|---|---:|---:|
| Wrangler PreToolUse, simple allow | 35.11 → 34.07 | 2 → 1 |
| Wrangler PreToolUse, denied pipe | 66.29 → 39.31 | 13 → 6 |
| Wrangler PreToolUse, 48 KB quoted command | 91.17 → 87.04 | 12 → 6 |
| Tab Status PreToolUse, Bash title | 32.71 → 28.67 | 21 → 15 |
| Tab Status PostToolUse, ordinary completion | 39.94 → 8.94 | 3 → 0 |
| Tab Status PostToolUse, input-request title reset | 59.05 → 56.29 | 20 → 17 |
| Skill Guard append, ignored Bash command | 38.28 → 38.15 | 1 → 1 |
| Skill Guard append, recorded Bash command | 44.98 → 44.70 | 4 → 3 |
| Skill Guard append, slash prompt | 44.03 → 43.68 | 4 → 3 |
| Skill Guard Stop, configured | 53.83 → 53.18 | 1 → 1 |
| Skill Guard Stop, unconfigured | 5.33 → 5.23 | 0 → 0 |

Mission Keeper's idle hook went from 67 ms to 27 ms by skipping Python when no check is due and no report is waiting (median of 25 runs). Wrangler's simple allow at 34 ms and Skill Guard's log append at 38 ms are now the slowest common hooks.

## topic-time

- **Faster whole-archive searches for phrases of common words.** The search prefilter answers a term that is absent from an 8 GB compressed archive in about 10 seconds. A rare phrase whose fragments occur in many sessions still takes about 5½ minutes, because those sessions must be read in full to rule them out.
