---
name: review-hard
version: 1.0.4
description: Deep, report-only review of a GitHub pull request or GitLab merge request (or of local work with self/local) by four independent reviewer agents (architect, analyst, QA engineer, simplifier), with every high-severity finding verified before a prioritised report and merge verdict. Changes no code and posts nothing unless the user asks afterwards. Use for high-stakes or risky changes where a single-pass review is not enough. Accepts a request number or URL, a branch name, a ticket key, or self/local. For a quick single-pass review use review; to review and auto-fix your own local work use review-and-repair.
argument-hint: "[number, URL, branch, PROJ-nnn or self/local]"
---

# Deep Multi-Agent Code Review

Four parallel agents review the change from independent angles. You then investigate the high-severity findings and present a prioritised report with proposed fixes.

This skill works with any programming language or framework, on GitHub or GitLab. Use the actual file paths and extensions from the diff. The examples below mix languages on purpose.

"Request" below means a GitHub pull request or a GitLab merge request. This skill is report-only: it posts no comments, approvals, labels or status changes, and checks out nothing, unless the user asks.

## Resolve the provider

1. Get the host from `git remote get-url origin` (no `origin`: the first remote `git remote` lists). A request URL argument overrides it: `https://<host>/<owner>/<repo>/pull/<n>` is GitHub, `https://<host>/<path>/-/merge_requests/<n>` is GitLab.
2. **GitHub** (`gh`) when the host is `github.com`, or `gh auth status --hostname <host>` succeeds (GitHub Enterprise).
3. **GitLab** (`glab`) otherwise, when `command -v glab` finds it and the host is `gitlab.com` or `glab auth status --hostname <host>` succeeds.
4. **No provider** otherwise, or when the CLI is missing or not logged in. Say `No GitHub or GitLab CLI for <host>; reviewing local work only.` For a named branch, resolve and compare that branch locally. For `self` or `local`, gather local changes without request metadata. A request number or URL cannot be reviewed: name the missing CLI (`gh`: <https://cli.github.com>, then `gh auth login`; `glab`: <https://gitlab.com/gitlab-org/cli>, then `glab auth login`) and stop.

For a request URL, derive the provider, request number, and repository from that URL. For a request number or branch lookup, use the repository of the remote selected above. Use that same repository for metadata and diff commands. For GitHub, `<repo>` is `HOST/OWNER/REPO`. For GitLab, use the full repository URL with the request suffix removed.

| Need | GitHub | GitLab |
|------|--------|--------|
| Open request for a branch | `gh pr list -R <repo> --head <branch> --json number,title,url,headRepository,headRepositoryOwner` | `glab mr list -R <repo> --source-branch=<branch>` |
| Search titles and descriptions | `gh pr list -R <repo> --search "<text>" --json number,title,url` | `glab mr list -R <repo> --search "<text>"` |
| Title, description, branches | `gh pr view <n> -R <repo> --json title,body,headRefName,baseRefName,url` | `glab mr view <n> -R <repo> -F json` (`title`, `description`, `source_branch`, `target_branch`) |
| Full diff | `gh pr diff <n> -R <repo> --color=never` | `glab mr diff <n> -R <repo> --color=never` |

For branch discovery, establish the expected source repository from the named branch's upstream or push remote, or from the user. Verify the source repository and branch for each candidate before selecting it. Compare GitHub's head repository owner and name or GitLab's source project ID. A branch name alone cannot identify a request across forks. If no unique match can be established, ask for a request number or URL when the user is present. Otherwise continue with local branch context or report that the request could not be resolved.

For a truncated diff, use the matching Git remote or repository clone URL, including for a cross-repository request. Fetch `refs/pull/<n>/head` on GitHub or `refs/merge-requests/<n>/head` on GitLab and record `git rev-parse --verify FETCH_HEAD^{commit}` as `<head-sha>`. For a merged request, use the provider's recorded diff base (such as GitLab's `diff_refs.base_sha`) and compare that exact base to the recorded head with `git diff <recorded-base> <head-sha>`. When the verified merge commit has the request head as its second parent, another valid baseline is the merge-base of the merge commit's first parent and the request head. For an open request with no recorded diff base, fetch `refs/heads/<target>` with `git fetch --no-tags -- <request-repository> refs/heads/<target>` and immediately record its `FETCH_HEAD^{commit}` as `<base-sha>`. Check `git merge-base --is-ancestor <head-sha> <base-sha>` before using `git diff --name-only <base-sha>...<head-sha>` and `git diff <base-sha>...<head-sha> -- <file>`. If the head is already included or the historical baseline cannot be verified or fetched, report that full recovery was unavailable and identify the remaining provider patch as partial. For a cross-repository request, inspect the fetched commits or provider diff.

