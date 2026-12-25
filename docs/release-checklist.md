# Marketplace release checklist

Use this checklist on the exact candidate you intend to distribute. Keep local verification separate from checks that use the hosted repository.

## Versions and documentation

- [ ] Start a new plugin at `0.1.0`. Preserve existing versions and history. If a changelog is missing, start with the current manifest version. Never infer a release from a local cache.
- [ ] Update the newest changelog sentence for each changed plugin and separately versioned skill. For a change after publication, bump the version and add the matching heading above the previous release.
- [ ] Check the marketplace entry, manifest, client table, installation commands and configuration reference against the shipped files. Verify any renamed or removed command in the relevant skills too.

## Clean installation and first use

- [ ] Run `devtools/validate` unpiped. This includes isolated first-run tests with synthetic session records and provider fixtures. Check all failures and any skipped tools.
- [ ] Copy the paths from `git ls-files -co --exclude-standard -z` into a disposable repository, preserving executable bits and symlinks. Commit there and confirm its tree lists the same paths. Use temporary `HOME`, `CLAUDE_CONFIG_DIR`, `COPILOT_HOME`, `CODEX_HOME`, XDG homes, `AI_DEV_TOOLS_CONFIG_HOME` and `AI_DEV_TOOLS_DATA_HOME`. Register the absolute path and follow the [installation instructions](../README.md#install) once per supported plugin.
- [ ] Repeat in separate profiles using a reserved HTTPS marketplace URL and a temporary Git `url.<file URL>.insteadOf` rule pointing to the disposable repository. Block network access. Verify the source, version and enabled status with each client's plugin list. Move the origin and any marketplace clone aside, compare the installed files to the candidate, then run each shipped CLI's help and available doctor, plus every declared hook with synthetic input from another directory. Use fake providers and keep checkers idle.
- [ ] Start a fresh session in another directory. Check `paths` and `doctor` where available. Confirm that the five [default CLI tools](configuration.md#first-run) work before `init`, report missing prerequisites clearly, and leave user configuration untouched. Test alternate config and data roots together.
- [ ] Sync a synthetic local archive before running the analyzer and topic report. Check that the archive needs explicit configuration for SSH. Use fake or authenticated read-only providers for GitHub.
- [ ] Verify consent prompts for Skill Guard, Drive Backup and its timer, and the ccc launcher. Confirm no personal rules ship, generated reports stay in the intended location.
- [ ] Run `devtools/smoke --only 05-harnesses` with Claude Code, Copilot CLI and Codex installed. It checks every plugin's installation, hooks and skill list in each.
- [ ] Run `devtools/smoke` with an appropriate local setup. Inspect diagnostics even on success. A skipped plugin or unavailable source needs a separate coverage note. Avoid remote writes and preserve session history.

## Local upgrade

- [ ] In each cached-install profile, seed synthetic config and state through the installed tools. Include client plugin data, SQLite databases, provider and pricing caches, the archive, saved reports and launcher state. Record file hashes and check that SQLite databases open.
- [ ] Commit bumped plugin versions in the disposable origin. Run each client's `plugin marketplace update ai-dev-tools`, then `plugin update PLUGIN@ai-dev-tools`. In Codex run `codex plugin marketplace upgrade ai-dev-tools`, which also updates the installed plugins. Use a fresh invocation to verify the installed version and identify a file from the new revision. Compare state hashes before invoking the upgraded tools, then reopen the databases and reports.
- [ ] Use a separate profile with a synthetic installed version above `0.1.0` and test updating to a catalog at `0.1.0`. Record the actual versions and check whether state remains readable.

Last rehearsed on 24 December 2026 with Claude Code 2.1.357 and Copilot CLI 1.0.129. They installed all 14 and 11 supported plugins, respectively, from the hosted repository, and again from a Git URL backed by a local repository. Catalog refresh left cached installs on `0.1.0` until an explicit plugin update. Both clients then activated `0.1.1` for every plugin and left all 70 hashed synthetic config and state files unchanged. An earlier rehearsal without Drive Backup also covered a synthetic AI Usage `0.9.0` install updated to catalog version `0.1.0`, which kept its config.

That rehearsal predates the removal of three plugins, so the counts are higher than today's 13 and 11. A later hosted install check on 24 December 2026 at commit `24e9c6a` installed all 13 plugins of that commit from the GitHub URL in fresh Claude Code and Copilot CLI profiles, and Claude's installed files matched the repository. Copilot also accepted Review and Report, which were listed as Claude Code only then. Codex was not part of these rehearsals. The update rehearsal was not repeated.

With absolute-path registration, Claude Code reported the live folder's new version alongside the old cached version, then refreshed its cache on plugin update. With the source moved aside it still listed the cache. Copilot CLI reported the live version immediately, treated plugin update as a no-op, and stopped listing the live entries while the source was absent.

The hosted macOS job last passed on 23 December 2026 at `b1d6b6c`.

## Privacy and publication

- [ ] Inspect `git status --short --untracked-files=all` and the disposable commit with `git ls-tree -r HEAD`. Check paths, symlink targets, commit identity, manifests, docs, tests and fixture contents for private data. Run `devtools/validate --only 10-public-audit,12-gitleaks` in the disposable checkout and scan the whole history with Gitleaks in the real checkout (`gitleaks detect --source . --redact` on 8.18). Check the logs of earlier workflow runs too, because they become public with the repository. Where authorized, run `devtools/pi-pii-review` on staged public text. It sends text to a model.
- [ ] Verify the hosted repository's destination, visibility and branch. The workflow runs only by hand. Start it on the candidate commit if runner minutes allow. A result is not required for release: `devtools/validate` on Linux is the gate. State in the release notes when a commit has not run on macOS. Standard runners are free once the repository is public, so start it right after publishing.
- [ ] Test a fresh hosted install using `alarich/marketplace` and, for subsequent releases, update a previously installed version. Verify the client uses the intended version and preserves the user's configuration and data.
