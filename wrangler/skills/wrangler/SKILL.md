---
name: wrangler
description: Explain and configure wrangler's Bash PreToolUse guardrail rules and its optional enforce_in_auto setting. Use when the user asks why wrangler blocked a command, what rules wrangler enforces, or wants to configure whether mode-gated rules stay on in auto mode.
---

# wrangler: Bash command guardrails

`wrangler` is a `PreToolUse` hook that checks Bash commands before they run and denies forms that hurt readability or commit history:

1. **No pipes, chains, semicolons, or newline-separated commands** (one command per Bash call; a trailing `| head` or `| tail` is allowed). Mode-gated.
2. **No `$()` or backticks in `git commit`** (use a heredoc on `-F-`). Mode-gated.
3. **No `bash -c` / shell `-c`** (mode-gated) and **no `eval`** (always on).
4. **No review-process wording in commit messages** (e.g. `address review`, `per review`, `round 2 feedback`). Always on.

Mode-gated rules (1, 2, 3a) are skipped in `auto` and `bypassPermissions` modes by default. Full rule details and known gaps live in `docs/rules.md` in the plugin.

## Setup and configuration

`wrangler` works out of the box with no config file and has no setup hook. Optional configuration lives at `<config home>/wrangler/config.json` (default `~/.config/ai-dev-tools/wrangler/config.json`). See [references/configuration.md](references/configuration.md) for the `enforce_in_auto` setting, its env var override, and a worked example. The agent may read and edit `config.json` directly when the user asks to change `enforce_in_auto`.

The hook needs `jq` to read Bash tool payloads. If it is unavailable, the hook allows the call and reports the missing dependency to stderr.
