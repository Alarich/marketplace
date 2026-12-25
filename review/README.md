# review

Code review skills for GitHub pull requests, GitLab merge requests, local work and folders.

## Why

Problems are cheaper to fix before they merge.

## How it works

Each skill reviews a pull/merge request ("request") or your local changes. The skills read requests and post nothing to them.

- **`review`** gives the change to one independent reviewer. It traces each changed outcome from the requirement to the first code that relies on it. Your session then checks the serious and disputed findings.
- **`review-hard`** uses three independent reviewers, each with its own method: *Recovery* starts from the state that must survive a restart, *Round Trip* follows a value through storage and back, and *Remove a Step* lets one step fail while the next still runs.
- **`review-and-repair`** picks specialist reviewers by what changed, and fixes what is clear-cut.
- **`review-evaluate`** compares review skills, models or clients on frozen cases.

`review` and `review-hard` rate findings from P0 (stop the release) to P3 (small), link the evidence and save a report. They come from [review-skills](https://github.com/Alarich/review-skills). Without a subagent tool they stop and say so.

The provider comes from the repo's remote: `github.com`, or a host `gh` is logged in to, uses `gh`; otherwise a host `glab` is logged in to uses `glab`. A request URL selects its own repository. Without a provider CLI, the review skills can compare a named branch to a locally available base. A local review includes unpushed commits when its base is available. A target can be a request number, a request URL, a branch, a ticket key, or `self`/`local`. A ticket is fetched only when the Atlassian MCP or the `jira` CLI is available. OpenSpec artifacts are reviewed only in repos that use OpenSpec.

In `review-and-repair`, each reviewer receives the patch for its scope, including removals. Each agent is a persona: what it looks at and how it investigates. It reads files directly, cites `file:line`, stays read-only and never spawns agents. It carries no skill rules. The spawning skill passes the scope rules, severity scale, calibration and output format in the prompt. Claude Code offers each as the agent type `review:<name>`. In a client without these types, the skill gives a general subagent the same persona file from `agents/`. With no subagents at all, your session does the reviews one after another and the report says so.

| Agent | Model | Focus |
|-------|-------|-------|
| `architect` | opus (effort high) | Security, performance, conventions, error handling, architecture, backwards compatibility |
| `analyst` | opus | Requirements coverage, business logic, missing functionality, over-engineering |
| `qa-engineer` | opus | Test coverage and quality, edge cases, negative tests, regression risk |
| `security` | opus (effort high) | Auth, injection, secrets, crypto, data exposure in changed code |
| `plan-analyst` | opus | Unasked questions in a plan (proposal, design, tasks) |
| `simplifier` | opus | Code smells and inefficiency in new code |
| `compat` | sonnet | Consistency across call sites, imports, interface contracts, existing tests |
| `ux-reviewer` | sonnet | CLI ergonomics, error messages, output and naming consistency |
| `data-model` | sonnet | Schema correctness, migration safety, data lifecycle |
| `api-design` | sonnet | Endpoint conventions, payload consistency, validation, idempotency |
| `operations` | sonnet | Config, deployment impact, resources, observability, rollback |
| `spec-drift` | sonnet | Behavioural differences between original intent and implementation |

`review-and-repair` selects from these by changeset tier and signals. Ad-hoc reviewers are general subagents with an inline persona.

### Cost

In Claude Code, the agents above run on their own models, whatever model your session uses. The reviewers of `review` and `review-hard` run on your session's model unless you name one.

| Skill | Agents per run |
|-------|----------------|
| `review` | 1 |
| `review-hard` | 3 |
| `review-and-repair` | Light (1-4 files): one round of 2 opus agents. Standard and Deep: 3-4 opus base agents plus signal-selected specialists (sonnet, or opus for security and plan-analyst), typically 4-8 per round; up to 4 rounds when a round finds 10 or more issues; then 1 sonnet spec-drift agent. |

## Install

Claude Code

```text
/plugin marketplace add https://github.com/alarich/marketplace
/plugin install review@ai-dev-tools
```

GitHub Copilot CLI

```sh
copilot plugin marketplace add https://github.com/alarich/marketplace
copilot plugin install review@ai-dev-tools
```

Codex

```sh
codex plugin marketplace add https://github.com/alarich/marketplace
codex plugin add review@ai-dev-tools
```

Register the marketplace once per client. Start a new session after installation.

For requests, install and log in to `gh` (GitHub) or `glab` (GitLab).

## Usage

| Skill | What it does |
|-------|--------------|
| `review` | Report-only review for everyday changes, by one independent reviewer. |
| `review-hard` | Report-only review for complex or high-risk changes, by three independent reviewers. |
| `review-and-repair` | Reviews local work with a signal-selected set of agents, auto-fixes clear issues, runs the project's `devtools/` validator, and checks spec drift. Runs when asked for a review that fixes, or as another workflow's review step. Does not commit. |
| `review-evaluate` | Runs matched trials of review skills or models on frozen cases, grades each claim and reports quality and cost. |

## Configuration

Review has no plugin config file. The skills use the repository’s remote and the provider CLI’s existing login. A request URL selects its own provider and repository. Give the agent a request, branch, ticket key or local-work target when you start a review.

## Data

The skills read diffs and request context through the provider CLI. `review` and `review-hard` save each report under `~/.local/share/ai-dev-tools/review/` and show the findings in the session. `review-and-repair` can edit the local working tree.

## Limits

Request review depends on the provider CLI's access. Ticket context depends on the Atlassian MCP or `jira` CLI, and OpenSpec review depends on artifacts in the repository.

## Development

Run `devtools/validate --plugin review` from the marketplace root. Keep the reviewer personas in `agents/` and the workflow instructions in `skills/`. Update the affected skill's changelog when its behavior changes.
