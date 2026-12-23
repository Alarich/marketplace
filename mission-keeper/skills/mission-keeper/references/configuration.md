# Configuring mission-keeper

All configuration is one JSON file, `<config home>/mission-keeper/config.json`. The config home is `$AI_DEV_TOOLS_CONFIG_HOME`, else `$XDG_CONFIG_HOME/ai-dev-tools`, else `~/.config/ai-dev-tools`, the same on Linux and macOS. Every key has a built-in default in `bin/mission-keeper.py` (`DEFAULTS`), so the file only needs the keys that differ. A missing key takes its default; an unknown key gets a one-line warning and is ignored. You (the agent) read and edit this file yourself; `mission-keeper doctor` checks the result.

## Ask at setup

When the user agrees to set the plugin up, ask only these, then run `mission-keeper init` and write the answers into the config:

1. **Which CLI runs the checks** (`tool`): `copilot`, `claude` or `codex`. Run `command -v copilot claude codex` and say which are installed; it must be signed in. `init` picks the first installed one.
2. **Which model per stage**. Choose a capable `checker.model` or `null` to let the checker command choose. Choose a small `triage.model` or leave it at `null` to use `auto` for Copilot, `haiku` for Claude, or the CLI default for Codex.
3. **How often to check** (`interval_min`, default 10 minutes). Lower costs more model calls.

Mention the privacy point before they agree: every check sends an extract of the session and of the project's documents to that CLI's provider.

## Setup commands

```sh
mission-keeper init          # writes config.json from the built-in defaults, creates the data folder (0700)
mission-keeper init --force  # overwrite an existing config
mission-keeper doctor        # config path, keys set, tool, models, prompts, what is still needed
mission-keeper paths         # config, prompts, data folder, plan files
```

`init` needs no file besides the tool. It writes `tool` (the first installed CLI, else `copilot`), `interval_min`, `plan_files`, `triage.enabled`, `triage.model` and `checker.model` set to the placeholder `example-model-id`. **The hook does nothing and `doctor` fails while any active stage's model is `example-model-id`**. Replace the checker placeholder with a model or `null`. `init` leaves an existing config alone unless `--force` is given.

## Where the config is read from

`--config FILE` (before or after the command), then `MISSION_KEEPER_CONFIG`, then the default path. A named file that does not exist, a file that is not a JSON object, or an unknown `tool` is an error: `check`, `doctor` and `paths` exit 1. The hook treats a missing config as not set up and does nothing; for a config it cannot use it exits 0 and writes the reason to `last-error` in the data folder.

The data home is `$AI_DEV_TOOLS_DATA_HOME`, else `$XDG_DATA_HOME/ai-dev-tools`, else `~/.local/share/ai-dev-tools`; mission-keeper uses its `mission-keeper/` folder unless `data_dir` says otherwise.

## Keys

Top level:

| Key | Type | Default | What it does / when to change |
| --- | --- | --- | --- |
| `tool` | `copilot` \| `claude` \| `codex` | `copilot` | The CLI both stages run through (see Tools). Change it to a CLI that is installed and signed in. |
| `interval_min` | number | `10` | Finite nonnegative minutes between checks of one session. Raise it to spend less. |
| `plan_files` | list of names | `[]` | File names always included when one exists at or above the project, e.g. `["PLAN.md"]`. |
| `prompt_path` | path \| null | `null` | The checker's instructions; `null` is the bundled `prompts/check.md`. Relative paths are relative to the config file's folder. |
| `data_dir` | path \| null | `null` | Moves the data folder. Relative paths are relative to the config file's folder. A folder inside the marketplace checkout is refused. |
| `budget_chars` / `budget_bytes` | int | `40000` / `80000` | The checker's whole prompt, instructions included. |
| `guidance_chars` | int | `8000` | What the person asked, inside `# PLAN`. |
| `changes_chars` | int | `4000` | The `# PLAN CHANGES` diff. |

`checker`:

| Key | Type | Default | What it does |
| --- | --- | --- | --- |
| `model` | string \| null | `null` (`init` writes `example-model-id`) | The judging model. `null` leaves `--model` out, so the CLI's default is used. |
| `fallback_models` | list of strings | `[]` | Optional checker models in retry order. Choose only models whose cost you accept. |
| `argv` | list \| null | `null` | A custom command instead of the `tool` preset (see Tools). |
| `timeout_sec` | int | `420` | Kill the call after this. |
| `output_chars` | int | `20000` | The answer is cut to this before it is parsed. |

`triage` (the cheap stage that picks plan documents and earlier activity):

