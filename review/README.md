# review

Code review skills for GitHub pull requests, GitLab merge requests and local work, backed by a set of read-only reviewer agents.

## Why

Problems are cheaper to fix before they merge.

## How it works

Each skill reviews a pull/merge request ("request") or your local changes. `review-hard` and `review-and-repair` spawn read-only reviewer agents; `review-and-repair` also fixes what is clear-cut. The skills read requests and post nothing to them.

The provider comes from the repo's remote: `github.com`, or a host `gh` is logged in to, uses `gh`; otherwise a host `glab` is logged in to uses `glab`. A request URL selects its own repository. Without a provider CLI, the review skills can compare a named branch to a locally available base. A local review includes unpushed commits when its base is available. A target can be a request number, a request URL, a branch, a ticket key, or `self`/`local`. A ticket is fetched only when the Atlassian MCP or the `jira` CLI is available. OpenSpec artifacts are reviewed only in repos that use OpenSpec.

In deep review and review-and-repair, each reviewer receives the patch for its scope, including removals. Each agent is a persona: what it looks at and how it investigates. It reads files directly, cites `file:line`, stays read-only and never spawns agents. It carries no skill rules. The spawning skill passes the scope rules, severity scale, calibration and output format in the prompt. Spawn one as `subagent_type: "review:<name>"`.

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

`review-hard` uses architect, analyst, qa-engineer and simplifier. `review-and-repair` uses all of them, selected by changeset tier and signals. Ad-hoc reviewers stay `general-purpose` with an inline persona.

### Cost

Agents run on the models above, whatever model your session uses.

| Skill | Agents per run |
|-------|----------------|
| `review` | None; one pass in your session. |
| `review-hard` | One round of 4 opus agents (3 when there are no requirements for the analyst). |
| `review-and-repair` | Light (1-4 files): one round of 2 opus agents. Standard and Deep: 3-4 opus base agents plus signal-selected specialists (sonnet, or opus for security and plan-analyst), typically 4-8 per round; up to 4 rounds when a round finds 10 or more issues; then 1 sonnet spec-drift agent. |

## Install

Claude Code

```text
/plugin marketplace add /absolute/path/to/clone
/plugin install review@ai-dev-tools
```

Register once per client. Replace the path with your local clone or, after publication, `alarich/marketplace`. Start a new session after installation.

Claude Code only: the skills spawn plugin agents by `subagent_type` and ask questions with `AskUserQuestion`. For requests, install and log in to `gh` (GitHub) or `glab` (GitLab).

## Usage

| Skill | What it does |
|-------|--------------|
| `review` | Quick single-pass, read-only review of a request (or `self`/`local` work). Findings by severity plus a verdict. No agents. |
| `review-hard` | Deep, report-only review by four agents (architect, analyst, qa, simplifier). High-severity findings are verified before the report. |
| `review-and-repair` | Reviews local work with a signal-selected set of agents, auto-fixes clear issues, runs the project's `devtools/` validator, and checks spec drift. Runs when asked for a review that fixes, or as another workflow's review step. Does not commit. |

## Configuration

Review has no plugin config file. The skills use the repository’s remote and the provider CLI’s existing login. A request URL selects its own provider and repository. Give the agent a request, branch, ticket key or local-work target when you start a review.

## Data

The skills read diffs and request context through the provider CLI. Findings appear in the session and the plugin keeps no separate report database. `review-and-repair` can edit the local working tree.

## Limits

Request review depends on the provider CLI's access. Ticket context depends on the Atlassian MCP or `jira` CLI, and OpenSpec review depends on artifacts in the repository.

## Development

Run `devtools/validate --plugin review` from the marketplace root. Keep the reviewer personas in `agents/` and the workflow instructions in `skills/`. Update the affected skill's changelog when its behavior changes.
