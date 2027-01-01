# session-analyzer changelog

## 0.3.1

- Restores Python 3.9+ compatibility, including trailing `Z` sync timestamps.

## 0.3.0

- After `sync`, rank repeated command failures by non-overlapping minutes before a changed command succeeded.

## 0.2.0

- Reports show each mirrored host’s sync time or incomplete coverage without exposing host names.

## 0.1.4

- Requires Python 3.12 or newer.

## 0.1.3

- Counts Codex and Pi guard refusals separately from tool failures and excludes Pi system messages and expanded skill instructions from prompt scoring.

## 0.1.2

- Keeps the exit code of failed Codex commands, so that timeouts and searches without a match are told apart from failures, counts prompts that are only an image in the daily numbers of Pi and Codex, and no longer lists a project for a Claude Code session that was only copied there.

## 0.1.1

- Indexes the rest of the archive when a tool call in it has no name, instead of stopping.

## 0.1.0

- Shows which commands waste time, fail or are refused, how agents reacted, which working rules they broke, what fills their context and what Claude Code's lost prompt cache costs, along with session quality numbers from archived Claude Code, Pi, Codex, Copilot CLI and OpenCode sessions.
