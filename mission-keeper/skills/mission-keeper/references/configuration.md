# Configuring mission-keeper

All configuration is one JSON file, `<config home>/mission-keeper/config.json`. The config home is `$AI_DEV_TOOLS_CONFIG_HOME`, else `$XDG_CONFIG_HOME/ai-dev-tools`, else `~/.config/ai-dev-tools`, the same on Linux and macOS. Every key has a built-in default in `bin/mission-keeper.py` (`DEFAULTS`), so the file only needs the keys that differ. A missing key takes its default; an unknown key gets a one-line warning and is ignored. You (the agent) read and edit this file yourself; `mission-keeper doctor` checks the result.

## Ask at setup

When the user agrees to set the plugin up, ask only these, then run `mission-keeper init` and write the answers into the config:

1. **Which CLI runs the checks** (`tool`): `copilot`, `claude` or `codex`. Run `command -v copilot claude codex` and say which are installed; it must be signed in. `init` picks the first installed one.
2. **Which model** (`checker.model`). A small one is enough: `auto` for Copilot, `haiku` for Claude, or `null` for the CLI's default.
3. **How often to check** (`interval_min`, default 10 minutes). Lower costs more model calls.

Mention the privacy point before they agree: every check sends an extract of the session to that CLI's provider.

## Setup commands

```sh
mission-keeper init          # writes config.json from the built-in defaults, creates the data folder (0700)
mission-keeper init --force  # overwrite an existing config
mission-keeper doctor        # config path, keys set, tool, model, prompt, what is still needed
mission-keeper paths         # config, prompt, data folder
```

`init` needs no file besides the tool. It writes `tool` (the first installed CLI, else `copilot`), `interval_min` and `checker.model` set to the placeholder `example-model-id`. **The hook does nothing and `doctor` fails while the model is `example-model-id`**. Replace the checker placeholder with a model or `null`. `init` leaves an existing config alone unless `--force` is given.

## Where the config is read from

`--config FILE` (before or after the command), then `MISSION_KEEPER_CONFIG`, then the default path. A named file that does not exist, a file that is not a JSON object, or an unknown `tool` is an error: `check`, `doctor` and `paths` exit 1. The hook treats a missing config as not set up and does nothing; for a config it cannot use it exits 0 and writes the reason to `last-error` in the data folder.

The data home is `$AI_DEV_TOOLS_DATA_HOME`, else `$XDG_DATA_HOME/ai-dev-tools`, else `~/.local/share/ai-dev-tools`; mission-keeper uses its `mission-keeper/` folder unless `data_dir` says otherwise.

## Keys

Top level:

| Key | Type | Default | What it does / when to change |
| --- | --- | --- | --- |
| `tool` | `copilot` \| `claude` \| `codex` | `copilot` | The CLI the check runs through (see Tools). Change it to a CLI that is installed and signed in. |
| `interval_min` | number | `10` | Finite nonnegative minutes between checks of one session. Raise it to spend less. |
| `quiet_min` | number | `3` | No check within this many minutes of a message from the person, 0 to 1440. |
| `prompt_path` | path \| null | `null` | The checker's instructions; `null` is the bundled `prompts/check.md`. Relative paths are relative to the config file's folder. |
| `data_dir` | path \| null | `null` | Moves the data folder. Relative paths are relative to the config file's folder. A folder inside the marketplace checkout is refused. |
| `budget_chars` | int | `64000` | The whole prompt, instructions included. |
| `activity_chars` | int | `24000` | The recent activity in it, at most half of the room. The rest is for what the person said. More made the checker miss things in tests. |

`checker`:

| Key | Type | Default | What it does |
| --- | --- | --- | --- |
| `model` | string \| null | `null` (`init` writes `example-model-id`) | The judging model. `null` leaves `--model` out, so the CLI's default is used. |
| `fallback_models` | list of strings | `[]` | Optional checker models in retry order. Choose only models whose cost you accept. |
| `argv` | list \| null | `null` | A custom command instead of the `tool` preset (see Tools). |
| `timeout_sec` | int | `180` | Kill the call after this. |
| `output_chars` | int | `4000` | The answer is cut to this before it is parsed. |

