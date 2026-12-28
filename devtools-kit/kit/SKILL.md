---
name: devtools
description: The manual for this repository's development commands in devtools/. Read it before you check, build, test, format or release anything here, before you write a script for a job that could come back, and when a devtools command fails or is slow.
---

# Development commands

Use these commands instead of working a procedure out by hand. `devtools/help` lists them, and each explains itself with `--help`.
The development commands require Python 3.12 or newer.

| When | Command |
|---|---|
| You want to see what exists | `devtools/help` |
| While you work | `devtools/validate --changed` |
| One check failed | fix the cause, then `devtools/validate --only ITEM` |
| Before a merge or a handoff | `devtools/validate`, once |
| Validation feels slow | `devtools/validate --timings` |

## Reading a result

- Exit 0 means it worked, 1 that something failed, 2 that the command was used wrongly.
- Failures are printed at the end with the command that reruns each. The full output is in the folder that the last line names, so don't run it again to see more, and don't pipe it into `tail`.
- "Everything runs" under `--changed` comes with its reason. If it says that no item names a file as input, add the file to the item that reads it.
- Never weaken a check to make it pass. If a check is wrong, say so and fix the check as its own change.

- "Nothing was checked" and "No check covers" are not a pass. Test such a change another way and say how.

## What is special here

- (Fill in or remove: slow items, shared devices, commands that cost money, code that no check covers.)

## Tests and groups

`--changed` picks the tests that are named like a changed file, use it or share a group with such a test. Give each test the group of the feature it covers, with the test system's own group, marker, tag or label. A missing group means that a related test can be left out until the full run.

## Adding and changing commands

- Never repeat a procedure by hand twice. Add or fix a command in the same change. First look whether an existing one can take it. A one-time job needs no command.
- When a build step, a path or a name changes, update the command, not a note.
- Line 2 of a command says what it does, and `--help` explains it. A run prints what the reader needs and no more.
- A command with one clear job is one file. When it grows parts that make sense on their own, move each to `devtools/<command>.d/NN-name`. They are found and run by themselves, and the command only hands over to `devtools/lib/run_parts.py`.
- A new check is a new file in `devtools/validate.d/`. Name its inputs, so that `--changed` can use it.
- Commands and checks in `devtools/` have no tests of their own and count in no coverage. Try a change by running it.
- Add or change the command's row in the table above. `devtools/validate` fails if one is missing.
