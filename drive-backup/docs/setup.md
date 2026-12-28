# Set up drive-backup

## 1. Install the programs

You need Linux or WSL, Python 3.12 or newer, [restic](https://restic.net) 0.17 or newer and [rclone](https://rclone.org/downloads/). Put `restic` and `rclone` in `~/.local/bin` or `/usr/bin`, because the timer looks only there and in `/usr/local/bin`. Each backup uploads a copy of both programs for later restores. Install `gitleaks` too if you use `recovery.settings` or `recovery.crontab`.

## 2. Connect Google Drive

1. Create a project in the [Google Cloud console](https://console.cloud.google.com) and enable the Google Drive API.
2. Under [Google Auth Platform](https://console.cloud.google.com/auth/overview/personal), create a "Personal" app. Google ends the sign-in of an "External" app in "Testing" after 7 days.
3. Create an OAuth client of the type "Desktop app".
4. Run `rclone config` and add a `drive` remote called `gdrive` with that client ID and secret. Choose the scope `drive.file`, which shows rclone only the files it uploaded.

An app cannot see files that another app uploaded with `drive.file`. If you change the app later, you have to upload everything again.

## 3. Choose the files

    drive-backup init

Edit the config file it names. [configuration.md](../skills/drive-backup/references/configuration.md) explains the keys.

    drive-backup set-password    # only if you use private.sources
    drive-backup doctor
    drive-backup dry-run

Copy the password into a password manager. Nobody can open the encrypted backup without it, and the backup does not contain it.

## 4. Turn on the timer

    drive-backup schedule

This writes three units to `~/.config/systemd/user/` and starts the timer. The first backup starts at once if the computer has been on for more than 3 minutes. Run the command again if the plugin folder moves or changes with an update. The plugin checks this at the start of a session and offers it.

`scripts/alert` shows a notification after three failures in a row and then about once a day. It needs `notify-send` (`libnotify-bin` on Debian and Ubuntu) and a desktop that shows notifications. To see a test, run `drive-backup alert --now`.
