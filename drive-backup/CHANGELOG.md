# drive-backup changelog

## 0.5.2

- Restores Python 3.9+ compatibility.

## 0.5.1

- `doctor` now quotes the password path in the `chmod` command it suggests, so the command also works for a path with spaces.

## 0.5.0

- Adds an on-demand estimate of repository growth and time to a chosen storage budget.

## 0.4.0

- Records bundled tool architectures and adds a restore option to use locally installed programs on a different processor.

## 0.3.0

- Adds an optional rotating integrity check that retries a failed pack group next time.

## 0.2.0

- Backs up selected live SQLite databases as checked copies in the encrypted snapshot.

## 0.1.5

- Requires Python 3.12 or newer.

## 0.1.4

- Stops prompting when the timer already uses another working copy of the same or a newer version.

## 0.1.3

- Needs Python 3.9 instead of 3.8, and shows failed backups through `notify-send` on every system, no longer through Windows.

## 0.1.2

- Keeps the password file out of the backup when its path holds a dollar sign, removes more kinds of keys from the readable copies of settings (`.netrc`, curl, fish, XML, `pass`, pairs of name and value), and also refreshes read-only settings.

## 0.1.1

- Asks for setup and offers its timer in Codex too.

## 0.1.0

Backs up chosen local files to Google Drive every hour, keeps every version, restores them to a new folder and offers to install or update its timer.
