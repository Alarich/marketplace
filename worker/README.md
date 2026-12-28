# worker

A lean subagent for the work your agent hands over.

## Why

Claude Code starts each `general-purpose` subagent with the descriptions of all your skills and with your MCP tools. In the author's sessions that was about 24,000 of 33,000 tokens, sent again with every step, while 12 of 663 subagents ever used a skill.

## How it works

The plugin adds one agent, `worker:worker`. Its description tells the main agent to prefer it.

- **It keeps** files, the shell, the web, tools loaded on demand such as Monitor.
- **It leaves out** your own rules, which are written for the agent you talk to, and the skill list, MCP tools and subagents of its own. A job that needs one of these goes to `general-purpose`, which stays as it is.
- **Its own text is short**: the parts of Claude Code's instructions that a subagent needs, in fewer words, and how to work and report when nobody can answer. In tests, Opus and Sonnet did as well with it as with the full instructions. It also tells the worker to read the project's `CLAUDE.md` or `AGENTS.md` before it changes something, because Claude Code can only leave out your rules and the project's together.

## Install

Claude Code

```text
/plugin marketplace add https://github.com/alarich/marketplace
/plugin install worker@ai-dev-tools
```

Register the marketplace once per client. Start a new session after installation.

## Usage

Work as before. To choose it yourself, say "use a worker".

After an update of Claude Code, run the free check. It calls no model:

```sh
worker/scripts/check
```

`check instructions` says what is new in Claude Code's own instructions for subagents, so that you can decide whether the worker needs it. `check reviewed` remembers that you looked. `check start` starts a worker against a stand-in for the API and looks at what it is sent.

The evals call models on your account. [Evals](docs/evals.md) says what they cover and when to run which:

```sh
claude plugin eval ./worker --tag routing --scaffold --trust-plugin --allow-tools Bash Write Edit
worker/scripts/compare    # the same jobs with the worker and with general-purpose
```

## Configuration

The plugin has none. Another agent with the same name in `~/.claude/agents/` does not replace it, because plugin agents have the plugin's name in front.

## Data

The plugin stores nothing. `scripts/check` reads the instructions of recent subagents in `~/.claude/projects/` and sends nothing anywhere. Eval results go to `worker/evals/results/`, which Git ignores.

## Limits

- Only for Claude Code. Copilot CLI and Codex start their subagents differently.
- The saving is large for short jobs and small for long ones, where the work itself fills the context.
- The text is tested with Opus and Sonnet. Haiku may need more guidance.
- If a job turns out to need a skill or an MCP tool, the worker does the rest and says what is missing.

## Development

Run `devtools/validate --plugin worker` from the marketplace root. The scripts require Python 3.12 or newer. `tests/worker/` tests them and proves that the graders accept right answers and refuse wrong ones.
