# worker

A lean subagent for the work your agent hands over.

## Why

Claude Code starts each `general-purpose` subagent with the descriptions of all your skills and with your MCP tools. In the author's sessions that was about 24,000 of 33,000 tokens, sent again with every step, while 12 of 663 subagents ever used a skill.

## How it works

The plugin adds one agent, `worker:worker`. Its description tells the main agent to prefer it.

- **It keeps** files, the shell, the web, tools loaded on demand such as Monitor.
- **It leaves out** your own rules, which are written for the agent you talk to, and the skill list, MCP tools and subagents of its own. A job that needs one of these goes to `general-purpose`, which stays as it is.
- **It carries Anthropic's instructions for subagents**, such as reporting failures as they are and not taking irreversible steps. Claude Code drops them for an agent with instructions of its own, so the worker holds a copy. `scripts/check` says when the copy is out of date.
- **Two short paragraphs of its own** say what it lacks, and tell it to read the project's `CLAUDE.md` or `AGENTS.md` before it changes something, because Claude Code can only leave out your rules and the project's together.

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

`check instructions` compares the copy with the instructions in your newest sessions. `check start` starts a worker against a stand-in for the API and looks at what it is sent.

The evals call models on your account. [Evals](docs/evals.md) says what they cover and when to run which:

```sh
claude plugin eval worker --tag routing --scaffold --trust-plugin --allow-tools Bash Write Edit
worker/scripts/compare    # the same jobs with the worker and with general-purpose
```

## Configuration

The plugin has none. Another agent with the same name in `~/.claude/agents/` does not replace it, because plugin agents have the plugin's name in front.

## Data

The plugin stores nothing. `scripts/check` reads the instructions of recent subagents in `~/.claude/projects/` and sends nothing anywhere. Eval results go to `worker/evals/results/`, which Git ignores.

## Limits

- Only for Claude Code. Copilot CLI and Codex start their subagents differently.
- The saving is large for short jobs and small for long ones, where the work itself fills the context.
- The copied instructions are for Opus, Sonnet and Fable. Haiku gets five more paragraphs from Claude Code, about when to ask the user. The worker leaves them out, because it can't ask.
- If a job turns out to need a skill or an MCP tool, the worker does the rest and says what is missing.

## Development

Run `devtools/validate --plugin worker` from the marketplace root. `tests/worker/` tests the scripts and proves that the graders accept right answers and refuse wrong ones.
