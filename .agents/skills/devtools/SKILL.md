---
name: devtools
description: The manual for this repository's development commands in devtools/. Read it before you check, build, test, format or release anything here, before you write a script for a job that could come back, and when a devtools command fails or is slow.
---

# Development commands

Use these commands instead of working a procedure out by hand. `devtools/help` lists them, and each explains itself with `--help`.

| When | Command |
|---|---|
| You want to see what exists | `devtools/help` |
| `23-wiki` failed, or a change alters what `openwiki/` describes | `devtools/wiki`, to [refresh the pages](../../../docs/openwiki.md#refresh-after-a-change) |
| A new machine, or a tool "is not installed" | `devtools/install`: pinned checkers, pytest, `openwiki`, `gitleaks`, `restic` and `rclone`. It names missing system packages, and `--hooks` turns on the Git hooks |
| While you work | `devtools/validate --changed` |
| You work on one plugin and want only its tests | `devtools/validate --plugin NAME` |
| One check failed | fix the cause, then `devtools/validate --only ITEM` |
| Before a handoff, commit or push | `devtools/validate`, once |
| Python or Markdown layout is wrong | `devtools/format` |
| Coverage failed, or you want to know which lines no test runs | `devtools/coverage PATH` |
| You want to know whether the tests would notice a mistake | `devtools/mutate PATH` |
| Validation feels slow | `devtools/validate --timings` |
| You changed a helper in `lib/` or a file in `devtools-kit/kit/` | `devtools/build` |
| You changed a plugin and want to see it work with the real setup | `devtools/smoke --only NAME`, or all without a name |
| You changed a hook, or how a skill finds its files | `devtools/smoke --only 05-harnesses` |
| A model should look for private data in the staged files, which patterns can miss | `devtools/pi-pii-review` |

## Special here

- `devtools/smoke` uses the real configuration and data of this machine. It pulls from the configured hosts and reads from GitHub, writes only local data and never calls a model. A plugin that is not set up is skipped. It is no part of `validate`, so run it by hand.
- `05-harnesses` is the exception in `smoke`: it installs every plugin in each supported client, for real but with throwaway profiles and a stand-in model, and checks hooks and skills there. It touches none of your setup. `tests/harness/run.py NAME` checks one client.
- `devtools/pi-pii-review` sends the staged text to the model behind the `pi` command, which can cost money. It is no part of `validate`, and an opt-in setting adds it to the pre-commit hook.
- The pre-commit and pre-push hooks run the full `validate` in a temporary clone of what is staged or pushed, so a commit takes as long as the full run. After a failure the full output stays for a day in the folder that the report names, inside the Git folder.
- The checkers and pytest have pinned versions in `devtools/lib/requirements.txt`. Items start them with `devtools/lib/tool NAME`, never from the `PATH`.
- `80-pytest` runs the pytest tests once, with Python 3.9, the oldest version that the README promises, including default macOS. It counts the lines that ran and compares them with `devtools/lib/coverage.toml`. Changed lines need the share named there, and no part may fall below its floor. Raise a floor when you add tests, and never lower one.
- `25-ty` checks types for Python 3.9 with the settings in `ty.toml`. Fix the cause of a finding. `# ty: ignore[RULE]` is only for one that is wrong, with the reason.
- `22-typos` reads all files. A word that is right goes into `typos.toml`.
- `devtools/mutate` changes the code and runs it, so it works only in a sandbox (bubblewrap, Linux). Never take that away, because a changed program could end your processes or delete your files. A file takes minutes, so give it a path, or `--sample 50`.
- `85-plugin-suites` runs `tests/<plugin folder>/run.sh` of each plugin that has one.
- `devtools/lib/run_parts.py`, `devtools/lib/related_tests.py`, `devtools/help` and `devtools/validate.d/05-devtools` are copies. Edit them in `devtools-kit/kit/` and run `devtools/build`.

## Reading a result

- Exit 0 means it worked, 1 that something failed, 2 that the command was used wrongly.
- Failures are printed at the end with the command that reruns each. The full output is in the folder that the last line names, so don't run it again to see more, and don't pipe it into `tail`.
- "Everything runs" under `--changed` comes with its reason. If it says that no item names a file as input, add the file to the item that reads it.
- Never weaken a check to make it pass. If a check is wrong, say so and fix the check as its own change.

## What --changed runs

The checks whose `inputs` you changed, the two scans for private data, the shared tests `tests/test_*.py`, and the tests in `tests/<plugin folder>/` of each changed plugin and of the plugins that use it. `USED_BY` in `devtools/lib/plugin-folders.py` lists who uses whom. Add a line when a plugin starts to use another one. A change in `lib/`, `tests/fixtures/` or the folder `devtools/lib` can affect every plugin, so it runs all their tests. The search in `devtools/lib/related_tests.py` is not used here, because plugin tests start programs whose names it can't follow.

A new plugin also needs its folder in `@plugins` in `devtools/lib/inputs.txt`.

## Adding and changing commands

- Never repeat a procedure by hand twice. Add or fix a command in the same change. First look whether an existing one can take it. A one-time job needs no command.
- When a build step, a path or a name changes, update the command, not a note.
- Line 2 of a command says what it does, and `--help` explains it. A run prints what the reader needs and no more.
- A command with one clear job is one file. When it grows parts that make sense on their own, move each to `devtools/<command>.d/NN-name`. They are found and run by themselves, and the command only hands over to `devtools/lib/run_parts.py`.
- A new check is a new file in `devtools/validate.d/`. Name its inputs, so that `--changed` can use it. The top of `devtools/lib/run_parts.py` explains all the lines an item can have. macOS runs the items too, with Bash 3.2 and BSD tools: no `mapfile` and no options that only GNU tools have.
- A check that has nothing to do here ends with exit 77 and has a line in `devtools/lib/allowed-skips.txt`.
- Helpers that items share are in the folder `devtools/lib`, never in a `.d` folder.
- Never give anything in `devtools/` or `.githooks/` tests, and never count it in coverage. Try a change by running it. The plugin `devtools-kit/` is a product, so all of it is tested and counted, `kit/` included.
- Add or change the command's row in the table above. `devtools/validate` fails if one is missing.
