# mission-keeper

A second model tells the agent when you asked for something and it isn’t being done, with proof.

## Why

**Work in progress.** We’re [evaluating](ROADMAP.md) whether drift alerts help agents correct course.

## How it works

- A hook fires after tool calls, on each prompt and when the agent stops. It runs a check at most once per interval, 10 minutes by default, per main-thread session, and never within three minutes of a message from you. Subagent events are skipped.
- One cheap model gets what you typed (the `/goal` and your messages), the newest activity, its own earlier alerts and what the agent answered. Known credential formats are masked first.
- It answers `ON TRACK`, or names one gap with two exact quotes: your words, and what the agent wrote or did.
- A script looks both quotes up in the session log. An alert whose quotes aren’t there is dropped. So is a repeat, and one that you overtook with a new message.
- The agent gets the quotes with their time and log line. It is told to act if your words settle the matter, or to quote the later message that changes it.

It works in Claude Code (a background hook wakes the agent) and GitHub Copilot CLI 1.0.x (a detached check, delivered on the next tool call, prompt or stop). See [implementation details](docs/how-it-works.md).

### Cost

- One model call per check, at most 6 an hour per session by default, none while a session is idle.
- The prompt is at most 64,000 characters (about 16,000 tokens). With a small model at $0.10 per million input tokens that is about $0.002 a check. In our replays small models found about as much as large ones.

## Install

Claude Code

```text
/plugin marketplace add https://github.com/alarich/marketplace
/plugin install mission-keeper@ai-dev-tools
```

GitHub Copilot CLI

```sh
copilot plugin marketplace add https://github.com/alarich/marketplace
copilot plugin install mission-keeper@ai-dev-tools
```

Register the marketplace once per client. Start a new session after installation.

The checks need one model CLI, `copilot`, `claude` or `codex`, installed and signed in. `mission-keeper` below means `<plugin root>/bin/mission-keeper`.

## Usage

The hooks run on their own in every session where the plugin is enabled. The `mission-keeper` skill shows status, runs `doctor`, runs a check on demand and runs evals.

- `init` and `paths` show setup and locations. `status` shows recorded failures and model backoff. `doctor --offline` adds setup diagnostics without provider probes.
- `check --transcript FILE [--session ID]` runs one check now and prints the verdict, then on stderr the run directory, time and prompt size.
- `stats [--since YYYY-MM-DD] [--json]` summarizes retained checks, durations, alerts and later verdicts. `assess ALERT_ID --relevance relevant --correction corrected` records your judgment for a delivered alert listed by `stats`.
- `eval [--cases DIR] [--repeat N] [--only NAME,...]` runs the synthetic eval cases through the configured models. It calls real models, so it is not part of `devtools/validate`. Details: [docs/evals.md](docs/evals.md).
- `hook`, `hook-notice` and `hook-worker` are what the plugin's hooks call.

## Configuration

The hooks require a config and stay off while `checker.model` is the `example-model-id` placeholder. A working `checker.argv` can run without `checker.model`, and a preset checker uses the CLI default when its model is `null`. If the config is missing, the SessionStart hook asks about setup. On consent it asks which CLI and model to use and how often to check, then runs `init`, saves the answers and runs `doctor`.

```sh
mission-keeper init      # config from built-in defaults, data folder (0700); --force overwrites
mission-keeper doctor    # config path, keys set, tool, model, prompt, what is still needed
```

Config lookup uses `--config`, then `MISSION_KEEPER_CONFIG`, then `<config home>/mission-keeper/config.json`. By default the config home is `~/.config/ai-dev-tools`. `paths` shows the resolved config and data locations. `init` sets `tool` to the first of `copilot`, `claude` and `codex` it finds and `checker.model` to the placeholder `example-model-id`; replace that. Every key, budgets, `argv` overrides, models behind a local proxy and a worked example: [skills/mission-keeper/references/configuration.md](skills/mission-keeper/references/configuration.md).

**Each check sends an extract of the session to the chosen CLI's provider.** Masking catches common key formats, not every secret. Enable the plugin only where that is acceptable.

## Data

The data folder is `~/.local/share/ai-dev-tools/mission-keeper/` by default. It holds session text, so never publish it. A data folder inside the marketplace checkout is refused.

- `runs/<session>/<time>-<suffix>/` keeps one check: `prompt.md`, `verdict.md` and `run.json`.
- `sessions/<session>/` holds the clock, the lock, the alerts sent so far and `last-error`.

Folders are owner-only (0700). Mission Keeper retains check history and local checker sessions across Claude Code, Codex and Copilot CLI. New metrics files hold only outcome labels and timings. See [what stats measures](docs/how-it-works.md#effectiveness-metrics) and the [full data layout](docs/how-it-works.md#outputs-and-cleanup).

## Limits

- The quotes are proven, the conclusion is not: it is one small model’s reading of an extract, and it varies between runs.
- It compares the session with what you typed. It doesn’t read project files, so rules in `AGENTS.md` or a plan don’t count.
- Provider failures can trigger [backoff and optional model fallback](docs/how-it-works.md#failure-modes). After three consecutive unsuccessful checks a session can show one health notice.
- Codex has no empty tool list; its shell tools are disabled and its sandbox is read-only.
- In Copilot CLI an alert waits for the next event and is dropped after two check intervals.

## Development

Run `devtools/validate --plugin mission-keeper` from the marketplace root. Run `devtools/validate` before handoff.
