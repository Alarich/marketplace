# devtools-kit changelog

## 0.1.10

- Restores Python 3.9+ support for the kit and Rust cache installer when `tomli` is installed on Python 3.9 or 3.10.

## 0.1.9

- Compares feature branches with the last fetched default branch so a stale local branch no longer expands `--changed`.

## 0.1.8

- Compares a saved test selection with failures from the full run and flags missing dependencies.

## 0.1.7

- Raises the minimum supported Python version for the kit and its development commands to 3.12.

## 0.1.6

- Adds a reversible, checksum-verified sccache installer for Rust repositories.

## 0.1.5

- Adds the `optimize-ci` skill to speed up local checks and GitHub Actions while verifying that they still catch faults.

## 0.1.4

- Keeps development commands free of tests and out of coverage, and needs Python 3.9 instead of 3.8.

## 0.1.3

- Makes an item wait for a neighbour that it needs, ends a run with a wrong time limit before anything starts, and finds the tests of a changed function whatever the Git settings are.

## 0.1.2

- Warns about what goes wrong with coverage, mutation testing, formatters and browsers, and asks for a control run before faults are planted.

## 0.1.1

- Shows the setup as a dry run on request, and proves that the checks pass in a fresh clone and notice changed limits.

## 0.1.0

- Sets up or updates `devtools/` in a repository, with a shared runner, `validate --changed`, a search for related tests and a manual for agents.
