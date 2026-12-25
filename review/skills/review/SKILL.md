---
name: review
version: 1.0.3
description: Quick single-pass, read-only review of a GitHub pull request or GitLab merge request (or of local work with self/local) that reports correctness, safety and clarity findings by severity and ends with an approve or request-changes verdict. Changes no code and posts nothing. Use for a routine pre-merge check. Accepts a request number or URL, a branch name, a ticket key (e.g. PROJ-123), or self/local. For a deeper multi-agent review use review-hard; to review and auto-fix your own local work use review-and-repair.
argument-hint: "[number, URL, branch, PROJ-nnn or self/local]"
---

# Code Review Skill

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

## Resolve the target

The argument is: $ARGUMENTS

If that shows a literal placeholder, take the argument from the user's message.

### Local review (`self` or `local`)

If the argument is `self` or `local`, review **all local work**: committed branch changes, working-tree changes and relevant untracked files. Use open request metadata when available.

1. Identify the current branch and look for its open request if a provider is available. Use the request description and target branch as context.
2. Run the local comparison above, and use `git status --short` to find relevant untracked files. Read those files in full.
3. Review the resulting local patch and file list together.
4. Skip to **Review process**

### Request review (default)

**If an argument is provided:**

- Digits (optionally prefixed `#` or `!`): the request number.
- A URL: the request it names (see **Resolve the provider**).
- A ticket key (e.g. PROJ-123): search requests for it. If there are several, ask the user which to review. With no user present (invoked by another skill or agent, or an unattended session), list the candidates with their titles and stop instead of asking.
- Anything else: a branch name. If a provider is available, review its open request when found. Otherwise compare the named branch locally as described in **Resolve the provider**.

**If no argument is provided (or argument is empty):**
Infer the request from the current branch (`git branch --show-current`). If none is found, ask the user for a request number. With no user present, report that no request was found for the branch and stop.

## Scope rules

- **Focus on changed code.** Only flag issues in code that was added or modified in the diff. Read surrounding and pre-existing code for context, but do not flag pre-existing issues unless they are `[rock]` severity or above AND directly affect the correctness of the changed code.
- **Never flag commit/staging status.** In local mode the code is work in progress. "Not committed", "not staged", or "untracked" is never a valid finding. Review the code as it is.
- **Unified view.** When both request and local changes exist, treat them as one body of work. Do not flag that some changes are "only local" or "only in the request".

## Review process

1. **Request mode:** Get the full diff (see the command table). If the output is truncated (ends abruptly mid-file), recover it with the verified request baseline described above. **Local mode:** Use the diff and file list gathered in the resolve step.
2. Review **only** code from the diff. Only look at surrounding code if something in the diff looks problematic and you need context to confirm. In request mode, fetch and record `<head-sha>` as described for a truncated diff and read that code with `git show <head-sha>:<file>`, as the working tree may hold another version.
3. If an `AGENTS.md` exists in the repo root or relevant subdirectory, read it for project context.
4. **For large requests (>15 changed files):** Prioritise files with business logic, security-sensitive code, and data access over config, migrations, and boilerplate. Skim the latter and review in depth where bugs have the highest impact.

## Quality over noise

A review with 3 real findings is more useful than one with 10 padded observations. Do not add `[dust]` or `[sand]` findings to fill the Low / Consider section. Include them only if they add value. If the code is clean, say so in Clean Areas and move on.

## Self-check before presenting

Before presenting findings, re-read the code around each `[rock]` or higher finding to confirm it is real. Check:

- Is the "missing" check actually handled elsewhere (a framework feature, a middleware, a parent class)?
- Is the pattern intentional and documented in AGENTS.md or project conventions?
- Are you flagging something because it looks unusual, or because it is wrong?

If you are unsure after checking, downgrade to `[pebble]` and phrase it as a question.

## Severity system (boulder scale)

Below the line, merge is fine without addressing these:

- `[dust]`, cosmetic only. Formatting, naming style, unused import. No functional impact.
- `[sand]`, future maintenance note. Something a future reader may find confusing or that makes the code harder to extend. No action needed now.
- `[pebble]`, debatable trade-off. A design choice that reasonable developers would disagree on, or a gap that matters only in an unlikely but possible scenario. Worth knowing about, not worth blocking on.

Above the line, resolve before merge:

- `[rock]`, real bug or gap. Incorrect logic, unhandled edge case, missing validation, or inadequate test coverage that will cause wrong behaviour under realistic conditions. A targeted change fixes it: add a check, cover a branch, handle an error.
- `[boulder]`, serious flaw. Security hole, data integrity risk, or a design choice that will force a rewrite later. Fixing it requires rethinking the approach, not adding a guard clause.
- `[mountain]`, stop-ship. Exploitable vulnerability, data loss or corruption path, or compliance violation. It would warrant reverting the change if already merged.

## Output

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
| 1 | controllers/UserController.java:118 | [boulder] SQL injection via unsanitized user input |

### 1. controllers/UserController.java:118

Detailed explanation of the problem: what is wrong, why it matters, and what should change. Include code references where helpful.

## Should Fix

| # | Area | Issue |
|---|------|-------|
| 2 | services/order.service.ts:45 | [rock] Missing null check causes crash on empty input |

### 2. services/order.service.ts:45

Detailed explanation of the problem and suggested fix.

## Low / Consider

| # | Area | Issue |
|---|------|-------|
| 3 | tests/PaymentTest.php:92 | [pebble] Test name doesn't describe the scenario |

## Clean Areas

- Positive observation one

## Verdict

approve with comments

Rules:

- Number findings sequentially across all sections
- **Section placement is strict**: `[mountain]`/`[boulder]` go in Must Fix, `[rock]` goes in Should Fix, `[pebble]`/`[sand]`/`[dust]` go in Low / Consider. Never mix severities across sections.
- Area column: path from up to 3 directory levels above the file, or from `src/`, whichever is shorter. Always include the line number as file:line. No backticks.
- Issue column: severity tag plus one short sentence of about 10 words. The detail goes in the sub-section below, not in the table cell.
- Must Fix and Should Fix: each finding gets a ### sub-section below its table with the full explanation.
- Low / Consider: table row only, no sub-section. Keep to one sentence.
- Clean Areas: only if noteworthy. Omit if nothing stands out
- Verdict: one of `approve`, `approve with comments`, `request changes`. Use `request changes` if any finding is `[rock]` or above.

## Re-review

When the user runs the review again after making fixes (e.g., `/review self` a second time on the same branch), the conversation already contains the previous review output. Use it to:

- Verify that previously flagged above-the-line issues have been addressed
- Skip findings the user dismissed or marked as intentional
- Note which previous findings are now resolved (e.g., "Finding #2 from the previous review is fixed")
- Focus on code that is new or changed since the last review
