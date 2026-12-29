# drive-backup

Hourly backup of local files to Google Drive that keeps every version and checks for corruption.

## Why

Drive's own sync copies deletions and damaged files to every computer. drive-backup only uploads. It keeps the old versions and never writes to the original files.

## How it works

restic splits files into chunks, stores a checksum for each one and uploads only new chunks through rclone. One run saves two backups in the Drive folder:

- `repo/` is the ordinary backup. It has no password, so anyone who can open the Drive folder can read it.
- `private/` is encrypted. Use it for settings, SSH keys and sign-ins.

Each run also uploads `restore.sh`, instructions for people (`RESTORE.md`) and for agents (`AGENT-SKILL.md`), a list of what the backup holds (`CONTENTS.md`), restic and rclone. A new computer needs nothing else except the password. `restore.sh` writes only to a new or empty folder and also works on a browser download without rclone.

## Install

Use Python 3.12 or newer as `python3`.

Claude Code

```text
/plugin marketplace add https://github.com/alarich/marketplace
/plugin install drive-backup@ai-dev-tools
```

GitHub Copilot CLI

```sh
copilot plugin marketplace add https://github.com/alarich/marketplace
copilot plugin install drive-backup@ai-dev-tools
```

Codex

```sh
codex plugin marketplace add https://github.com/alarich/marketplace
codex plugin add drive-backup@ai-dev-tools
```

Codex runs a plugin's hooks only after you trust them in `/hooks`, and asks again when an update changes them. Register the marketplace once per client. Start a new session after installation. The agent asks whether to set the plugin up, and [docs/setup.md](docs/setup.md) covers the Google Drive connection, the files and the timer.

Once configured, a second session hook compares the installed timer files with the plugin's. If only the folder differs and it holds an executable copy of the same or a newer version, the hook stays quiet. For missing or outdated files, the agent asks whether to run `drive-backup schedule`. If you decline, it recommends disabling the plugin.

## Usage

`drive-backup` below means `<plugin root>/bin/drive-backup`.

```sh
drive-backup doctor                           # check the setup
drive-backup dry-run                          # show what would be uploaded
drive-backup backup
drive-backup check                            # download and verify 5%; "check 100%" does everything
drive-backup check rotate                     # verify the next of 20 pack groups
drive-backup snapshots
drive-backup growth 10000000000               # measure against a 10 GB repository budget
drive-backup versions PATH                    # every saved version, including deleted files
drive-backup get SNAPSHOT PATH [NEW_FOLDER]   # copy one version out
```

Run `growth` between backups. It lists every object in the selected repository and keeps up to 31 local size samples at least a day apart. A repeat within a day shows the current size without saving another point. The fastest and slowest intervals give a range in days. Flat or falling intervals leave the upper end unknown. Omit the budget to see growth alone. This measures one repository, excluding the restore kit and unrelated Drive storage. The timer never runs this scan.

Use `drive-backup check rotate` repeatedly to cover old packs. Each success advances one of [restic’s numbered groups](https://restic.readthedocs.io/en/stable/045_working_with_repos.html#checking-integrity-and-consistency). A failed group stays due. The next group is saved per repository in the local data folder, so a new machine starts at group 1. Packs added to a group already checked wait for the next cycle. Use `check 100%` for an immediate full read. These checks do not prune data or change the timer.

Put `--private` first to use the encrypted backup, for example `drive-backup --private versions ~/.bashrc`. To leave something out once, add a restic flag: `drive-backup backup --exclude '*.mp4'`.

`drive-backup schedule` starts a systemd user timer. It runs a backup 3 minutes after the computer starts and then 1 hour after each run ends. A unit it changes is kept beside the new one as `.bak-XXXXXXXX`. `systemctl --user status drive-backup` shows the last result. A listed path that no longer exists is skipped, and older snapshots keep it. After three failures in a row you get a desktop notification through `notify-send`.

## Configuration

`drive-backup init` writes `~/.config/ai-dev-tools/drive-backup/config.json`. The tool does nothing until you list files there. `AI_DEV_TOOLS_CONFIG_HOME`, `AI_DEV_TOOLS_DATA_HOME` and the XDG variables change the folders. [configuration.md](skills/drive-backup/references/configuration.md) explains every key and has an example.

A `recovery/` folder beside the config is uploaded too. Put your own setup script for a new computer there.

## Data

```text
~/.config/ai-dev-tools/drive-backup/config.json
~/.config/ai-dev-tools/drive-backup/recovery/                # optional, uploaded without encryption
~/.local/share/ai-dev-tools/drive-backup/password            # mode 600, never uploaded
~/.local/share/ai-dev-tools/drive-backup/recovery-settings/  # keyless copies of the listed settings
~/.config/systemd/user/drive-backup*                         # written by schedule
```

Keep the password in a password manager as well. Nobody can open the encrypted backup without it.

## Limits

- It needs Linux or WSL with systemd. The uploaded copies of restic and rclone run only on the same processor type as the computer that made the backup. On another processor, follow [the recovery guide](kit/RESTORE.md#restore-on-another-processor) and use `--system-tools` if `bash restore.sh --help` lists it. With an older kit, omit the flag. The older script tries installed tools when the bundled copies cannot run.
- The timer runs the plugin folder that `schedule` was run from. A hosted install gets a new folder with each version, so accept the update when the agent offers it. Before you uninstall the plugin, run `systemctl --user disable --now drive-backup.timer`.
- It never deletes old versions, so the Drive folder keeps growing.
- A changing file may be saved half-written. For standalone SQLite databases, list absolute file paths in `private.sqlite` to capture committed writes, including those in the write-ahead log. Follow [the restore instructions](skills/drive-backup/references/configuration.md#live-sqlite-databases). Keep applications with coordinated checkpoints or decision journals on their own recovery procedure.
- It does not follow mounts of other file systems inside a listed folder.
- A symlink is saved as a link. To back up what it points to, list that path.

## Development

Run `devtools/validate --plugin drive-backup` from the marketplace root. The tests write only to temporary folders and use a local folder in place of Google Drive. The end-to-end ones are skipped without restic and rclone. With a local clone the timer runs the working tree, so finish an edit before the next run.
