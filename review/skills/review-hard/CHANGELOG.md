# review-hard changelog

## 2.0.0

- Uses three independent reviewers with their own methods (Recovery, Round Trip, Remove a Step), reports P0–P3 findings with evidence in a saved report, and can review a folder.

## 1.0.4

- Starts the same reviewers in Copilot CLI and Codex, or reviews in turn without subagents.

## 1.0.3

- Shares patches with reviewers, verifies merged diff bases and branch source repositories, and reviews local work before the first commit.

## 1.0.2

- Preserves the selected repository, branch and base through provider and local diff resolution.

## 1.0.1

- Spawns the QA reviewer as `review:qa-engineer`; claude.ai's org sync rejects agent names under 3 characters.

## 1.0.0

- First versioned release. Four-agent, report-only deep review of a GitLab MR or local work.
