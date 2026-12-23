---
name: mission-keeper
description: Inspect and run mission-keeper, the monitor that has a second model check a session against what the person asked for and the project's plan documents. Use when the user asks about setup, status, recent verdicts, effectiveness stats, rating a delivered alert, checking the current session, or running evals.
---

# mission-keeper: plan-adherence monitor

## Running the tool

`mission-keeper` in the commands below means the executable `${CLAUDE_PLUGIN_ROOT}/bin/mission-keeper`. If that variable appears unexpanded, the plugin root is the folder two levels above this skill's real folder, after resolving symlinks such as `.agents/skills/<name>` (`<plugin root>/skills/mission-keeper/`). Use the full path unless `command -v mission-keeper` already finds it.

## Readiness check

Start with local checks:

```sh
mission-keeper doctor --offline
mission-keeper status
```

Use `status` for the recorded failure streak, reason and backoff end. For quota or model availability failures, discuss optional ordered `checker.fallback_models` and `triage.fallback_models` with the user before editing config. Alternates can cost money. For a missing executable, check PATH in the harness environment. Run online `doctor` when checking Copilot BYOK connectivity.

## Setup and configuration

The config is `~/.config/ai-dev-tools/mission-keeper/config.json` (under `$AI_DEV_TOOLS_CONFIG_HOME` or `$XDG_CONFIG_HOME/ai-dev-tools` when set). Every key has a built-in default, so it holds only what differs. Read [references/configuration.md](references/configuration.md) for every key, the questions to ask at setup (which CLI, which model per stage, how often to check) and a worked example. The SessionStart hook offers setup when the file is absent. With the user's consent, run `mission-keeper init`, then edit `config.json` yourself with their answers and run `mission-keeper doctor`. For presets, replace `example-model-id` with a model ID or use `null` for the CLI default. A complete `checker.argv` can choose its own model. Use `paths` to confirm the config and data locations.

## What this tool is

The plugin's hooks fire after tool calls, on prompt submit and on stop. At most once per interval (10 minutes by default) they run a check: a cheap triage model picks the plan documents and earlier session activity that matter, and the checker model judges the request, those pieces and the newest activity. An on-track verdict stays silent. Drift is reported into the session as monitor advice, not as the person's words. Until the config exists the hooks do nothing.

- Config: `config.json` in the plugin's config folder, by default `~/.config/ai-dev-tools/mission-keeper/config.json` on Linux and macOS; `MISSION_KEEPER_CONFIG` or `--config` names another file
- Runs, cached triage choices and errors: the plugin's data folder, by default `~/.local/share/ai-dev-tools/mission-keeper/` (`sessions/<id>/`, `runs/<id>/<time>/`, `evals/`)

## Cost

When the user asks what it costs, or sets it up, say:

- At most one check per `interval_min` (10 minutes) per active session, so at most 6 an hour; none while a session is idle.
- Each check makes one checker call, plus one triage call when the goal changed or the person sent a message since the last one. So one or two model calls per check.
- The checker prompt is at most `budget_chars` (40,000 characters, about 10,000 tokens) and `budget_bytes` (80,000); a short session sends about 6,000 characters. The triage prompt is at most 16,000 characters, to the small model.
- `run.json` in each run folder records the prompt size and the model calls of that check.

## Status

```sh
mission-keeper paths      # config, prompts, data folder, plan files
mission-keeper doctor     # tool, models, prompts and Copilot BYOK endpoint
```

Use `mission-keeper doctor --offline` when endpoint probes should be skipped. To show recent verdicts, list the newest run folders under `runs/` in the data folder and print each `verdict.md`. The adjacent `run.json` holds the timings. A `last-error` file in a session folder or the data folder holds the most recent hook failure. In Copilot CLI, a `pending-report` file in a session folder is a verdict waiting for the session's next hook event.

## Stats and alert assessment

```sh
mission-keeper stats --json
mission-keeper assess ALERT_ID --relevance relevant --correction corrected
```

Use `stats` without `--json` for text. It reads local counts, timings, verdicts and delivery receipts and reports sample sizes and unknown outcomes. Later on-track checks show what the checker observed in the same session after delivery. Use the user's assessment to label a delivered alert from `stats`, with `relevant` or `false-alarm` and `corrected` or `not-corrected`.

## Check now

```sh
mission-keeper check --transcript TRANSCRIPT.jsonl --project . [--plan PLAN.md]
```

Prints the verdict, then on stderr the run folder, the chosen plan documents and earlier activity, the timings, the prompt size and the model calls. The transcript is the session's JSONL log. In Copilot CLI it is `session-state/<session id>/events.jsonl` under `$COPILOT_HOME` (default `~/.copilot`). Ask the user for its path when you cannot find it. It exits 1 when the log contains neither a readable request nor an active goal.

## Evals

```sh
mission-keeper eval                 # all bundled cases once
mission-keeper eval --repeat 3 --only CASE1,CASE2
```

Evals call the configured models for every case (about 20 checks a round), so they cost money and time. Run them only when asked.

## Privacy

Every check sends session and project text to the provider of the chosen CLI. Mention this when the user enables or sets up the plugin.
