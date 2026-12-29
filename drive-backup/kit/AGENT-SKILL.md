---
name: restore-drive-backup
description: Get files back from the user's @FOLDER@ folder on Google Drive, or set up a new Linux or WSL computer from it. Use when the user hands you this file, wants files or old versions back from that backup, or is replacing their computer.
---

# Restore from @FOLDER@

You are helping the owner of this backup. If they have not said what they want, ask: a few files, everything, or a new computer set up. `RESTORE.md` in the same Drive folder has more detail.

## What is in the Drive folder

| Item | Contents |
|---|---|
| `repo/` | The ordinary backup. No password. |
| `private/` | The encrypted backup, if there is one. It usually holds settings and keys. The password is in the user's password manager. |
| `restore.sh` | Restores either backup into a new or empty folder. |
| `tools/` | The `restic` and `rclone` programs that `restore.sh` uses. |
| `CONTENTS.md` | Lists what each backup holds and leaves out. |
| `recovery/` | The owner's own setup script and copies of settings without keys, if they made any. |

`repo/` and `private/` are packed restic repositories. Never open, edit or move files inside them.

## Rules

- Restore only into a new, empty folder. Copy files to their original place only when the user asks. Before you replace an existing file, show the difference and ask.
- Never delete or change anything in the Drive folder. Do not run `restic forget`, `prune` or `unlock`, or `rclone sync`, `delete` or `purge` on it.
- Never ask for the password in chat and never print it. For `--private`, give the user the exact command to run in their own terminal, which asks for the password there. Without the password nobody can open `private/`. Tell the user if that is the case.
- Restored files include keys. Do not print their contents.
- Report a restore as finished only after `restore.sh` prints `Restored to ...`.

## 1. Reach the backup

You need Linux or WSL. The programs in `tools/` run only on the same processor type as the computer that made the backup. Compare the architectures in `CONTENTS.md` with `uname -m`. If they differ or are unknown, use installed programs as described in `RESTORE.md`. Check `restic version` and, for remote access, `rclone version`. Add `--system-tools` to each restore command and use `rclone config` instead of the bundled program. Check free space first with `df -h ~ /tmp`. On WSL, also check `/mnt/c`, because WSL's disk file grows there. `restore.sh` uses some space in `/tmp` and removes it afterwards.

Use the remote name before the colon in `@REMOTE@` wherever these instructions say `gdrive`. Check the connection with `rclone lsf gdrive:`. It should list `@FOLDER@/`. Then choose one of these.

**rclone is connected.** Download the script, instructions and tool architectures first.

    rclone copy "@REMOTE@" ~/backup-kit --include /restore.sh --include /CONTENTS.md --include /RESTORE.md
    cd ~/backup-kit

Compare `CONTENTS.md` with `uname -m` now. When using installed tools, skip the next download. Only if the bundled restic matches this machine and you want to use it, run this from `~/backup-kit`.

    rclone copyto "@REMOTE@/tools/restic" tools/restic

Add `--from "@REMOTE@"` to every `restore.sh` command below.

**The user wants everything, or cannot use rclone.** The user downloads the whole `@FOLDER@` folder from drive.google.com. The disk needs room for the zips, the unpacked copy and the restored files together. The folder arrives as several zips. Unpack them all into one place and check for files that the download skipped:

    mkdir ~/backup
    for z in "@FOLDER@"-*.zip; do python3 -m zipfile -e "$z" ~/backup; done
    cd ~/backup/"@FOLDER@"
    bash restore.sh --check

If the check names a missing file, the user downloads that file again into the same folder.

**The user wants a few files and rclone is not connected.** The user downloads `restore.sh`, `CONTENTS.md` and `RESTORE.md` in a browser. For installed tools, skip the tool download and run `rclone config`. For matching bundled tools, download `tools/` as well. `tools/` arrives as a zip. Unpack it so that `tools/` is beside `restore.sh`. In that folder the user runs this to connect Google Drive as `gdrive`:

    chmod +x tools/rclone && tools/rclone config

They must use the Google client ID that made the backup, or choose the full `drive` scope. Otherwise `tools/rclone lsf gdrive:` does not list `@FOLDER@/`. Add `--from "@REMOTE@"` to every `restore.sh` command below.

## 2. Restore

Run these in the folder that holds `restore.sh`. "Latest" means the last hourly backup. Check its time with `--list` and tell the user. The sizes in that list are for the whole version, not for the download.

    bash restore.sh --list                                          # saved versions, with IDs and times
    bash restore.sh ~/restored                                      # everything, latest version
    bash restore.sh --include /home/user/code/project ~/restored-one   # one file or folder, by its full original path
    bash restore.sh --snapshot ID --include PATH ~/restored-old     # an older version
    bash restore.sh --private ~/restored-private                    # settings and sign-ins; the user runs this

Restored files keep their original path under the new folder, for example `~/restored/home/user/code`. "Not in this version of the backup" means that the path is wrong or that the file did not exist then. Try an older `--snapshot`. If a restore stops halfway, start again with another new folder.

## 3. Set up a new computer

Restore the backups first. If you did not download the whole folder, get the rest of what you need with `rclone copy "@REMOTE@/recovery" ~/backup-kit/recovery` or from the browser. If `recovery/setup.sh` exists, read it, tell the user what it will do and run it with the restored folders. `bash recovery/setup.sh --help` shows the options. If the user does not have the password, `recovery/settings` holds copies of the main settings without keys.

Go through the list that the script prints at the end with the user. Find the cause of a failed step, fix it and run the script again.

Turn on scheduled jobs and the backup timer only if this computer replaces the old one. Otherwise both computers write to the same backup.
