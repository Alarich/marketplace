# How github-report reads GitHub

## Finding repositories

Repositories are found through GitHub search, for commits authored, pull requests authored and pull requests reviewed, plus recent push and pull-request events. Searches past GitHub's 1,000-result cap are split by date range. A search GitHub marks incomplete produces a partial report that the next sync retries. When a single day exceeds the result cap, a report can fall back to existing local windows. Repositories answering 403, 404, 409 or 451 are skipped with a note. Deleted or hidden ones (404 and 451) do not make a report partial, so later runs can still use the cache. The user profile and repository lookups are checked again after 7 days, or with `--no-cache`.

Rate-limited calls are retried after the reset time for the primary limit, or after a growing pause for the secondary limit. GraphQL limits, which arrive inside a normal response, are recognised too and wait for the GraphQL reset time. The wait is capped at 10 minutes per run. Searches run one at a time. A REST call that ends in a server error, timeout or dropped connection is retried up to twice, after 2 and 8 seconds, with at most 10 such retries per run.

## Requests per run

Repository lookups, the event feed and a pull request's reviews are read once per run and serve both windows, also with `--no-cache`. A pull request updated between the two windows has its reviews read again.

Reviews and conversation comments are read with read-only GraphQL queries covering 20 pull requests each. These cases are read through REST instead, so the counts stay the same:

- more than 100 reviews or comments on one pull request
- an author GraphQL does not name, such as a deleted account, or one that is neither a user nor a bot
- a pull request GraphQL cannot return, or a failed query (rate limits are waited out instead)
- reviews given when the reported account is not a regular user

Pull request details stay on REST, one call per changed pull request. GraphQL's `mergeCommit` has not been verified to equal REST's `merge_commit_sha` in every case (open and rebase-merged pull requests in particular), and revert detection relies on that SHA.

## Commits and line counts

Each sync reads a user's commits per repository in one ranged call over the whole window. A commit that reaches the default branch days after its commit date is picked up by the next sync.

With path filtering on, `--exclude-threshold N` counts commits at or below `N` changed lines unfiltered. Per-file line counts come from the same commit call as the totals, so raw and filtered figures share one source.

## Counting rules

- Windows use UTC dates, so "today" can differ from your local date around midnight.
- Current-window metrics are repositories, merged and open pull requests, unique commits, reviews, approvals and lines.
- Reviews are submitted pull-request reviews on other people's pull requests. An `APPROVED` review counts as an approval. Every other submitted state, `DISMISSED` included, counts as a review.
- A pull request counts as reverted when a default-branch commit says `Reverts #N` or `Reverts <this owner>/<this repo>#N`, merges a `revert-N-…` branch, or reverts its merge commit.
- A commit counts once by SHA, so a fork and its upstream do not double it.
- The revert scan reads every author's default-branch commits since the window start, once per repository per run. A repository with more than 2,000 such commits, or one that cannot be read, is skipped with a warning and its PRs are excluded from the revert rate.
- Accounts GitHub marks as bots, and logins ending in `[bot]`, are always left out of human-review metrics, on top of `quality.review_bot_usernames`.

## Limits of the GitHub API

- Commits are counted on each repository's default branch only. GitHub's commit list has no all-branches option, so unmerged branch work is missing and there is no rebase or amend rework row.
- Commits are filtered and bucketed by committer date. A commit that lands after the window it was committed in is missed for windows already past. Merge-commit merges keep the original date. Squash and rebase merges get a new date and are counted on the merge day.
- Filtered LOC follows commit file pages up to GitHub's API limit of 3,000 files per commit. If the returned file stats fall short of aggregate commit stats, the report marks filtered totals as potentially including unmatched lines. [GitHub REST commit documentation](https://docs.github.com/en/rest/commits/commits#get-a-commit)
- Review counts come from pull-request reviews, not every comment. Plain conversation comments contribute to human discussion on authored PRs. Only submitted reviews from someone other than the PR author count toward independent review.
- Bots are filtered by account type and login.
- `merge_commit_sha` covers merge, squash and rebase merges.
- The user event feed only reaches back a short way. Previously observed events remain in the local day buckets as the feed rolls forward, and a day read less than 6 hours after it ended is read again. Older repositories can also be found through search.
- `--user` does not accept app logins ending in `[bot]`.
- Search has a tighter rate limit than the rest of the API, 30 calls a minute. Busy accounts sync slower and may hit the wait cap.
- The API host selected by gh is part of the cache namespace. Editing settings keeps the cache, and caches that earlier versions started on each edit are merged into it on the first sync. Set `GH_HOST` to select a host explicitly.