| Key | Type | Default | What it does |
| --- | --- | --- | --- |
| `enabled` | bool | `true` | `false` skips triage; the checker then gets the request, `plan_files` and the newest activity. |
| `model` | string \| null | `null` | `null` is `auto` for copilot, `haiku` for claude, codex's default for codex. |
| `fallback_models` | list of strings | `[]` | Optional triage models in retry order. |
| `argv` | list \| null | `null` | `null` follows `checker.argv`, else the `tool` preset. |
| `timeout_sec` | int | `180` | |
| `prompt_path` | path \| null | `null` | `null` is the bundled `prompts/triage.md`. `{max_picks}` in the file becomes the setting below. |
| `max_candidates` / `max_segments` / `max_picks` | int | `60` / `40` / `6` | Documents and earlier segments offered, and documents taken. `0` offers or takes none. |
| `file_chars` / `total_chars` | int | `6000` / `12000` | Each plan document and all of them (twice as many bytes). |
| `budget_chars` / `budget_bytes` | int | `16000` / `32000` | The triage prompt. Index entries are kept whole or left out. |
| `output_chars` | int | `4000` | |

`transcript`: `max_item_chars` (`1500`, one message) and `assistant_text_chars` (`600`, the agent's own prose, kept short so the checker judges what it did rather than its account of it).

Every limit holds in characters and UTF-8 bytes. Cuts fall on character boundaries. Bounded plan reads mark truncation without scanning the remaining document. The report delivered to the session is cut to 6000 characters. A config with a `finder` section (the old name) is read as `triage`.

## Tools

Each preset runs non-interactively and preserves local sessions. The prompt arrives on stdin, keeping it out of `ps` and avoiding the argument limit. `{workdir}` is the run folder. A `null` checker model leaves out `--model {model}`. Triage uses the tool-specific default listed above when its model is `null`.

- `copilot`: `copilot -C {workdir} --model {model} --sync-session=off --no-custom-instructions --disable-builtin-mcps --available-tools= --deny-tool=shell --deny-tool=write --deny-tool=memory --deny-tool=url --disallow-temp-dir --no-ask-user -s`. `--sync-session=off` keeps the run off the GitHub account.
- `claude`: `claude -p --model {model} --safe-mode --tools "" --disable-slash-commands --strict-mcp-config --permission-mode dontAsk --output-format text`. `--safe-mode` skips plugins, hooks, CLAUDE.md, skills and MCP servers.
- `codex`: `codex exec --sandbox read-only --skip-git-repo-check --ignore-rules --disable shell_tool --disable unified_exec --color never -C {workdir} --model {model} -`. Codex has no empty tool list, so its shell tools are disabled and the sandbox is read-only.

`checker.argv` / `triage.argv` replace the preset with a list using `{workdir}`, `{model}` and `{prompt}`. With no effective model, an argument containing both `{model}` and `{prompt}` keeps the prompt and substitutes an empty model. Without `{prompt}` the prompt goes on stdin. As an argument it is visible in `ps` and can hit the platform's argument size limit. Relative executable paths such as `./checker` resolve from the config file directory. Command names use PATH. `doctor` checks that the command exists.

## Models behind a proxy

A Copilot model id `<provider>/<model>` only works while that provider (in Copilot's `providers.json` under `$COPILOT_HOME`, default `~/.copilot`) is up, e.g. a local OpenAI-compatible proxy. `doctor` connects to its `baseUrl` and warns if nothing answers. Run `doctor --offline` or `status` for recorded local failures and backoff.

Fallbacks apply to provider quota, rate limits and model availability or lookup failures. For example, set `"fallback_models": ["backup-model"]` inside `checker` to opt in to one alternative. An `argv` override must contain `{model}` to select alternatives. Timeouts and invalid answers end that stage's attempt.

## Worked example

A claude setup with a stronger checker, the default small triage model, a check every 15 minutes and a project `PLAN.md` always included. Only the keys that differ from the defaults are needed; the rest are shown at their defaults for reference.

```json
{
  "tool": "claude",
  "interval_min": 15,
  "plan_files": ["PLAN.md"],
  "prompt_path": null,
  "data_dir": null,
  "budget_chars": 40000,
  "budget_bytes": 80000,
  "guidance_chars": 8000,
  "changes_chars": 4000,
  "checker": {
    "argv": null,
    "model": "sonnet",
    "timeout_sec": 420,
    "output_chars": 20000
  },
  "triage": {
    "enabled": true,
    "argv": null,
    "model": "haiku",
    "timeout_sec": 180,
    "prompt_path": null,
    "max_candidates": 60,
    "max_segments": 40,
    "max_picks": 6,
    "file_chars": 6000,
    "total_chars": 12000,
    "budget_chars": 16000,
    "budget_bytes": 32000,
    "output_chars": 4000
  },
  "transcript": {
    "max_item_chars": 1500,
    "assistant_text_chars": 600
  }
}
```
