# agent-defaults

General working rules for coding agents, skills for splitting work and handling reviews, a guard against foreground waits, and a hook that keeps waiting subagents cached, for Claude Code, Copilot CLI, Codex and Pi.

## Why

Agents like to run `sleep 120; tail build.log`. That holds the turn when the job has already ended, and looks too early when it has not. The guard checks for these waits before the shell starts.

## How it works

**Timer guard.** The hook blocks foreground sleeps of 10 seconds or more, or 60 seconds after work such as starting a server. It also blocks polling loops, blocking `flock` calls and `tail --pid` in follow mode. Use a background job and let a notification wake the agent, or check once and move on.

Nonblocking locks, lock waits under 60 seconds and polling with a `timeout` of at most 60 seconds are allowed. See [docs/timer-guard.md](docs/timer-guard.md) for examples and client details.

**Warm subagents.** Claude Code only. A subagent loses its prompt cache after 5 minutes, so one that waits for a build pays for its whole context again. A hook moves its long commands to the background after 4 minutes and then asks it every 4 minutes, up to 10 times, whether it still waits. For longer waits the agent turns the questions off. See [docs/keep-warm.md](docs/keep-warm.md).

**Worktree cleanup.** Off by default. Once a day, starting a session removes this repository's merged branches and its merged, clean and unused git worktrees, and names old ones that still hold work. Turn it on with `git config --global agentDefaults.cleanWorktrees true`. Exact rules are in [docs/worktree-cleanup.md](docs/worktree-cleanup.md).

**Rules.** [rules.md](rules.md) defines scope, approval, validation, delegation and delivery. No client loads instructions from inside a plugin, so a command puts them in your user-level instructions. Nothing is installed until you ask.

**Machine setup.** One command installs the rules, this plugin, OpenSpec and a list of external skills for every client. It checks each download against a locked hash. See [docs/agent-setup.md](docs/agent-setup.md).

**Delegation.** The `delegate-work` skill tells an agent when to hand work over, to which model and machine, and how to check the result. It names the author's subscriptions, so adapt a copy.

**Pull request reviews.** The `pull-request-review` skill tells an agent how to work with the author's automatic reviewer, which is not part of this plugin.

## Install

Claude Code

```text
/plugin marketplace add https://github.com/alarich/marketplace
/plugin install agent-defaults@ai-dev-tools
```

GitHub Copilot CLI

```sh
copilot plugin marketplace add https://github.com/alarich/marketplace
copilot plugin install agent-defaults@ai-dev-tools
```

Codex. It skips a plugin's hooks until you trust them, so open `/hooks` in a session afterwards. It asks again when an update changes them.

```sh
codex plugin marketplace add https://github.com/alarich/marketplace
codex plugin add agent-defaults@ai-dev-tools
```

Pi, from a clone, because Pi installs a package from a folder or a whole repository:

```sh
git clone https://github.com/alarich/marketplace
pi install "$PWD/marketplace/agent-defaults"
```

To do all of this at once, with the rules and external skills, run `agent-defaults/bin/agent-setup install` from a clone on each machine. Register the marketplace once per client. Start a new session after installation. Python commands require Python 3.9 or newer as `python3`.

## Usage

From a trusted checkout on a POSIX machine, run `agent-defaults/bin/agent-setup sync --eval` to install this release in every detected CLI and run two paid probes per client. Omit `--eval` for local checks alone. Use `agent-defaults/bin/agent-setup doctor` to check without installing. See [client details and limitations](docs/agent-setup.md#sync-and-check).

The guard needs no commands. To add the rules, ask the agent to install the agent-defaults rules, or run the command from a clone:

```sh
agent-defaults/bin/agent-defaults install claude   # or copilot, codex, pi, opencode, agy
agent-defaults/bin/agent-defaults status
agent-defaults/bin/agent-defaults uninstall claude
```

Without a name, each command covers every client that has a home folder on this machine.

| Client | Where the rules go |
| --- | --- |
| Claude Code | `~/.claude/rules/agent-defaults.md` |
| Copilot CLI | `~/.copilot/instructions/agent-defaults.instructions.md` |
| Codex | a marked block at the end of `~/.codex/AGENTS.md` |
| OpenCode | `~/.config/opencode/AGENTS.md` |
| Antigravity CLI | `~/.gemini/AGENTS.md` |
| Pi | a marked block at the end of `~/.pi/agent/AGENTS.md`, or in `AGENTS.override.md` or `CLAUDE.md` if you use that |

Text outside the block is never changed. Running `install` again updates the block. The command leaves a block that you edited alone, and a file that is a symlink. When a plugin update brings newer rules, a SessionStart hook has the agent ask whether to install them.

Run `uninstall` before you remove the plugin.

## Configuration

There is no configuration file. Worktree cleanup is a git setting. The command follows `CLAUDE_CONFIG_DIR`, `COPILOT_HOME`, `CODEX_HOME` and `PI_CODING_AGENT_DIR`.

Claude Code has two options. `keep_warm` is on by default. `deny_permission_prompts` is off. When it is on, the plugin refuses every permission prompt and tells the agent to find a way that needs none. It suits unattended sessions. Change them with `/plugin configure agent-defaults@ai-dev-tools`.

## Data

The guard reads the command, and the warm-up reads the subagent's transcript. Both store nothing. Worktree cleanup keeps two small files in the repository's `.git` folder. The commands write the files named above and in the setup guide. The skill's `quota` script reads local usage records, may send one short test request to Copilot, and remembers a used-up quota in `~/.cache/delegate-work/`.

## Limits

- The guard is a reminder, not a security boundary. A sleep inside a script file, an `if` block or `ssh` is not seen.
- Codex has its own `clock.sleep` tool and timers inside its JavaScript tool. The guard leaves both alone. `clock.sleep` ends early when you send a message.
- In Claude Code the guard covers the Bash tool, not the PowerShell tool.
- Codex reads only one global file. If `~/.codex/AGENTS.override.md` exists, the installer uses that file.
- Built-in Claude Code agents such as Explore and Plan skip user instructions.

## Development

Run `devtools/validate --plugin agent-defaults` from the marketplace root. `scripts/timers.py` decides, and `tests/agent-defaults/` lists every case. All six clients run the same `hooks/timer-guard`.
