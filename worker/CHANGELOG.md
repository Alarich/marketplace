# worker changelog

## 0.1.5

- Restores Python 3.9+ compatibility for the check and evaluation scripts.

## 0.1.4

- The check and evaluation scripts now require Python 3.12 or newer.

## 0.1.3

- The worker's text again covers Claude Code's harness, sending and deleting, and long conversations, in short words, and it tells the worker to keep changes made by others.

## 0.1.2

- The worker's text is a quarter as long, and `check instructions` now tells what is new in Claude Code's own instructions instead of comparing a copy.

## 0.1.1

- The worker no longer gets your own rules and reads the project's instructions itself before it changes something.

## 0.1.0

- Adds a lean subagent that does delegated file, shell and web work with about a third of the starting context of general-purpose, plus a check against Claude Code's own instructions and evals for when it is chosen and how well it works.
