---
name: review-and-repair
version: 1.1.5
description: Reviews local work in progress (uncommitted changes plus the branch's commits and any GitHub pull request or GitLab merge request context) with parallel specialist reviewer agents, auto-fixes clear issues, runs the project's validator, escalates design trade-offs, and checks for spec drift. Use when the user explicitly asks for a review of their own work that also fixes what it finds (e.g. "review and repair", "review my changes and fix what you find"), or when another skill or workflow calls it as its review step between implementing and committing; the caller's workflow, including any commit, continues afterwards. Not for generic requests to clean up code or fix bugs that do not ask for a review. Does not commit. For a report-only review of a pull/merge request use review or review-hard.
argument-hint: "[additional context or focus instructions]"
---

# Review & Repair

Review all work from several independent angles, auto-fix what is clear, escalate design trade-offs, and detect drift from the original intent. The number of reviewers scales with changeset size, and the review repeats when many issues are found.

Always reviews local work. If the current branch has an open pull/merge request ("request" below) or related commits, they are pulled in for context. It reads the request only; it never posts to it.

Works with any language.

## Non-negotiables

- **Run the project validator.** Use the project's documented validation command under `devtools/`, or `devtools/validate` when none is documented. Run it after applying fixes (Step 5), unpiped. Read the full output and fix every failure your changes caused before finishing. Run other repository developer commands only through `devtools/`.
- **This skill does not commit.** It edits the working tree and reports. When it is done, control returns to the caller's workflow (Step 8).
- **Never block when nobody can answer.** See the next section.

## No user present

Treat the run as unattended when another skill or agent invoked this one, when running as a subagent or in a non-interactive session, or, in Claude Code, when `AskUserQuestion` is unavailable. Then:

- Never wait on a `[y/N]`, a question to the user, or between-round answers.
- Every "Needs Your Decision" item becomes an **unresolved** item: skip its fix, list it in the final output as unresolved, and continue to termination.
- Unresolved items are NOT project constraints. Do not tell later rounds to ignore them. If a later round flags one again, fold it into the existing unresolved item instead of counting it as new.
- Where a step below says to ask, take the fallback it names.

With a user present, ask with your client's question tool (`AskUserQuestion` in Claude Code), or in plain text if it has none.

## Step 1 — Gather the changeset

### 1.1 Pre-flight checks

If any git command is denied, ask the user once how to proceed (no user present: do not ask). If they decline, or nobody can answer, fall back to reviewing only files known from the current session. Note: `Git access unavailable — reviewing session-known files only.`

Run each command separately, not chained, so that simple read-only git commands can be auto-allowed:

1. `<git> rev-parse --is-inside-work-tree`. If not a repo: `Not a git repository. Nothing to review.` → stop.
2. `<git> branch --show-current`. If empty: detached HEAD, skip branch context, review only uncommitted changes.
3. `<git> rev-parse --verify HEAD`. If it fails, nothing is committed yet: run `<git> hash-object -t tree /dev/null` and use the empty tree ID it prints in place of `HEAD` in the `diff` commands below. There is no parent branch to find.
4. `<git> diff HEAD --name-only` and `<git> status --short`. If both are empty and the branch is main/master/develop, run `<git> rev-list --count @{upstream}..HEAD`. If it prints 0 or fails (no upstream): `No changes to review.` → stop.

### 1.2 Branch context

Each step is a separate tool call, with no chained pipes or loops.

1. If on a feature branch with commits, find the parent via nearest merge-base. Exclude the current branch from every candidate set. Check `main`/`master`/`develop` first, each as a local branch and as a remote-tracking one (such as `origin/main`), then other local branches. Leave out any of those other branches that already contains HEAD (`<git> merge-base --is-ancestor HEAD <candidate>` succeeds): it is a backup of this branch or stacked on it, not its parent. For each candidate, run `<git> merge-base HEAD <candidate>`, then `<git> rev-list --count <merge-base>..HEAD`. Smallest distance wins. Stop early when the answer is obvious. On main/master/develop with unpushed commits, use `<git> merge-base HEAD @{upstream}` as the base.
2. Run `<git> diff <merge-base> --` for the net tracked patch, including branch commits and current edits. With no branch base, use `<git> diff HEAD --` (or the empty tree ID before the first commit), and if the branch has commits, say that they were not reviewed because no parent branch was found. Add relevant untracked files from `git status --short`.
3. Request description, read-only. Take the host from `git remote get-url origin`.
   - **GitHub** when the host is `github.com` or `gh auth status --hostname <host>` succeeds: `gh pr list --head <branch> --json number,title,url,headRepository,headRepositoryOwner`, then `gh pr view <n> --json title,body,baseRefName`.
   - **GitLab** otherwise, when `command -v glab` finds it and the host is `gitlab.com` or `glab auth status --hostname <host>` succeeds: `glab mr list --source-branch=<branch>`, then `glab mr view <n>`.
   - Match a candidate's source repository and branch against the local branch's upstream or push remote. Compare the GitHub head repository owner and name or GitLab source project ID. Skip request metadata if there is no unique verified match.
   - Neither CLI available or logged in: continue without request context and note `No GitHub or GitLab CLI for <host>; request context skipped.`
4. Optional ticket: only when a ticket key is in the branch name and a Jira tool is available, fetch it read-only through the Atlassian MCP (a tool matching `mcp__*Atlassian*__getJiraIssue`, called with the key) or the `jira` CLI (`command -v jira`; `jira issue view <KEY> --plain`). Otherwise continue without it.

If the detected parent looks wrong and a user is present: ask, offering the top 2-3 candidates. Otherwise pick the nearest. If the net tracked patch and relevant untracked files are both empty: `No changes to review.` → stop.

Show: `Reviewing against parent branch: <branch> (<N> commits)`

### 1.3 Additional context and changeset sizing

Parse `$ARGUMENTS` as additional reviewer instructions. If that shows a literal placeholder, take them from the user's message. If the user requests specific reviewer types, add them in Step 2 regardless of signal detection.

**Count changed files** to determine the review tier:

| Tier | Files | Approach |
|------|-------|----------|
| **Light** | 1-4 | 2 agents (architect + qa). No re-review loop. Skip drift detection. |
| **Standard** | 5-15 | Full reviewer set with signal-based specialists. Re-review loop enabled. Drift detection enabled. |
| **Deep** | 16+ | Full reviewer set + always include compat. Instruct agents to prioritize business logic over config/boilerplate. |

Show the tier: `Changeset: N files (standard review)`

### 1.4 Build the context bundle

- Changed paths from the net patch and relevant untracked files
- Full net patch for Step 4 and its scoped hunks for the reviewers, including deleted files and removed lines
- Request description and ticket (if found)
- Root `AGENTS.md` and `CLAUDE.md`, and any per-directory ones in directories containing changed files (one copy when one links to the other)
- The project validator for Step 5: use the command under `devtools/` named by `AGENTS.md` or `CLAUDE.md`, or discover `devtools/validate`.
- User's additional instructions (if any)
- Requested guarantees and acceptance criteria, kept apart from agent-added checks, exploratory probes, and implementation coverage. The latter are not requirements because they exist
- **OpenSpec state**, only if the repo uses OpenSpec (an `openspec/` folder and the `openspec` CLI on PATH); skip otherwise:
  1. Check if any changed files are under `openspec/changes/`. These are design artifacts, not incidental files
  2. Run `openspec list --json` and check for active changes with incomplete artifacts or unfinished tasks
  3. If an active change exists (whether or not its files appear in the diff), include its artifacts (proposal.md, design.md, tasks.md, specs/) in the context bundle
  4. An OpenSpec change that is uncommitted, partially done, or was just worked on is **primary reviewable work**. Never skip it

## Step 2 — Select reviewers

Base reviewers: architect, qa and simplifier (always); analyst (when a ticket or request description exists). Specialists are added based on changeset signals. For Light tier, only architect + qa.

**Default: lean towards including specialists** unless Light tier. When in doubt, include.

| Reviewer | Agent type | When |
|----------|-----------------|------|
| architect | `"review:architect"` | Always |
| qa | `"review:qa-engineer"` | Always |
| simplifier | `"review:simplifier"` | Always (not Light) |
| analyst | `"review:analyst"` | Ticket or request description exists |
| ux | `"review:ux-reviewer"` | CLI commands, flags, user-facing text |
| data-model | `"review:data-model"` | Database schemas, migrations, models |
| api-design | `"review:api-design"` | API endpoints, request/response shapes |
| operations | `"review:operations"` | Config, Dockerfiles, CI pipelines |
| compat | `"review:compat"` | >10 existing files modified, or Deep tier |
| security | `"review:security"` | Auth, crypto, secrets, permissions |
| plan-analyst | `"review:plan-analyst"` | The repo uses OpenSpec and its artifacts are in the changeset or an active change was detected |

The reviewer name is also its attribution string in findings, dedup notes and the final output.

### How to start a reviewer

`review:<name>` stands for the reviewer defined in `<plugin root>/agents/<name>.md`. The plugin root is the folder two levels above this skill's real folder, after resolving symlinks.

- **The agent type `review:<name>` is available** (Claude Code): start it with the Agent tool.
- **It is not:** start a general subagent with the tool your client has, such as the spawn-agent tool in Codex or the task tool in Copilot CLI. Begin its prompt with "First read `<absolute path of agents/<name>.md>` and be the reviewer it describes. Ignore its frontmatter." and add the usual prompt after it. If the subagent can't read that path, paste the text below the frontmatter instead.
- **There is no subagent tool:** do the reviews yourself, one after another. Read each reviewer's file first and finish its findings before you start the next. Say in the report that no independent agents ran, on the `Reviewers:` line.

If your client limits how many subagents run at once, start the rest as others finish.

### Dynamic reviewers

If the changeset has a dominant concern not covered above, create an ad-hoc reviewer as a general subagent (`general-purpose` in Claude Code) and write its persona inline in the prompt. Requirements:

- At least 4 specific focus points
- The same brief every agent gets (Step 3)
- One severity anchor: what is a [pebble] and what is a [rock] in this domain
- Read-only: it must not edit files or spawn agents

### Announcement

> Reviewers: architect, qa, simplifier, ux (4 agents). Analyst skipped — no requirements. [Standard review, 12 files]

Inform only. Do not ask for confirmation.

## Step 3 — Launch review agents in parallel

Launch every selected reviewer in a single message, one call each, as described in **How to start a reviewer**. The agents already know their persona and focus. They do NOT inherit this conversation or this skill, so the rules travel in the prompt.

**All agents get:** the changed file list and relevant patch hunks, including deleted files and removed lines, plus instructions to read current files for surrounding context, requested guarantees and separately labelled agent-added coverage, the brief in [references/agent-brief.md](references/agent-brief.md) verbatim (scope rules, severity system and calibration, closing instruction), the repo's `AGENTS.md`/`CLAUDE.md` (root and per-directory), user's additional instructions (if any).

**Simplifier additionally gets:** the simplifier calibration section of the brief, plus this instruction: "Question whether agent-added coverage deserves preservation before optimizing its implementation. Recommend retiring demonstrably unrequested coverage when that is the simpler fix; preserve requested guarantees and flag uncertain provenance or behavior changes for a decision rather than silently weakening checks."

**Analyst additionally gets:** request description and/or ticket.

**Plan-analyst additionally gets:** the OpenSpec change's proposal, design, tasks and specs paths.

**Agents do NOT get:** previous round findings, other agents' findings, patch hunks outside their scope, internal skill instructions.

## Step 4 — Investigate and fix

### Investigation

Review every [rock], [boulder], and [mountain] finding yourself before fixing:

1. Read the actual code at the referenced file and line
2. Read enough surrounding context to confirm or refute
3. Valid: include a code snippet (5-15 lines) and an explanation
4. False positive: downgrade or remove with a note
5. Unclear: flag as a question for the user (unresolved item if no user present)
6. Downgrade severity inflation. Note: "(downgraded from agent's [boulder] to [rock])"

Pebble/rock boundary: clear one-liner following established pattern = [rock]. Reasonable developers would disagree = [pebble].

For [pebble] and below: trust the assessment and apply the fix if the pattern is clear. If it is ambiguous (two valid approaches), escalate.

When several agents flag the same issue, keep the highest severity and note every attribution (e.g. `(architect + qa)`).

### Fixing

From round 2 on, first compare the number of [pebble]+ findings left after the investigation with the previous round's. If it rose, fix nothing in this round: escalate its findings (unresolved if no user present) and go to Step 7.

Auto-fix, applied without asking (code changed in the current session). A missing test qualifies only through the missing-tests rule below, whatever its severity:

- All [dust] and [sand] items
- [pebble] items where the pattern is clear
- [rock] items: targeted changes following established patterns
- Missing tests for behaviour the change introduces or changes, or a bug it fixes, unless the project's `AGENTS.md`/`CLAUDE.md` rules that kind of test out
- Null checks, validation, error handling matching nearby patterns
- Cascade fixes for existing code clearly broken by the change (deleted function, renamed type)

Escalate, batched into "Needs Your Decision" (unresolved, no fix, when no user is present):

- [boulder] and [mountain] items
- [pebble] items that are ambiguous
- Changes that alter user-facing behavior
- Architectural changes suggesting a different approach
- Anything contradicting original requirements or user intent
- Existing code flagged by reviewer (not part of changeset): `[existing code] file:line — concern. Not part of your changes. Fix? [y/N]`
- Existing code made stale by a fix: explain the relationship, ask

Principle: aggressive with your code, conservative with others'.

## Step 5 — Run the project validator

**Mandatory whenever the project has a validator under `devtools/`.** After each round's fixes, and again before the final output:

1. Run the selected `devtools/` validator exactly as documented. Read the whole output without piping it.
2. For each failure, decide whether this skill's fixes caused it (it points at a file or line the fixes touched, or it passed before the fixes). Fix those and rerun until they are gone.
3. Failures the fixes did not cause are pre-existing. Do not fix them here. List them in the final output.
4. A validator that cannot run (missing interpreter, external service) is reported as such, with the error, not silently skipped.

If the project has no validator under `devtools/`, say so in the final output.

## Step 6 — Auto re-review loop

After fixes and validation, check whether re-review is warranted. **Skip for Light tier.** Check termination first, then trigger.

### Trigger

10+ findings at [pebble] severity or above. [dust]/[sand] do not count. Use judgment on the margin: 10 pebbles with no rocks suggests another round will find little.

### User decisions between rounds

If "Needs Your Decision" items exist and a user is present, collect responses BEFORE next round. Skipped/declined items become project constraints. Approved items are fixed first. With no user present, do not wait: the items stay unresolved (see **No user present**) and the loop continues.

### Re-review rules

1. **Clean slate.** No previous findings, no round numbers. Fresh read.
2. **User decisions as project constraints.** "The following are accepted design decisions — do not flag: [items with reasoning]." Only decisions a user actually made go here.
3. **Adapt reviewers.** Do not reuse the same agent set:
   - Base reviewers (architect, qa, analyst, simplifier) persist across rounds, because no other reviewer covers their angles.
   - Rotate at least one perspective from the specialist pool (ux, data-model, api-design, operations, compat, security, plan-analyst, ad-hoc).
   - Double down on problem areas (replace a quiet specialist with another angle on the noisy area).
   - Point focus instructions at the problem areas found.
4. **Progress.** `Round N: X found, Y fixed, Z escalated. Running round N+1 with adjusted reviewers...`

### Termination (check BEFORE trigger)

- **Clean enough**: < 3 findings at [pebble]+
- **Ceiling**: 4 total rounds
- **Regression**: [pebble]+ count INCREASED vs previous round (checked in Step 4, before that round's fixes)
- **All trivial**: every finding is [dust]/[sand]

After each round: `Round N complete: [mountain]=M [boulder]=B [rock]=R [pebble]=P [sand/dust]=D`

Neither termination nor trigger fires → proceed to Step 7.

## Step 7 — Spec drift detection

After the final round. **Skip for Light tier.** Factual comparison, not a review.

Skip if no identifiable original intent (no request description, no ticket, no user request, no OpenSpec proposal.md).

Start one `"review:spec-drift"` agent, as described in **How to start a reviewer**. Give it the original intent (priority: user's request in conversation → request description → ticket → OpenSpec proposal.md), the current changed file list with an instruction to read the files directly, and this instruction: "Ignore mechanical quality fixes (formatting, null checks, missing tests, naming). For each drift give **What changed** (factual), **Direction** (added/removed), **Impact** (one sentence), as a table. If no drift: 'No behavioral drift detected.' Do not judge good or bad."

## Step 8 — Final output and handoff

Emit the output once, using [references/output-template.md](references/output-template.md): summary with the validation result, Fixed, Needs Your Decision (or Unresolved), Clean Areas, then spec drift.

Then hand back. This skill does not commit, and it does not end the task: return to the caller's workflow. If the task you were doing includes committing or pushing, do it now and include these fixes. "Needs Your Decision" or unresolved items do not block committing the auto-fixes. They stay listed for the user.

## Anti-Patterns

- **Review Theater**: Remove vague findings with no concrete code path.
- **Severity Inflation**: Downgrade during investigation, using the calibration examples as anchors.
- **Correctness Trap**: Agents adding friction the project style avoids. Downgrade.
- **Consensus Bias**: Single-reviewer findings are valid. Evaluate on merit, not vote count.
- **Skipped validation**: Finishing without running the selected `devtools/` validator, or reading only its tail, is a failed run.
