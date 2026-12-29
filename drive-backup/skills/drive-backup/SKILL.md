---
name: drive-backup
description: Manage the user's Google Drive backup and get back earlier versions of files. Use when the user wants an old, previous, overwritten, corrupted or deleted file or folder back ("get yesterday's version of X", "I deleted Y", "what did this look like before"), asks whether backups are working, or wants to set up, run, check, schedule, include or exclude something in the backup, or restore everything. Not for undoing committed changes in a git repository when git already has them.
---

# drive-backup: versions of local files on Google Drive

`drive-backup` below means the executable `${CLAUDE_PLUGIN_ROOT}/bin/drive-backup`. If that variable appears unexpanded, the plugin root is the folder two levels above this skill's real folder, after resolving symlinks.

An hourly systemd timer saves new and changed files as snapshots. Each snapshot shows every file as it was at that time. Snapshots share unchanged data. One run saves two backups:

- The ordinary backup has no password. `sources` and `exclude` in the config define it.
- The private backup is encrypted and holds settings, keys and sign-ins. `private.sources` and `private.exclude` define it. Put `--private` first to use it: `drive-backup --private versions ~/.bashrc`.

## Readiness check

Run `drive-backup doctor` if a command fails or before you change the setup. It shows what is missing. Getting a file back does not need it.

## Setup and configuration

The config is `~/.config/ai-dev-tools/drive-backup/config.json` by default. `drive-backup paths` prints the real path. Edit it yourself. [references/configuration.md](references/configuration.md) explains every key, what to ask at setup and a worked example. `docs/setup.md` in the plugin root covers the first setup, with the Google sign-in and the timer.

After a change to the config, run `drive-backup dry-run`.

## Get an earlier version of a file

1. If git tracks the file, try git first: `git log --oneline -- PATH`, then `git show COMMIT:./PATH`. Edits from the last hour may be in neither git nor a snapshot. Tell the user if so.
2. List the versions with `drive-backup versions PATH`. This also finds deleted files. If you do not know the path, search by name: `drive-backup versions '*invoice*'`. Each row shows a snapshot ID, modified time and size, newest first. Snapshots with an identical copy share one row.
3. Pick the version that matches the time or content the user described. If you are unsure, copy out the likely ones and compare them.
4. Copy it out with `drive-backup get SNAPSHOT PATH [NEW_FOLDER]`. The default folder is `~/restored/<time>`. The command never changes the original.
5. Show the `diff` against the current file and say which version you copied. For a file from the private backup, or any file that may hold keys, never print the contents or the `diff`, because session logs may be in the ordinary backup. Say only whether it differs (`cmp`) and give the user the `diff` command.
6. Replace the current file only if the user asked for that. First keep a copy beside it: `cp -aT --backup=numbered PATH PATH.before-restore`.

If you find no version, check three things: whether `exclude` leaves the file out, whether the path is under `sources` or `private.sources`, and whether the file existed for less than an hour. Paths in `private.sources` need `--private`.

## Everything else

| Need | Command |
|---|---|
| Is it working? | `systemctl --user status drive-backup.service` and `systemctl --user list-timers drive-backup.timer` |
| Recent runs and errors | `journalctl --user -u drive-backup.service -n 40 --no-pager` |
| All snapshots | `drive-backup snapshots` |
| Back up now | `systemctl --user start drive-backup.service` |
| Preview without uploading | `drive-backup dry-run` |
| Measure storage | `drive-backup growth` or `drive-backup growth BUDGET_BYTES`. Use a separate budget for each repository. |
| Look for damage | `drive-backup check` (random 5%), `drive-backup check rotate` (next of 20 groups) or `drive-backup check 100%` (downloads everything) |
| Include or exclude | edit the config, then `drive-backup dry-run` |
| Turn on or update the timer | `drive-backup schedule`; run it again if the tool moves. A session hook offers this when the installed units are missing or differ. Ask the user first |
| Google sign-in expired (`invalid_grant` in the log) | the user runs `rclone config reconnect REMOTE:` in their own terminal |
| Restore everything or set up a new computer | follow `RESTORE.md` in the Drive folder; one route needs no rclone |

A failed run may still have saved most files. "Skipped, no longer exists" in the log names a listed path that is gone. That is not a failure, and older snapshots keep it. After three failures in a row the user gets a desktop notification. Report a backup as healthy only after seeing a recent successful run.

## Rules

- Anyone who can open the Drive folder can read the ordinary backup. Add new files with keys or sign-ins to both `private.sources` and `exclude`.
- Never print, read out or copy the backup password, because session logs may be in the ordinary backup. The user opens the file in their own terminal.
- Never delete, rename or edit files inside `repo/` or `private/` on Drive, and never run `restic forget`, `prune`, `unlock --remove-all` or `rclone sync/delete/purge` on it unless the user explicitly asks to delete old versions.
- Never use `rclone link` on it, because that makes a public link.
- Nothing deletes old versions yet. Say so if the user asks about space or slow runs.
