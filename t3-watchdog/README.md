# t3-watchdog

T3 Code-only zero-LLM tripwire monitor and lazy per-project Driver dispatcher for long unattended runner threads.

## Why

Long unattended T3 Code runner threads preserve prompt cache and throughput, so splitting them into short waves hurts productivity. The real failures are occasional stalls, runaway turns, queue pileups, repeated command failures, branch collisions, host memory pressure, and multi-hour goal drift. Always-on language-model monitors waste quota and can interrupt healthy work. This plugin stays completely silent outside T3 Code and uses zero tokens when healthy runs keep making progress.

## How it works

- `detect` checks five non-secret T3 Code environment variable names (`T3CODE_THREAD_ID`, `T3_ACP_MCP_ENDPOINT`, `T3_ACP_MCP_NODE`, `T3CODE_DESKTOP_HOST_SCOPE`, `T3CODE_LISTENER_OWNER`) and never reads authorization secrets.
- The `SessionStart` hook (`hooks/t3-context-check`) exits silently with zero output and zero file reads outside T3 Code. Inside T3 Code, it speaks only when a local watchdog checkpoint exists and has gone stale.
- `scan` reads local `statev2.sqlite?mode=ro` (checked via `PRAGMA table_info`, falling back to `t3 thread list --json`), optional Linux SSH peers, local capacity (or an optional `capacity_command`), and `t3 usage limits`. It evaluates eight rules: `runaway_turn`, `spinning_wheels`, `queue_or_cancel_pileup`, `repeat_failure_loop`, `repo_collision`, `host_pressure`, `goal_drift_checkpoint`, and `interrupted_followup_missing`.
- When zero rules fire, nothing wakes a model or sends a notice. Verifiable progress resets strikes, cooldowns, and escalation markers even on quiet sweeps.
- `dispatch` creates at most one read-only Driver thread per canonical project in `--local` mode (`[Watchdog Driver] <project>`), reuses it across sibling threads, switches idle Drivers with `t3 thread configure` on quota fallback, reconciles timed-out launches (`t3 thread list`) and timed-out wakes (`t3 thread show` marker check), and routes `host_pressure` and 2-strike escalations to an optional `notifier_command`.

See [docs/architecture.md](docs/architecture.md) for rule definitions, security boundaries, scheduling, and rollback.

## Install

Use Python 3.9 or newer as `python3`.

Claude Code

```text
/plugin marketplace add https://github.com/alarich/marketplace
/plugin install t3-watchdog@ai-dev-tools
```

GitHub Copilot CLI

```sh
copilot plugin marketplace add https://github.com/alarich/marketplace
copilot plugin install t3-watchdog@ai-dev-tools
```

Codex

```sh
codex plugin marketplace add https://github.com/alarich/marketplace
codex plugin add t3-watchdog@ai-dev-tools
```

Register the marketplace once per client and start a new session.

`t3-watchdog` below means `<plugin root>/bin/t3-watchdog`.

## Usage

```sh
t3-watchdog detect
t3-watchdog paths
t3-watchdog doctor
t3-watchdog run --dry-run --json
t3-watchdog run --json
t3-watchdog report
t3-watchdog watchdog
```

- Run `t3-watchdog detect` first; it exits `0` inside T3 Code and `1` outside.
- `run --dry-run` performs zero state writes, zero T3 thread mutations, and zero notifications.
- `report` is read-only and prints `no sweep data yet` before the first live sweep.
- `watchdog` exits non-zero when the latest live sweep checkpoint is missing or older than `watchdog_grace_minutes`.

## Configuration

`t3-watchdog` works from built-in local-only code defaults without a config file. Optional settings live at `~/.config/ai-dev-tools/t3-watchdog/config.json` (overridable via `AI_DEV_TOOLS_CONFIG_HOME`, `XDG_CONFIG_HOME`, or `--config PATH`). Run `t3-watchdog init` to materialize defaults; unknown keys emit a one-line warning without failing. See [skills/t3-watchdog/references/configuration.md](skills/t3-watchdog/references/configuration.md) for every key and a synthetic worked example.

## Data

All runtime state stays outside the repository under `~/.local/share/ai-dev-tools/t3-watchdog/` (overridable via `AI_DEV_TOOLS_DATA_HOME` or `XDG_DATA_HOME`):

```text
~/.config/ai-dev-tools/t3-watchdog/config.json
~/.local/share/ai-dev-tools/t3-watchdog/watchdog-state.json
~/.local/share/ai-dev-tools/t3-watchdog/watchdog.lock
~/.local/share/ai-dev-tools/t3-watchdog/logs/
```

The CLI refuses `--data-dir` or `--output` paths resolving inside the marketplace checkout.

## Limits

- Outside T3 Code, the startup hook produces no output and `detect` exits `1`; CLI commands remain usable with explicit local flags unless `--require-t3` or `require_t3_context: true` is set.
- `allow_hard_interrupt` defaults to `false` so Drivers use `mode: "queue"` until you opt in after a shadow soak.
- Notifications are skipped cleanly when `notifier_command` is unset (`null`).
- SQLite projection tables are internal to T3 Code; schema mismatches degrade gracefully to `t3 thread list` and disable hard-runaway rules rather than firing false alarms.
- Peer SSH collection requires non-interactive SSH access to configured Linux hosts; unreachable peers are recorded as degraded and skipped for that sweep.

## Development

Run `devtools/validate --plugin t3-watchdog` from the marketplace root. Tests live in `tests/t3-watchdog/` and use synthetic SQLite databases and stubbed commands only.