`transcript`, the most characters shown of one log entry, by kind. Longer ones keep their start and end.

| Key | Default | Entry |
| --- | --- | --- |
| `goal_chars` | `8000` | The `/goal` text |
| `person_chars` | `3000` | A message the person typed |
| `agent_chars` | `900` | Text the agent wrote |
| `tool_chars` | `160` | A tool call |
| `result_chars` | `160` | A tool result |
| `harness_chars` | `500` | Reminders, notifications and helper reports |

Keys of earlier versions (`plan_files`, `triage`, `guidance_chars`, `changes_chars`, `budget_bytes`, `keep_runs`) are ignored with a warning; remove them.

## Tools

Each preset runs non-interactively and preserves local sessions. The prompt arrives on stdin, keeping it out of `ps` and avoiding the argument limit. `{workdir}` is `checker-folder/` in the data folder. A `null` model leaves out `--model {model}`.

- `copilot`: `copilot -C {workdir} --model {model} --sync-session=off --no-custom-instructions --disable-builtin-mcps --available-tools= --deny-tool=shell --deny-tool=write --deny-tool=memory --deny-tool=url --disallow-temp-dir --no-ask-user -s`. `--sync-session=off` keeps the run off the GitHub account. It gets `COPILOT_ALLOW_ALL=true`, which it needs to honour the folder's setting that turns all hooks off.
- `claude`: `claude -p --model {model} --safe-mode --tools "" --disable-slash-commands --strict-mcp-config --permission-mode dontAsk --output-format text`. `--safe-mode` skips plugins, hooks, CLAUDE.md, skills and MCP servers.
- `codex`: `codex exec --sandbox read-only --skip-git-repo-check --ignore-rules --disable shell_tool --disable unified_exec --color never -C {workdir} --model {model} -`. Codex has no empty tool list, so its shell tools are disabled and the sandbox is read-only.

`checker.argv` replaces the preset with a list using `{workdir}`, `{model}` and `{prompt}`. With no effective model, an argument containing both `{model}` and `{prompt}` keeps the prompt and substitutes an empty model. Without `{prompt}` the prompt goes on stdin. As an argument it is visible in `ps` and can hit the platform's argument size limit. Relative executable paths such as `./checker` resolve from the config file directory. Command names use PATH. `doctor` checks that the command exists.

## Models behind a proxy

A Copilot model id `<provider>/<model>` only works while that provider (in Copilot's `providers.json` under `$COPILOT_HOME`, default `~/.copilot`) is up, e.g. a local OpenAI-compatible proxy. `doctor` connects to its `baseUrl` and warns if nothing answers. Run `doctor --offline` or `status` for recorded local failures and backoff.

Fallbacks apply to provider quota, rate limits and model availability or lookup failures. For example, set `"fallback_models": ["backup-model"]` inside `checker` to opt in to one alternative. An `argv` override must contain `{model}` to select alternatives. Timeouts and invalid answers end the attempt.

## Worked example

A Claude setup with a small model and a check every 15 minutes. Only the keys that differ from the defaults are needed; the rest are shown at their defaults for reference.

```json
{
  "tool": "claude",
  "interval_min": 15,
  "quiet_min": 3,
  "prompt_path": null,
  "data_dir": null,
  "budget_chars": 64000,
  "activity_chars": 24000,
  "checker": {
    "argv": null,
    "model": "haiku",
    "fallback_models": [],
    "timeout_sec": 180,
    "output_chars": 4000
  },
  "transcript": {
    "goal_chars": 8000,
    "person_chars": 3000,
    "agent_chars": 900,
    "tool_chars": 160,
    "result_chars": 160,
    "harness_chars": 500
  }
}
```
