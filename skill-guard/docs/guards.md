# skill-guard guards in detail

## Guard fields

- Names match `^[a-z0-9][a-z0-9-]{0,39}$`. `start`, `require_after_change` (the steps to call) and `block_until_required` are required. `enabled` (default true) and `enforce` (default false) are optional. Unknown fields are ignored.
- `start` and slash-command transitions are prefixes written with a leading `/`. A model-invoked skill `example-workflow:check-output` matches both `/example-workflow:check-output` and `/check-output`.
- `{"enabled": false}` on its own in the project file removes a user guard of that name.
- `enforce: true` turns the reminder into a `decision: "block"` on Stop. It is honoured from the user file only. A cloned repository must not be able to block your turns, so a project-tier `enforce` is ignored and reported.
- The label after a guard's name in reminders and status, `(foo)`, is the first argument of the start command (`/my-skill foo`, or a skill called with args `foo`) when it is a plain word.
- Invalid guards and unparsable files are skipped and reported by `/guard-status`. They never break a hook.

## Requirement resolution

At every turn end, the hook checks each requirement against the machine. Claude Code skill resolution looks for `SKILL.md` in these locations:

- the project's `.claude/skills`
- `~/.claude/skills`
- a plugin install listed in `~/.claude/plugins/installed_plugins.json`, scoped to you or to this project, and enabled in `enabledPlugins`. The resolver checks the default skills directory and additional directories declared in the plugin manifest. The hook reads project local settings, then project settings, then user settings, and the first file with the key wins. [Claude Code plugin manifest reference](https://code.claude.com/docs/en/plugins/manifest-reference).

A Bash requirement's first word must be executable in the project or on `PATH`. Leading `NAME=value` assignments are skipped, and `~/` or `$HOME/` is expanded. Quote or escape spaces in the executable path. Relative `PATH` entries resolve from the project root. Skill resolution uses the configured `CLAUDE_CONFIG_DIR` profile when set. When a recorded skill and its requirement both identify a plugin, their qualifiers must match. `skill-guard doctor` and `/guard-status` list unavailable requirements. If a requirement becomes unavailable during an open phase, the other tracked requirements keep their progress. A newly added skill or script counts from the next trigger.

## How it tracks work

Bash hooks append one JSON line per event to a per-session log. They first check that the user rules file exists and exit at once when it does not; Stop then also skips Node. They record typed slash commands and expanded skills (`UserPromptSubmit`), and `Skill` and `Bash` calls (`PostToolUse` and `PostToolUseFailure`), including those made inside subagents. A `Bash` call is recorded only when its text contains, case-insensitively, the first word of a bash requirement or transition in either rules file; that is a superset of what the engine matches. A call counts whether it succeeded or failed. Only denied calls never appear. Edits are not recorded. At Stop, Node reads the lines added since the last evaluation and updates the open phases.

The appender extracts Bash requirement words only for Bash events. At Stop, Claude's installed-plugin index is read only when a skill requirement needs a plugin lookup.

- There is one phase per guard. Starting a guard again replaces its phase. A transition seen with nothing missing closes the phase. A guard without transitions closes as soon as nothing is missing. A transition seen while items are missing is named in the reminder.
- Chained and multiline Bash calls are checked by command stage. `cd repo && devtools/validate`, `./devtools/validate` and `devtools/validate>out.log` satisfy `devtools/validate`. `devtools/validate || true` and `echo devtools/validate` do not. Configured commands are matched as literal text. A recorded invocation is evidence the step was called, and does not attest to its outcome.
- Guards answer for the project root (`CLAUDE_PROJECT_DIR`, else the hook's working directory), so a `cd` into a subdirectory changes neither the project tier nor what resolves.
- A step counts once it is called after the start, in the start's turn or later. A call made before the start does not. A skill counts from the end of the turn it was invoked in. Nothing un-counts a step for the rest of the phase.
- If a guard's configured rule changes mid-session, or it is disabled, its open phase is dropped and the drop is listed in status.
- Long reminders include only the steps that fit. Omitted steps keep their reminder attempts.

## Observed on Claude Code 2.1.283

- `UserPromptSubmit` hands over the typed text. A user-typed skill arrives as `prompt: "/my-skill foo"`, not the expanded body. The appender still understands the expanded shape.
- `stop_hook_active` is `true` at the Stop that follows a reminder. The hook ignores it and returns the same reminder while something is missing.
- A `--plugin-dir` session keeps its state under `~/.claude/plugins/data/skill-guard-inline/sessions/`. An installed plugin uses `${CLAUDE_PLUGIN_DATA}` only when its folder is named `skill-guard` or `skill-guard-*`; otherwise it uses the ai-dev-tools data home.
- Skills from a plugin loaded with `claude --plugin-dir` are not found, because resolution reads only `installed_plugins.json` and `enabledPlugins`. A requirement served only by such a plugin is dropped as "not available here", so the guard never asks for it. The session transcript's `skill_listing` entry, or the `--plugin-dir` arguments on the `CLAUDE_PID` process, would reveal those skills, but both are undocumented and not used.

## GitHub Copilot CLI

Copilot CLI uses the same user configuration and `<project>/.claude/skill-guards.json` overrides. It takes the project root from `COPILOT_PROJECT_DIR` when available. Write qualified skill names with a colon in guard config, such as `example-workflow:prepare`.

The resolver checks project skills under `.github/skills`, `.agents/skills` and `.claude/skills`, plus `$COPILOT_HOME/skills` (default `~/.copilot/skills`) and `~/.agents/skills`. It also checks enabled skills from `copilot skill list --json` and verifies the plugin name when a requirement is qualified. If that listing fails or takes longer than 1.5 seconds, the requirement is kept.

The turn-end hook queues advisory reminders for the next ordinary prompt in the same session. A slash command, changed rules or log, or a gap of more than 24 hours discards the queued reminder. Status still shows the open phases. User rules with `enforce: true` can request one continuation when a step is missing. The hook skips repeated blocking while Copilot reports that a continuation is active. [GitHub Copilot hooks reference](https://docs.github.com/en/copilot/reference/hooks-reference#agentstop--subagentstop-decision-control).

## Codex

Codex uses the same user configuration and project overrides. The project root is the session's working directory. Write `start` entries with a leading `/` as usual: `/example-workflow:prepare` matches `$example-workflow:prepare`.

Codex has no event for skill use, so the hooks look in two places. A skill named as `$name` or `$plugin:name` in a prompt counts, with the next word as the label when the prompt starts with the skill. The rest of the prompt is not recorded. A skill that the model picks counts when a shell command prints its file with `cat`, `head`, `sed -n` or a similar command, from the plugin cache or a `.agents/skills` or `.codex/skills` folder. Printing that file again during an open phase does not restart it.

Required skills resolve from `.agents/skills` and `.codex/skills` between the working directory and the repository's root, `~/.agents/skills`, `$CODEX_HOME/skills`, `/etc/codex/skills` and the plugins enabled in `$CODEX_HOME/config.toml`.

A missing step continues the turn with `decision: "block"`, with or without `enforce`, because Codex accepts nothing else at `Stop`. The limit of three reminders per step applies.
