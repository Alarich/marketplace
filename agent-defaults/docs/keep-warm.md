# Keeping waiting subagents cached

Claude Code keeps a subagent's prompt cache for 5 minutes. A subagent that waits longer for a build pays to have its whole context written again. The cache of the main agent can last an hour, so only subagents are covered.

`hooks/keep-warm` runs `scripts/keep_warm.py` on two events.

| Event | What happens |
| --- | --- |
| A subagent runs a Bash command with a timeout over 4 minutes | The timeout becomes 4 minutes. Claude Code does not kill the command then, it moves it to the background, and the agent can stop and wait. |
| The commands of one reply together run for over 4 minutes | Commands of one reply run one after another, so each one only gets what is left of the 4 minutes, counted from when the reply was written. With less than a minute left, a command is not run, and the agent is told to send it again in its next reply. |
| A subagent stops while its background command runs | The hook holds the stop. When the command ends, it lets go and the agent is woken as usual. After 4 minutes it asks whether the agent still waits. The answer is one short request, which renews the cache. |

## When it stops asking

- After 10 questions, about 40 minutes. The count starts again with each new background command.
- After the agent runs `echo cache-timer off`, which the question offers for waits longer than that. It also ends with the next background command. The agent is still woken when its command ends.
- When the agent has handed in its report, or its last message is longer than 50 words. That is a report, not a waiting message, so an agent that leaves a server running is not held up.

One rebuild costs about as much as 20 questions, so 10 of them never cost more than they save.

## Agents that the parent waits for

When the parent runs a subagent in the foreground, Claude Code kills the subagent's background commands as soon as it finishes, and nothing can wake it. The hook then gives it a command that waits up to 4 minutes for the output, to repeat until the job ends.

## Limits

- Claude Code stops a background command after its own limit, 30 minutes unless the agent sets a longer `timeout` with `run_in_background`, and 10 minutes for a command moved there in a `claude -p` session. The shorter foreground timeout makes a command reach that limit up to 6 minutes sooner.
- A message from the parent can reach a held subagent up to 4 minutes late.
- Only Bash commands count. Waiting in another tool, or a finished subagent that gets a new message much later, still loses the cache.
- Codex and Copilot CLI do not report background commands to hooks, so nothing happens there.

The state comes from the agent's own transcript. If that cannot be read, the agent stops as usual. Turn the hook off with the `keep_warm` option in `/plugin configure agent-defaults@ai-dev-tools`.
