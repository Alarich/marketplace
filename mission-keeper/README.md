# mission-keeper

A second model checks the running session against your request and the project plan.

## Why

**Work in progress.** We’re [evaluating](ROADMAP.md) whether drift alerts help agents correct course.

## How it works

- A hook fires after tool calls, on each prompt and when the agent stops. It runs a check at most once per interval, 10 minutes by default, per main-thread session. Subagent events and malformed hook payloads are skipped.
- The script reads the session log and works out the goal without a model: the `/goal` text in Claude Code, otherwise everything you typed. Unreadable log entries are skipped.
- A cheap triage model gets an index: the request, a summary of the recent activity, the project's plan-like files (PLAN, HANDOFF, AGENTS, `openspec/changes/`, `docs/`) with their first lines, and the session's earlier activity in segments. It picks the documents and earlier segments that matter.
- The checker model gets the goal, your later guidance, the picked documents and their changes since the last successful check, the picked earlier activity and the most recent activity, within a fixed budget.
- An `ON TRACK` verdict stays silent and is only kept in the data folder. Any other verdict reaches the agent as a monitor's advice, marked as not coming from you.

Both stages use your chosen CLI (`copilot`, `claude` or `codex`). The presets keep local sessions and pass prompts on stdin so they stay out of `ps`.

It works in Claude Code (a background hook wakes the agent with the verdict) and GitHub Copilot CLI 1.0.x (a detached check; the verdict arrives on the next tool call, prompt or stop). See [implementation details](docs/how-it-works.md).

### Cost

- Checks run only while a session is active, at most once per `interval_min`: at most 6 an hour per session by default.
- Each check makes one checker call. Triage reuses its last answer while the project, goal and user guidance stay the same and its chosen files remain valid.
- The checker prompt is at most 40,000 characters and 80,000 bytes (about 10,000 tokens); a short session sends about 6,000 characters. The triage prompt is at most 16,000 characters, to the small model. Answers are capped at 20,000 and 4,000 characters.

## Install

Claude Code

```text
/plugin marketplace add /absolute/path/to/clone
/plugin install mission-keeper@ai-dev-tools
```

GitHub Copilot CLI

```sh
copilot plugin marketplace add /absolute/path/to/clone
copilot plugin install mission-keeper@ai-dev-tools
```

Register once per client. Replace the path with your local clone or, after publication, `alarich/marketplace`. Start a new session after installation.

The checks need one model CLI, `copilot`, `claude` or `codex`, installed and signed in. `mission-keeper` below means `<plugin root>/bin/mission-keeper`.

## Usage

The hooks run on their own in every session where the plugin is enabled. The `mission-keeper` skill shows status, runs `doctor`, runs a check on demand and runs evals.

- `init` and `paths` show setup and locations. `status` shows recorded failures and model backoff. `doctor --offline` adds setup diagnostics without provider probes.
- `check --transcript FILE [--project DIR] [--plan FILE] [--session ID]` runs one check now and prints the verdict, then on stderr the run directory, what was picked, timings, prompt size and model calls.
- `stats [--json]` summarizes retained checks, durations, alerts and later verdicts. `assess ALERT_ID --relevance relevant --correction corrected` records your judgment for a delivered alert listed by `stats`.
- `eval [--cases DIR] [--repeat N] [--only NAME,...]` runs the synthetic eval cases through the configured models. It calls real models, so it is not part of `devtools/validate`. Details: [docs/evals.md](docs/evals.md).
- `hook` and `hook-worker` are what the plugin's hooks call.

## Configuration

The hooks require a config and stay off while an active stage uses the `example-model-id` placeholder. A working `checker.argv` can run without `checker.model`, and a preset checker uses the CLI default when its model is `null`. If the config is missing, the SessionStart hook asks about setup. On consent it asks which CLI and models to use and how often to check, then runs `init`, saves the answers and runs `doctor`.

```sh
mission-keeper init      # config from built-in defaults, data folder (0700); --force overwrites
mission-keeper doctor    # config path, keys set, tool, models, prompts, what is still needed
```

Config lookup uses `--config`, then `MISSION_KEEPER_CONFIG`, then `<config home>/mission-keeper/config.json`. By default the config home is `~/.config/ai-dev-tools`. `paths` shows the resolved config and data locations. `init` sets `tool` to the first of `copilot`, `claude` and `codex` it finds and `checker.model` to the placeholder `example-model-id`; replace that. Every key, budgets, `argv` overrides, models behind a local proxy and a worked example: [skills/mission-keeper/references/configuration.md](skills/mission-keeper/references/configuration.md).

**Each check sends extracts of the session and project documents to the chosen CLI's provider.** Enable the plugin only where that is acceptable.

## Data

The data folder is `~/.local/share/ai-dev-tools/mission-keeper/` by default. It holds raw session and document text, so never publish it. A data folder inside the marketplace checkout is refused.

- `runs/<session>/<time>-<suffix>/` keeps one check: `prompt.md`, `verdict.md`, the triage prompt and output, and `run.json`.
- `sessions/<session>/` holds the clock, the lock, the triage cache, the document copies behind the diff and `last-error`.

Folders are owner-only (0700). Mission Keeper retains check history and local checker sessions across Claude Code, Codex and Copilot CLI. New metrics files hold only outcome labels and timings. See [what stats measures](docs/how-it-works.md#effectiveness-metrics) and the [full data layout](docs/how-it-works.md#outputs-and-cleanup).

## Limits

- The verdict is one model's opinion of an extract: the newest activity plus what the triage model picked. The agent is told to weigh it, not obey it.
- Provider failures can trigger [backoff and optional model fallback](docs/how-it-works.md#failure-modes). After three consecutive unsuccessful checks a session can show one health notice.
- Codex has no empty tool list; its shell tools are disabled and its sandbox is read-only.
- In Copilot CLI a verdict waits for the next event and is dropped after two check intervals.

## Development

Run `devtools/validate --plugin mission-keeper` from the marketplace root. Run `devtools/validate` before handoff.
