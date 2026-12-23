# Fixtures

Each subdirectory is a pre-built tree the test harness copies to a temp dir per test. Real `.git` directories cannot be committed inside another git repo, so fixtures use `dot-git/` (or `dot-git` files for worktree pointers); `setup_test` renames them to `.git` after the copy.

No `git init`, no network, no symlinks — `tests/tab-status/run.sh` works on a fresh checkout.

## Layout

The preview catalog ships `single-repo`, `wrapper`, `detached` and `malformed-head` in `tab-status/fixtures/`. The remaining trees live here.

- `single-repo/` — branch `main`
- `single-repo-feat/` — branch `feat-x`
- `wrapper/` — multi-sub-repo project for the wrapper-monorepo case
  - own branch `main`
  - `services/api/` — branch `feat/oauth`
  - `services/web/` — branch `main`
  - `infra/db/` — branch `migr-3`
  - `worktree-subrepo/` — `.git` is a file pointing to `../worktree-storage` (worktree-style)
  - `worktree-storage/HEAD` — the worktree's actual HEAD (branch `wt-branch`)
- `detached/` — HEAD is a 40-char SHA
- `malformed-head/` — HEAD is neither `ref:` nor a SHA
- `empty-head/` — HEAD is zero bytes
- `head-trailing-whitespace/` — HEAD ref with trailing whitespace
- `deep-cwd/` — project nested several directories deep
