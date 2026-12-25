# review-and-repair changelog

## 1.1.5

- Starts the same reviewers in Copilot CLI and Codex, or reviews in turn without subagents.

## 1.1.4

- Reviews the net local patch, even before the first commit, and validates repairs through `devtools/`.

## 1.1.3

- Excludes the current branch when searching for a branch diff base.

## 1.1.2

- Spawns the QA and UX reviewers as `review:qa-engineer` and `review:ux-reviewer`; claude.ai's org sync rejects agent names under 3 characters.

## 1.1.1

- Reviewers distinguish requested guarantees from agent-added coverage; simplification can question unrequested coverage without silently weakening required behavior.

## 1.1.0

- Auto-fixes a missing test only for behaviour the change introduces or changes, or a bug it fixes, and never one the project's own test guidance rules out.
- The brief tells reviewers the project's test guidance wins and that a test it rules out is not a finding; a missing authorization check or realistic input validation is still a finding.
- A missing test is auto-fixed only through the missing-tests rule, whatever its severity.
- Reviewers receive the project's `CLAUDE.md` as well as `AGENTS.md`.

## 1.0.0

- First versioned release. Reviews local work with parallel reviewer agents, auto-fixes clear issues and runs the validator.
