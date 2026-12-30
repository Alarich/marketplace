# The devtools standard

Agents are the main users. They can't see what a tool did, only what it says, and they pay for every line and every wait. So a result must be enough to act on, and "ok" must never mean "did not run".

## Layout

- **Every development command is an executable `devtools/<command>`.** One place means that an agent finds the command instead of writing its own. Product programs stay elsewhere, such as in `bin/`.
- **One clear job is one file.** When a command grows parts that make sense on their own, it becomes a wrapper of a few lines over `devtools/<command>.d/NN-name`. The items are found and run by themselves, so a new one needs no registration that somebody can forget. Don't split a tool whose parts can't be named clearly.
- **Shared code is in `devtools/lib/`.** `devtools/help` lists the commands.
- **The manual is a skill, `.agents/skills/devtools/SKILL.md`,** with a link in `.claude/skills/`. It says when to use which command. An item of `validate` fails if a command is missing in it, because a manual that lags behind is worse than none.

## Every command

- Line 2 says what it does. `--help` says how to use it, what it changes, and whether it needs a network or costs money. `--help` never starts the work.
- Exit 0 means it worked, 1 that it failed, 2 wrong use. Wrong use prints the error and the help, and does nothing.
- A run prints what the reader needs and no more. A failure names the cause and the next command. A missing program comes with its install command.
- It works from any folder and in a Git worktree. Temporary files get a folder of their own, because two agents may run it at the same time.
- What deletes or overwrites shows first what it would do, and does it with `--apply`.

## devtools/validate

- **One gate.** Without options it runs everything, changes no tracked file and needs no network. A check that costs money or needs a live service is a command of its own, `devtools/validate-live`.
- **Every configured linter, formatter check, type checker and test suite is an item.** What is not in the gate stops being true.
- **It passes in a fresh clone.** Checks use only files that Git has, and make stand-ins for private or generated ones. Otherwise the gate works in one folder and fails in every worktree.
- **All items run, then all failures are listed**, so an agent can fix them in one round.
- **Nothing is skipped in silence.** An item that can't be executed, or whose program is missing, is a failure. Allowed skips are listed with a reason and counted. A passing item stays silent, except for lines with `note:`, `warning:` or `skipped:`.
- **Every item has a time limit,** the full output is kept in a log, of which a failure shows the last 150 lines, and only one full run goes on in a checkout. Several agents would slow each other down and repeat work.
- **`--changed` runs what the changes can affect.** On a feature branch it uses the merge base with the last fetched default branch on `origin`, falling back to the local branch if the tracking ref is absent. It counts uncommitted, new and renamed files. Items name their `inputs`. When something is unknown, everything runs: a slow answer is better than a wrong one.
- **`--timings`** shows where the time goes. Judge by processor time, since other work changes the clock.
- **An item that needs another one** says so with `after:`, so that one broken build is one failure and not ten. A coverage item judges nothing if the tests failed.
- **Slow checks get their own command** if they would make people avoid the gate. Mutation testing is always `devtools/mutate`.
- **Agents use `--changed` while working** and the full run once, before a merge or handoff. Git hooks and CI run it too.

## Related tests

`devtools/lib/related_tests.py` prints the test files that a change can affect: by name, by use through other files, by the names of changed functions, and by group. If one test of a group is chosen, the whole group is. If a change leads to no test, all are printed.

**A test that searches folders needs a comment `inputs: src/ *.toml`.** Nothing in it names the files it reads. In one large repository names and imports alone missed half of what the tests read, and this closed the gap. A test that reads everything says little about a single file, so leave the comment out there and run it as an item of its own.

**Groups matter.** Names and imports miss tests that reach code through a program, a service or a file. The group says "these belong together". Use what the test system has: a pytest marker, a PHPUnit `#[Group]`, a JUnit `@Tag`, a Playwright `tag`, an NUnit category. For a system without groups, write a comment `group: NAME`. Name it after the feature. A group about how a test runs, such as `nightly`, belongs in `broad groups:` in `devtools/lib/inputs.txt`.

An item for tests looks like this. Adapt the last line to the test system:

```bash
#!/usr/bin/env bash
# Run the unit tests, or with --changed those that the changes can affect.
# inputs: src/ tests/ pyproject.toml
# needs: pytest (uv tool install pytest)
set -euo pipefail
tests="$(devtools/lib/related_tests.py 'tests/**/test_*.py')"
files=()
while IFS= read -r file; do files+=("$file"); done <<<"$tests"
exec pytest -q "${files[@]}"
```

To check for missed failures, save the selected paths in a temporary file before running tests. Run full validation at the same revision and keep its exit status. From the completed test report, save the failed test files, one repository-relative path per line. Run `devtools/lib/related_tests.py --audit SELECTED FAILED` with those two files. An empty failure list means no failures were reported. Never use an incomplete report or substitute the audit for full validation. For each miss, check the dependency and add an `inputs:` comment or group.

Keep the assignment on its own line. Inside `<( )` or a pipe, a failure of the search would be lost. If the test system has its own way to find related tests, such as `vitest related` or `jest --findRelatedTests`, use the union of both.

In a repository of many packages, a folder rule is simpler and safer: a change in a package runs all tests of that package and of those that use it. Keep a short list of who uses whom, and run everything for a file outside the packages. Use the search inside a package whose tests are slow.

## When not to use the runner

A command with items gets the repository root as its folder, and what passing items print goes to a log. Write a plain script if the command needs the caller's folder or Git index, or if its output is the result. A program that starts other checks passes on their environment: clear coverage variables, or it writes counts into the checkout. A hook that checks a temporary clone sets `DEVTOOLS_STATE` to a folder outside it, or the log of a failure is deleted with the clone.

## Building tools

- **Development commands have no tests, and coverage and mutation testing leave them out.** That covers `devtools/`, Git hooks and the helpers behind them. Every run uses them, so a fault shows at once, while their tests slow the gate down for the product. Try a new or changed command by running it, a check once with a fault planted.
- **Never repeat a procedure by hand twice.** Add or fix a command in the same change. Look first whether an existing one can take it.
- **Not everything is a tool.** A one-time job is not, and neither is a check for something that never happened.
- When a path, build step or name changes, the command changes, not a note about it.
- Never weaken a check to make it pass.
