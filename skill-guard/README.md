# skill-guard

A plugin for Claude Code, GitHub Copilot CLI and Codex that tracks whether the agent called the steps a skill requires.

## Why

Rules like "run `/check-output` before publishing an artifact" get forgotten. Skill Guard tracks those rules at turn end and reports which steps are still missing.

## How it works

A guard names the skills that start a phase, the steps that must be called after that, and the transitions that end the phase. Once the start skill is called, each step must be called at least once before the end. The outcome of each call and any edits around it play no part.

The plugin ships no rules. You write them in your own rules file, and without that file every hook exits at once and nothing is recorded.

Hooks record slash commands, skill calls and Bash calls that name a configured command in a per-session log. At turn end, Node reads the new lines and updates the open phases. Claude Code receives an advisory reminder when a step is missing:

```text
Guard "prepare" (foo): required after this skill is used, not called yet:
- skill example-workflow:check-output
Ran before the missing steps: /example-workflow:publish
This is a mandatory rule based on skill usage expectations. Call the missing steps before ending.
```

Reminders repeat up to three times per missing step. Calling the start skill again opens a fresh phase with fresh counts. In Codex a reminder continues the turn, as `enforce` does. Copilot CLI queues advisory reminders for the next ordinary prompt and also shows missing steps in status. With `enforce: true`, its turn-end hook can ask Copilot to continue.

At each turn end the hook also checks that every required skill and script exists on this machine. It drops the ones that don't and lists them as "not available here", so a project without `devtools/validate` gets a reduced guard instead of a reminder it can never satisfy. Matching rules, requirement resolution and phase tracking: [docs/guards.md](docs/guards.md).

## Install

Claude Code

```text
/plugin marketplace add https://github.com/alarich/marketplace
/plugin install skill-guard@ai-dev-tools
```

GitHub Copilot CLI

```sh
copilot plugin marketplace add https://github.com/alarich/marketplace
copilot plugin install skill-guard@ai-dev-tools
```

Codex

```sh
codex plugin marketplace add https://github.com/alarich/marketplace
codex plugin add skill-guard@ai-dev-tools
```

Codex runs a plugin's hooks only after you trust them in `/hooks`, and asks again when an update changes them. Register the marketplace once per client. Start a new session after installation.

Skill Guard uses one `jq` call per configured append to select events and uses `flock` for session locking, with Perl as a fallback on systems such as macOS. Stop evaluation also requires `node`. `SessionStart` reports missing tools.

## Usage

Write your guards in `config.json` (see Configuration), or ask the agent: the `skill-guard` skill explains the format and runs `skill-guard init`, edits `config.json` directly and checks it with `skill-guard doctor`.

Run `/guard-status` to see tiers, loaded, shadowed, skipped and disabled guards, ignored `enforce`, requirements not available here, dropped phases, and each open phase's requirement state as of the last turn end.

## Configuration

While both `config.json` and the legacy `guards.json` are missing, the plugin's SessionStart hook has the agent ask whether to set it up. On consent the agent reads [skills/skill-guard/references/configuration.md](skills/skill-guard/references/configuration.md), asks which guards you want, runs `skill-guard init`, edits `config.json`, and runs `skill-guard doctor`.

Guards load from two tiers. The second replaces a guard of the same name entirely:

1. The user config file, `~/.config/ai-dev-tools/skill-guard/config.json` (under `$AI_DEV_TOOLS_CONFIG_HOME` or `$XDG_CONFIG_HOME/ai-dev-tools` when set). It switches Skill Guard on. If it is absent, a legacy `guards.json` in the same folder can serve as the user config. Without either file, project rules are inactive.
2. `<project>/.claude/skill-guards.json`, optional.

- `{"enabled": false}` on its own in a project file removes a user guard of that name.
- `enforce: true` turns the reminder into a `decision: "block"` on Stop. It is honoured from the user file only. A cloned repository must not be able to block your turns, so a project-tier `enforce` is ignored and reported.
- Unknown top-level keys warn on stderr instead of failing.

All guard fields, defaults and a worked example: [skills/skill-guard/references/configuration.md](skills/skill-guard/references/configuration.md) and [docs/guards.md](docs/guards.md#guard-fields).

## Data

The log and state live in `sessions/<session_id>.events.jsonl` and `.state.json` under the plugin data directory. Claude Code and Codex supply `CLAUDE_PLUGIN_DATA`, Copilot CLI `COPILOT_PLUGIN_DATA`. The plugin accepts an absolute path to a `skill-guard` or `skill-guard-*` folder. The fallback is `<data home>/skill-guard/`, normally `~/.local/share/ai-dev-tools/skill-guard/`. `AI_DEV_TOOLS_DATA_HOME` or `XDG_DATA_HOME` can move this fallback.

A Bash command is logged only when it contains the first word of a bash step or transition in your rules (`devtools/validate` for `{"bash": "devtools/validate --changed"}`). **Such a command line is kept verbatim**, so it can hold a token passed on that line. The directory is created `0700` and the files `0600` whatever your umask. Appending, Stop, and pruning take turns updating the session directory. A hook skips its update if it cannot acquire the lock within two seconds. `SessionStart` keeps each log and its reminder state together until both have gone seven days without a write.

Set `SKILL_GUARD_DEBUG=1` to see hook failures on stderr. Otherwise every failure is silent and costs a reminder, never a turn.

## Limits

- Transitions run outside the harness, such as a command in another terminal, are not seen.
- A skill invoked under a different name than configured, or a validator run through a wrapper script, is not recognised. The reminder says what was not seen.
- Codex does not report skill use. Skill Guard sees `$plugin:skill` in your prompt and shell commands that print an installed `SKILL.md`, so it can miss a skill that the model picks another way.
- Skills from a plugin loaded with `claude --plugin-dir` are not found, so a requirement served only by such a plugin is dropped as "not available here". Details and other behaviour observed on Claude Code 2.1.283: [docs/guards.md](docs/guards.md#observed-on-claude-code-21283).

## Development

Run `devtools/validate --plugin skill-guard` from the marketplace root. The suite in `tests/skill-guard/` runs Node unit tests and Bats tests for the hooks in a temporary config home.