For a local branch comparison, resolve the named branch to a local or selected remote-tracking commit. Use the request target branch if known, otherwise the selected remote's locally recorded default branch (for example `refs/remotes/<remote>/HEAD`) or the repository's documented default branch. If the branch or base cannot be resolved, report which ref is missing and stop that comparison. For a named branch, run `git diff <base>...<branch>` and inspect files at that branch's commit. For `self` or `local`, compare the tracked working tree to `git merge-base <base> HEAD` to include unpushed commits and tracked edits. If the base is unavailable, state that only working-tree changes can be reviewed and use `git diff HEAD`. Before the first commit there is no `HEAD`: use `git diff <empty-tree> --` with the ID printed by `git hash-object -t tree /dev/null`.

## No user present

When invoked by another skill or agent, or in an unattended session where nobody can answer, never block on a question. Wherever a step below says "ask the user", take the fallback that step names instead: list the candidates and stop, or present the report without fixing anything.

## Step 1 — Resolve the target

The argument is: $ARGUMENTS

If that shows a literal placeholder, take the argument from the user's message.

### Mode A: Local review (`self` or `local`)

If the argument is `self` or `local`, review **all local work**: committed branch changes, working-tree changes and relevant untracked files. Use open request metadata when available. Skip to **Step 1L** below.

### Mode B: Request review (default)

**If an argument is provided:**

- Digits (optionally prefixed `#` or `!`): the request number.
- A URL: the request it names (see **Resolve the provider**).
- A ticket key (e.g. PROJ-123): search requests for it. If there are several, ask the user which to review (no user present: list the candidates with their titles and stop).
- Anything else: a branch name. If a provider is available, review its open request when found. Otherwise compare the named branch locally as described in **Resolve the provider**.

**If no argument is provided (or argument is empty):**
Infer the request from the current branch (`git branch --show-current`). If none is found, ask the user for a request number (no user present: report that no request was found for the branch and stop).

- Continue to **Step 2**.

## Step 1L — Gather local changes (local mode only)

1. Identify the current branch and look for its open request if a provider is available. Use the request description and target branch as context.
2. Run the local comparison above, and use `git status --short` to find relevant untracked files. Read those files in full.
3. Review the resulting local patch and file list together.
4. Build the context bundle: changed file list, full local diff, request metadata when available, and the repo's AGENTS.md
5. If a ticket key is apparent from the branch name, fetch the ticket for the analyst agent (see **Ticket** below). Without it, the analyst runs on the request description if one exists, otherwise it is skipped

Continue to **Step 3** with the gathered context and review the local patch as a single unit.

## Step 2 — Gather context (request mode)

Collect everything the agents will need (commands in **Resolve the provider**):

1. Title, description, source and target branches
2. Changed file list (from the provider diff, or the recovered Git diff above)
3. Full diff (if truncated, recover it against the verified request baseline described above, reading per-file patches as needed)
4. If a ticket key is referenced in the title, fetch the ticket (see **Ticket** below)
5. Read the repo's `AGENTS.md` and any relevant sub-directory `AGENTS.md` files for conventions
6. The request's commits, also when the diff is complete: fetch the head and the target branch and record `<head-sha>` and `<base-sha>` as described for a truncated diff in **Resolve the provider**. If they cannot be fetched, tell the reviewers that they have only the patch, and that working-tree files may differ from the request

### Ticket

Optional, read-only, and only when a Jira tool is available:

1. **Atlassian MCP** when its tools are loaded (a tool matching `mcp__*Atlassian*__getJiraIssue`): call `getJiraIssue` with the issue key.
2. Otherwise the **`jira` CLI** if `command -v jira` finds it: `jira issue view <KEY> --plain`.
3. Neither available: continue without the ticket.

## Step 3 — Launch four review agents in parallel

### Scope rules (apply to all agents)

- **Focus on changed code.** Only flag issues in code that was added or modified in the diff. Read surrounding and pre-existing code for context, but do not flag pre-existing issues unless they are `[rock]` severity or above AND directly affect the correctness of the changed code.
- **Never flag commit/staging status.** In local mode the code is work in progress. "Not committed", "not staged", or "untracked" is never a valid finding. Review the code as it is.
- **Unified view.** When both request and local changes exist, treat them as one body of work. Do not flag that some changes are "only local" or "only in the request". The developer reviews everything together.

