---
name: mission-keeper
description: Inspect and run mission-keeper, the monitor that has a second model tell the agent when the person asked for something and it isn't being done. Use when the user asks about setup, status, recent verdicts, effectiveness stats, rating a delivered alert, checking the current session, or running evals.
---

# mission-keeper: is the agent doing what the person asked?

## Running the tool

`mission-keeper` in the commands below means the executable `${CLAUDE_PLUGIN_ROOT}/bin/mission-keeper`. If that variable appears unexpanded, the plugin root is the folder two levels above this skill's real folder, after resolving symlinks such as `.agents/skills/<name>` (`<plugin root>/skills/mission-keeper/`). Use the full path unless `command -v mission-keeper` already finds it.

## Readiness check

Start with local checks:

```sh
mission-keeper doctor --offline
mission-keeper status
```

Use `status` for the recorded failure streak, reason and backoff end. For quota or model availability failures, discuss optional ordered `checker.fallback_models` with the user before editing config. Alternates can cost money. For a missing executable, check PATH in the harness environment. Run online `doctor` when checking Copilot BYOK connectivity.

## Setup and configuration

The config is `~/.config/ai-dev-tools/mission-keeper/config.json` (under `$AI_DEV_TOOLS_CONFIG_HOME` or `$XDG_CONFIG_HOME/ai-dev-tools` when set). Every key has a built-in default, so it holds only what differs. Read [references/configuration.md](references/configuration.md) for every key, the questions to ask at setup (which CLI, which model, how often to check) and a worked example. The SessionStart hook offers setup when the file is absent. With the user's consent, run `mission-keeper init`, then edit `config.json` yourself with their answers and run `mission-keeper doctor`. For presets, replace `example-model-id` with a model ID or use `null` for the CLI default. A complete `checker.argv` can choose its own model. Use `paths` to confirm the config and data locations.

## What this tool is

The plugin's hooks fire after tool calls, on prompt submit and on stop. At most once per interval (10 minutes by default), and not within three minutes of a message from the person, one cheap model compares what the person typed with the newest activity. An alert needs an exact quote for each side; a script looks both up in the session log and drops alerts that are unproven or repeated. `ON TRACK` stays silent. Until the config exists the hooks do nothing.

- Config: `config.json` in the plugin's config folder, by default `~/.config/ai-dev-tools/mission-keeper/config.json` on Linux and macOS; `MISSION_KEEPER_CONFIG` or `--config` names another file
- Runs, sent alerts and errors: the plugin's data folder, by default `~/.local/share/ai-dev-tools/mission-keeper/` (`sessions/<id>/`, `runs/<id>/<time>/`, `evals/`)

## Cost

When the user asks what it costs, or sets it up, say:

- At most one check per `interval_min` (10 minutes) per active session, so at most 6 an hour; none while a session is idle.
- Each check makes one model call. The prompt is at most `budget_chars` (64,000 characters, about 16,000 tokens); a small model is enough.
- `run.json` in each run folder records the prompt size and the model calls of that check.

## Status

```sh
mission-keeper paths      # config, prompt, data folder
mission-keeper doctor     # tool, model, prompt and Copilot BYOK endpoint
```

Use `mission-keeper doctor --offline` when endpoint probes should be skipped. To show recent verdicts, list the newest run folders under `runs/` in the data folder and print each `verdict.md`. The adjacent `run.json` holds the timings. A `last-error` file in a session folder or the data folder holds the most recent hook failure. In Copilot CLI, a `pending-report` file in a session folder is an alert waiting for the session's next hook event.

## Stats and alert assessment

```sh
mission-keeper stats --json
mission-keeper assess ALERT_ID --relevance relevant --correction corrected
```

Use `stats` without `--json` for text. It reads local counts, timings, verdicts and delivery receipts and reports sample sizes and unknown outcomes. Later on-track checks show what the checker observed in the same session after delivery. Use the user's assessment to label a delivered alert from `stats`, with `relevant` or `false-alarm` and `corrected` or `not-corrected`.

When an alert arrives in your session, act on the quotes as it says. If the person tells you whether an alert was useful, record it with `assess`; don't rate alerts on your own.

`stats --since YYYY-MM-DD` counts one period only. Its `rated` line shows how many assessed alerts were useful and how many wrong, to decide whether to keep the monitor.

## Check now

```sh
mission-keeper check --transcript TRANSCRIPT.jsonl
```

Prints the verdict, then on stderr the run folder, the time, the prompt size and the model calls. The transcript is the session's JSONL log. In Copilot CLI it is `session-state/<session id>/events.jsonl` under `$COPILOT_HOME` (default `~/.copilot`). Ask the user for its path when you cannot find it. It exits 1 when the log contains neither a readable request nor an active goal.

## Evals

```sh
mission-keeper eval                 # all bundled cases once
mission-keeper eval --repeat 3 --only CASE1,CASE2
```

Evals call the configured models for every case (about 20 checks a round), so they cost money and time. Run them only when asked.

## Privacy

Every check sends session text, with common credential formats masked, to the provider of the chosen CLI. Mention this when the user enables or sets up the plugin.
