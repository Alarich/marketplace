# Find what to review

"Request" means a GitHub pull request or a GitLab merge request. Reading a
request changes nothing: post no comments, approvals, labels or status changes,
and check nothing out, unless the user asks.

## Read the argument

- **`self` or `local`:** all local work. That is the branch's commits, staged
  and unstaged edits, and relevant untracked files, read in full. Use the
  description and target branch of an open request for the branch, if there is
  one. "Not committed" and "untracked" are never findings.
- **Digits,** optionally with `#` or `!` in front: the request number.
- **A URL:** the request it names.
- **A ticket key,** such as PROJ-123: search requests for it. If there are
  several, ask the user which to review.
- **A folder or file path:** a snapshot of it.
- **Anything else:** a branch name. Review its open request when a provider
  has one. Otherwise compare the branch locally.
- **Nothing:** the open request of the current branch. If there is none, review
  local work.

With no user present, such as when another skill or agent started the review,
never block on a question. List the candidates with their titles and stop.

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

For a request, fetch and record `<head-sha>` and `<base-sha>` as described
above, also when the diff is complete. Read its code with
`git show <head-sha>:<file>`, because the working tree may hold another
version. If the commits cannot be fetched, tell the reviewers that they have
only the patch.

## Requirements

Read the request's title and description, and the `AGENTS.md` files that apply
to the changed folders. If the title or branch names a ticket, fetch it, read
only, with an Atlassian MCP tool such as `getJiraIssue`, or else with
`jira issue view <KEY> --plain` if that command exists. Without either, go on
and name the ticket as evidence that was not available.

## What reviewers get

Give each reviewer the patch itself or a readable file with it, including
deleted files and removed lines, and the commits above for more context.