### How to start a reviewer

`review:<name>` stands for the reviewer defined in `<plugin root>/agents/<name>.md`. The plugin root is the folder two levels above this skill's real folder, after resolving symlinks.

- **The agent type `review:<name>` is available** (Claude Code): start it with the Agent tool.
- **It is not:** start a general subagent with the tool your client has, such as the spawn-agent tool in Codex or the task tool in Copilot CLI. Begin its prompt with "First read `<absolute path of agents/<name>.md>` and be the reviewer it describes. Ignore its frontmatter." and add the usual prompt after it. If the subagent can't read that path, paste the text below the frontmatter instead.
- **There is no subagent tool:** do the reviews yourself, one after another. Read each reviewer's file first and finish its findings before you start the next. Say in the report that no independent agents ran, on the `Agents:` line.

If your client limits how many subagents run at once, start the rest as others finish.

### Agent setup

Launch all agents in a single message, one call per reviewer:

| Reviewer | Agent type | Attribution |
|----------|-----------------|-------------|
| Architect | `"review:architect"` | `architect` |
| Analyst | `"review:analyst"` | `analyst` |
| QA engineer | `"review:qa-engineer"` | `qa` |
| Simplifier | `"review:simplifier"` | `simplifier` |

The agents carry their persona and focus areas. They do NOT inherit this conversation or this skill, so every rule below goes in the spawn prompt. Each prompt contains:

- The changed file list and the relevant patch, including deleted files and removed lines. Give each reviewer the patch itself or a readable file containing it. For additional context, read working-tree files for local work or inspect the exact head and base commits with `git show <head-sha>:<file>` and its base equivalent. Label any uncovered files or patch sections explicitly.
- The request description
- The repo's `AGENTS.md` and any relevant sub-directory `AGENTS.md` for conventions and rules
- The scope rules above, verbatim
- The severity system (boulder scale) from Step 5, verbatim
- For the simplifier only, the calibration line below, verbatim
- This closing instruction, verbatim: "Produce findings as `[severity] file:line — description` using the boulder system. Do not summarise what the code does. Only flag problems. When something is unclear, say so instead of guessing. End with your own verdict: approve, approve with comments, or request changes."

**Analyst** additionally gets the ticket and/or request description as its requirements. Run it whenever either source provides requirements. Skip it only when neither is available, and note that in the output.

Simplifier severity calibration (anchors against the boulder scale): a missing null check that crashes on realistic input = [rock]; a 4-deep ternary = [pebble]; a WHAT-comment = [dust]; missed parallelism on a hot path = [rock]; missed parallelism on cold init = [pebble]; an unbounded structure on a long-running process = [rock]; the same on a short-lived script = [pebble]; copy-paste blocks with slight variation = [pebble] unless the duplication is broad enough to cause divergent bug-fix maintenance, then [rock].

## Step 4 — Investigate high-severity findings

Before presenting the report, **review every [rock], [boulder], and [mountain] finding yourself**. For each one:

1. Read the actual code at the referenced file and line
2. Read enough surrounding context to confirm or refute the finding
3. If the agent's concern is valid, include a **concrete code snippet** (5-15 lines) showing the problematic code and a brief explanation of what is wrong
4. If the agent's concern is a false positive (e.g., they misread the code, missed context, or the pattern is intentional), **downgrade or remove it** with a note
5. If something is unclear after investigation, **flag it as a question** for the user instead of asserting it as a problem

For [pebble] and below, trust the agent's assessment without investigating. These are informational.

This step keeps false positives out of the report and gives each high-severity finding enough context to act on.

## Step 5 — Synthesise and present findings

Merge findings from all agents into a single report ordered by severity (highest first).

### Severity system (boulder scale)

Include this section verbatim in each subagent's prompt.

Below the line, merge is fine without addressing these:

- `[dust]`, cosmetic only. Formatting, naming style, unused import. No functional impact.
- `[sand]`, future maintenance note. Something a future reader may find confusing or that makes the code harder to extend. No action needed now.
- `[pebble]`, debatable trade-off. A design choice that reasonable developers would disagree on, or a gap that matters only in an unlikely but possible scenario. Worth knowing about, not worth blocking on.

Above the line, resolve before merge:

