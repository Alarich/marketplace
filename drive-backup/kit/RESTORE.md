# Restoring this backup

To have an AI agent do the restore, give it `AGENT-SKILL.md` from this folder.

If the encrypted backup includes `sqlite-exports`, these files are standalone SQLite copies. Restore into an empty folder, run `PRAGMA integrity_check` on each copy and stop the application before switching databases. Keep old journal and WAL files separate from restored copies.

You need Linux or WSL. The programs in `tools/` run only on the same processor type as the computer that made the backup. This folder holds two backups:

- `repo/` is the ordinary backup. It has no password.
- `private/`, if it exists, is encrypted. You need the password from your password manager, and nothing from the old computer.

`CONTENTS.md` lists what each one holds and leaves out.

The commands below restore `repo/`. For the other backup, add `--private` and type the password when asked:

    bash restore.sh --private ~/restored-private

`restore.sh` writes only to a new or empty folder and never changes the backup. You cannot open the files in `repo/` and `private/` directly, because restic packs them.

## Restore on another processor

Compare `uname -m` with the tool architectures in `CONTENTS.md`. If they differ, the entry is unknown or you prefer local programs, install [restic](https://restic.net/) 0.17 or newer for this Linux machine. For option C also install [rclone](https://rclone.org/). Use the copies on your PATH. For a downloaded backup, run these commands from its folder.

    restic version
    bash restore.sh --system-tools --check
    bash restore.sh --system-tools ~/restored

For option C, run `rclone version` and `rclone config` instead of running the bundled rclone. Add `--system-tools` to each restore command. Check the version and run `--check` before restoring.

## Choose a source

Choose one way to reach the backup. A and B work without rclone.

## A. Download it in a browser

1. In Google Drive, right-click the `@FOLDER@` folder and choose Download. Google splits it into several zip files. Wait for all of them.
2. In Linux or WSL, go to the folder with the zips and unpack them all into one place:

       mkdir ~/backup
       for z in "@FOLDER@"-*.zip; do python3 -m zipfile -e "$z" ~/backup; done

3. Check for missing files, because a large Drive download can skip some:

       bash ~/backup/"@FOLDER@"/restore.sh --check

   If the check names a missing file, download that file from Drive into the same folder here and check again.
4. Restore:

       bash ~/backup/"@FOLDER@"/restore.sh ~/restored

Make sure the disk has room for the zips, the unpacked copy and the restored files together. You can delete the zips after step 3.

## B. Google Drive for desktop on Windows

In the Drive folder, right-click `@FOLDER@`, make it available offline and wait for it to finish. Then run this in WSL, with your own drive letter and folder name:

    sudo mkdir -p /mnt/g && sudo mount -t drvfs G: /mnt/g    # only if /mnt/g is empty
    bash "/mnt/g/My Drive/@FOLDER@/restore.sh" --check
    bash "/mnt/g/My Drive/@FOLDER@/restore.sh" ~/restored

## C. Read it from Drive with rclone

This way uses the least disk space and suits a few folders. Download `restore.sh` and `CONTENTS.md` into one folder. In rclone, name the remote after the part before the colon in `@REMOTE@` (normally `gdrive`). If using installed tools, run `rclone config` and `bash restore.sh --system-tools --from "@REMOTE@" ~/restored`. Otherwise download the matching `tools/` folder as well and configure that same remote.

    chmod +x tools/rclone && tools/rclone config
    bash restore.sh --from "@REMOTE@" ~/restored

Use the Google client ID that made the backup. With another client ID, choose the full `drive` scope. Otherwise rclone cannot see these files.

## Set up a new computer

If this folder has `recovery/setup.sh`, the owner wrote it to install their programs and settings. Restore the backups, read the script and run it. With way C, download the `recovery/` folder first. In the folder that holds `restore.sh`, `bash recovery/setup.sh --help` shows its options. `recovery/settings`, if it exists, holds copies of the main settings without keys. Use those if you do not have the password.

## Other options

Restored files keep their original path under the new folder, for example `~/restored/home/user/code`.

    bash restore.sh --list
    bash restore.sh --include /home/user/code/project ~/restored-one
    bash restore.sh --snapshot ID ~/restored-old

If `tools/restic` is missing or does not run, install restic 0.17 or newer from <https://restic.net> and run `restore.sh` again. To restore without the script, use a new folder as the target:

    restic --insecure-no-password --no-lock -r repo restore latest --target ~/restored --overwrite never

If a restore stops halfway, start again with another new folder.
