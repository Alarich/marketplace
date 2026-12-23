# wrangler

A Claude Code hook with opinionated guardrails for the shell commands an agent runs.

## Why

Agents chain commands into one Bash call, run `eval` and `bash -c`, and write review-process chatter into commit messages. wrangler denies those commands before they run and tells the agent the allowed form. One command per call is easier to read and to approve, and the commit history stays about the code.

## How it works

A `PreToolUse` hook reads every Bash command before it runs. When a command breaks a rule, the hook denies it and tells the agent why and what to do instead.

- Some rules are mode-gated. They are skipped when `permission_mode` is `auto` or `bypassPermissions`, where nobody approves each call.
- The hook is a lexer, not a shell, so it has known gaps. Full rule details and the gaps: [docs/rules.md](docs/rules.md).

The rules:

1. No pipes, chains, semicolons or newline-separated commands. One command per Bash call. A trailing `| head` or `| tail` is allowed. Mode-gated.
2. No `$()` or backticks in `git commit`. Use a heredoc on `-F-`. Mode-gated.
3. No `bash -c` and other shells with `-c` (mode-gated), and no `eval` (always on).
4. No review-process wording in commit messages, such as `address review`, `per review` or `round 2 feedback`. Commit messages outlive the review, so describe the change ("Fix X", "Add Y"). Always on.

## Install

Claude Code

```text
/plugin marketplace add /absolute/path/to/clone
/plugin install wrangler@ai-dev-tools
```

Register once per client. Replace the path with your local clone or, after publication, `alarich/marketplace`. Start a new session after installation.

wrangler requires `jq` to parse each hook payload. If `jq` is missing, the hook allows the call and reports the missing dependency to stderr, visible in Claude Code's debug log. Malformed payloads are allowed silently.

## Usage

Nothing to run. Once installed, the hook checks every Bash call. A denied call returns the reason to the agent, which retries with an allowed form.

To make a commit the hook would block, for example when vendoring an upstream commit whose message contains a banned phrase:

- **For the rest of the session**, from inside Claude Code: `/plugin disable wrangler@ai-dev-tools` then `/reload-plugins`.
- **For a fully sterile session** with no plugins and no hooks: launch with `claude --bare`.
- **To remove permanently**: `/plugin uninstall wrangler@ai-dev-tools`.

## Configuration

wrangler works with no config file and has no setup hook. Its one setting can live in `~/.config/ai-dev-tools/wrangler/config.json` (under `$AI_DEV_TOOLS_CONFIG_HOME` or `$XDG_CONFIG_HOME/ai-dev-tools` when set) or in the environment:

- `enforce_in_auto` (boolean, default `false` in `config.json`) or `WRANGLER_ENFORCE_IN_AUTO=1` keeps the mode-gated rules 1, 2 and 3a on in `auto` mode. A nonempty env value overrides `config.json`; `1` enables these rules in auto mode and other values relax them. `bypassPermissions` still bypasses them. See [skills/wrangler/references/configuration.md](skills/wrangler/references/configuration.md).

## Data

The hook reads the command, permission mode and working directory from the Claude Code hook payload, and any commit message file the command names. It reports its decision to Claude Code and keeps no separate command history.

## Limits

- The hook parses each payload once and writes denials directly. Commands with shell operators, heredocs, or commit messages may require additional processing.
- Wrappers such as `stdbuf`, `setsid` and `xargs`, heredocs fed to an interpreter and anything resolved at run time are not seen. The full list is in [docs/rules.md](docs/rules.md#known-gaps).
- wrangler does not guard merges. To keep an agent from merging pull requests, add a permission deny rule such as `Bash(gh pr merge:*)`.

## Development

Run `devtools/validate --plugin wrangler` from the marketplace root. The suite uses **stock bats-core only**. `bats-assert` and `bats-support` are not required. Minimum: `bats >= 1.2`.