- `[rock]`, real bug or gap. Incorrect logic, unhandled edge case, missing validation, or inadequate test coverage that will cause wrong behaviour under realistic conditions. A targeted change fixes it: add a check, cover a branch, handle an error.
- `[boulder]`, serious flaw. Security hole, data integrity risk, or a design choice that will force a rewrite later. Fixing it requires rethinking the approach, not adding a guard clause.
- `[mountain]`, stop-ship. Exploitable vulnerability, data loss or corruption path, or compliance violation. It would warrant reverting the change if already merged.

Section placement is strict. Never mix severities across sections.

### Quality over noise

A review with 3 real findings is more useful than one with 10 padded observations. Do not add `[dust]` or `[sand]` findings to fill the Low / Consider section. Include them only if they add value. If the code is clean, say so in Clean Areas and move on.

### Deduplication rules

- If multiple agents flag the same issue, keep the highest severity and note which agents flagged it (e.g. `[rock] (architect + analyst)`)
- If agents disagree on severity, use the higher severity but note the disagreement
- Preserve the most actionable description between duplicates

### Output format

The output is a triage report. The reader already knows their code and wants findings they can act on. Keep the format identical every time, because teams learn to read it.

Begin directly with the first applicable section heading. No introductions, no summary of what the change does, no preamble.

Severity-to-section mapping:

| Section | Severities | Meaning |
|---------|-----------|---------|
| Must Fix | `[mountain]`, `[boulder]` | Blocks merge |
| Should Fix | `[rock]` | Real problem, needs attention |
| Low / Consider | `[pebble]`, `[sand]`, `[dust]` | Informational |

Emit exactly this structure (omit any section that has no findings):

## Must Fix

| # | Area | Issue |
|---|------|-------|
| 1 | repositories/UserRepository.java:118 | [boulder] (architect + analyst) SQL injection via unsanitized input |

### 1. repositories/UserRepository.java:118

Code snippet showing the problem, then an explanation of what is wrong, why it matters, and what should change.

## Should Fix

| # | Area | Issue |
|---|------|-------|
| 2 | middleware/auth.middleware.ts:45 | [rock] (architect) Missing null check causes crash on empty input |

### 2. middleware/auth.middleware.ts:45

Code snippet, explanation, and suggested fix.

## Low / Consider

| # | Area | Issue |
|---|------|-------|
| 3 | Service/PaymentService.php:92 | [pebble] (architect) Debatable naming; consider aligning with domain language |
| 4 | tests/order.service.spec.ts:335 | [sand] (qa) Test only covers happy path |

## Clean Areas

- Positive observation one

## Verdict

approve with comments

Agents: architect=approve, analyst=request changes, qa=approve with comments, simplifier=approve

Rules:

- Number findings sequentially across all sections
- **Section placement is strict**: `[mountain]`/`[boulder]` go in Must Fix, `[rock]` goes in Should Fix, `[pebble]`/`[sand]`/`[dust]` go in Low / Consider. Never mix severities across sections.
- Area column: path from up to 3 directory levels above the file, or from `src/`, whichever is shorter. Always include the line number as file:line. No backticks.
- Issue column: severity tag, agent attribution and one short sentence of about 10 words. The detail goes in the sub-section below, not in the table cell.
- Must Fix and Should Fix: each finding gets a ### sub-section below its table with code snippet, full explanation, and proposed fix.
- Low / Consider: table row only, no sub-section. Keep to one sentence.
- Clean Areas: only if noteworthy. Omit if nothing stands out
- Verdict: one of `approve`, `approve with comments`, `request changes`. Use `request changes` if any finding is `[rock]` or above.
- Agent verdicts: show individual agent verdicts on the line after the overall verdict

## Step 6 — Offer to fix

After presenting the report, ask the user:

> I can fix the above-the-line issues. Want me to proceed with the proposed fixes, or do you want to adjust any of them first?

**Wait for confirmation.** Do not start fixing until the user approves. With no user present, stop after the report without fixing anything.

## Notes

- If neither a ticket nor a request description provides requirements, run architect, QA, and Simplifier (3 of 4 agents). Note the missing analyst in the output.
- If the change is test-only (no production code changes), skip the analyst agent.
- For very large changes (>20 files), instruct agents to prioritise files with business logic over config/boilerplate.
- **Re-review**: When re-reviewing after fixes (user asks to run again), include the previous findings and user responses as context for the agents so they can verify fixes and skip accepted items. Note which previous findings are now resolved and focus on new or changed code.
- **Local mode**: When reviewing local changes (`self`/`local`), use open request metadata for context and review the local patch from its merge base. Never flag commit or staging status as an issue.
