# Worktree cleanup

Agents make a git worktree for each parallel job and seldom remove it. Each one can hold gigabytes of build output.

Turn the cleanup on once per machine:

```sh
git config --global agentDefaults.cleanWorktrees true
```

Set it to `false` without `--global` in a repository that should be left out. It is off by default.

From then on, starting a session in a repository cleans that repository in the background, at most once a day. Claude Code, Copilot CLI and Codex run it. Pi does not.

## What goes

A worktree is removed, with its branch, only when all of this holds:

- every commit is in the default branch, on `origin` or locally
- nothing is modified or untracked, also if a Git setting hides it, and no rebase, merge or bisect is unfinished
- the only ignored files are caches that tools make again, such as `node_modules`, `target` and `.venv`. If only the files in such a folder are ignored and not the folder itself, it counts as work
- it is not locked and no visible process runs in it. If the running processes can't be listed, nothing is removed
- git's HEAD and the top folder have not changed for 48 hours

A branch without a worktree goes when its commits are in the default branch and it has not moved for 48 hours. That includes a local copy of a long-lived branch, which `git switch NAME` brings back from `origin`.

Nothing is forced, so git still refuses what it finds unsafe. The main checkout is never touched. Git's record of a worktree whose folder is already gone is dropped after a week.

## What stays

Everything else stays, for example a `.env` file, notes that git ignores, or work that was squash-merged, because its commits are not in the default branch. When such a worktree has been idle for a week, the next session gets a note asking the agent to tell you once, and to remove nothing without your yes.

A conversation whose worktree was removed can't continue in that folder. Its work is in the default branch.

## By hand

```sh
agent-defaults/bin/clean-worktrees              # show what would happen here
agent-defaults/bin/clean-worktrees --delete REPO
```

`--idle-hours N` changes the 48 hours. Two small files in the repository's `.git` folder, `agent-defaults-day` and `agent-defaults-worktrees`, hold the time of the last run and the pending note.
