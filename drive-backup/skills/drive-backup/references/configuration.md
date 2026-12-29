# drive-backup configuration

All settings are in one file, `<config home>/drive-backup/config.json`. The config home is `$AI_DEV_TOOLS_CONFIG_HOME`, else `$XDG_CONFIG_HOME/ai-dev-tools`, else `~/.config/ai-dev-tools`. `drive-backup paths` prints the resolved path. The timer does not see variables from the user's shell, so a scheduled backup needs the default location.

The agent edits this file itself. Run `drive-backup init` to create it, fill in the user's answers, then run `drive-backup doctor`. The tool ignores unknown keys with a warning and stops at a value of the wrong type.

## Ask at setup

Tell the user first that anyone who can open the Drive folder can read the ordinary backup, and that nobody can open the encrypted one without its password. Then ask:

- Which folders to back up, and which projects or names to leave out.
- Which settings and keys to put in the encrypted backup, such as `~/.config` and `~/.ssh`.
- What the Drive folder is called.

If something in `private.sources` is inside a folder in `sources`, add it to `exclude` too. Otherwise the ordinary backup also contains it.

## Keys

| Key | Type | Default | What it does |
| --- | --- | --- | --- |
| `remote` | string | `gdrive:drive-backup` | The rclone path of the backup folder. A plain local path also works. |
| `password_file` | string | empty, which means `<data home>/drive-backup/password` | Where the password of the encrypted backup is stored. Both backups always leave out this file and the default one. |
| `sources` | list of strings | `[]` | Files and folders in the ordinary backup. `~` is the home folder and `*` works. |
| `exclude` | list of strings | `[]` | What the ordinary backup leaves out, as restic patterns. `node_modules` matches that name anywhere, and `~/code/work` matches one folder. |
| `private.sources` | list of strings | `[]` | The same as `sources`, for the encrypted backup. |
| `private.sqlite` | list of strings | `[]` | Standalone live database files to copy and verify in the encrypted snapshot. |
| `private.exclude` | list of strings | `[]` | The same as `exclude`, for the encrypted backup. |
| `recovery.settings` | list of strings | `[]` | Settings files or folders, relative to the home folder. Each backup uploads readable copies of them to `recovery/settings` without the lines that set a key. This needs `gitleaks`. With this empty and `recovery.crontab` off, the next backup removes earlier copies from Drive. |
| `recovery.crontab` | boolean | `false` | Also copies the crontab there, with the same check. |

Both backups also leave out files that can be installed or built again, such as `node_modules`, `site-packages` and folders tagged as caches. The full list is `REINSTALLABLE` in `config.py`, and `CONTENTS.md` in the Drive folder repeats it.

A `recovery/` folder beside `config.json` is uploaded as it is, without encryption. Put a script that sets up a new computer there, for example `recovery/setup.sh`. Never put keys in it.

## Live SQLite databases

Before enabling this, rerun `drive-backup schedule` from version 0.2.0 or later if a timer is installed. Older versions ignore `private.sqlite`. When ordinary sources are configured, first put literal parent directories for each database and the export folder in the ordinary `exclude` list. Put these exclusions after all negated (`!`) and variable-led rules. Keep them during rollback. You can instead list a database plus its `-wal`, `-shm` and `-journal` paths individually. Existing ordinary snapshots are unchanged.

For example, for a dedicated private state directory and default data location, add `"exclude": ["~/state", "~/.local/share/ai-dev-tools/drive-backup/sqlite-exports"]` at the top level and `"sqlite": ["~/state/library.db"]` inside `private`. Merge any existing exclusions and keep other files you want to back up under that directory in `private.sources`. Use absolute or home-relative paths with distinct filenames. Keep links, recovery settings, the readable recovery folder and any alternate names for the same files separate. The original paths and their journal, WAL and SHM files are excluded from both file backups. Older backups remain unchanged.

Run `drive-backup --private dry-run` and then `drive-backup backup`. The plugin copies one database at a time with the SQLite backup API. Each copy needs space under the data folder printed by `drive-backup paths`. A busy database has five minutes to copy. Each copy must pass an integrity check. A dry run checks the staged paths against exclusions before publishing the private snapshot. The final listing checks their sizes again. A failure identifies the position in the list starting at one. Use the snapshot ID from a successful run. A crash can leave the owner-only `sqlite-exports` folder. Check for an active backup before moving a stranded folder aside.

For a data folder of `/home/example/data`, use `drive-backup --private get SNAPSHOT /home/example/data/sqlite-exports/library.db NEW_FOLDER`. Check the restored file in the empty destination with `sqlite3 NEW_FOLDER/library.db 'PRAGMA integrity_check'` before switching over. Each file has its own point in time. Keep multi-file transactions and applications with a separate decision journal on their dedicated checkpoint procedure.

## Worked example

```json
{
  "remote": "gdrive:my-backup",
  "sources": ["~/code", "~/notes"],
  "exclude": ["~/code/work-project", "~/code/keys", "*.iso"],
  "private": {
    "sources": ["~/.config", "~/.ssh", "~/.bashrc", "~/code/keys"],
    "exclude": ["~/.config/google-chrome"]
  },
  "recovery": {
    "settings": [".bashrc", ".gitconfig"],
    "crontab": true
  }
}
```
