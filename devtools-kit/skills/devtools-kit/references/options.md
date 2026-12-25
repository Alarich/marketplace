# Options that the user decides

Research first, then ask with a recommendation. A good question names the tool, what it would find or cost **in this repository**, and what happens on a yes. Look things up when you ask: the best linter changes from year to year, so don't answer from memory. Take version numbers from the package registry, not from a search result. If you can't search the web, say that your advice may be out of date.

Keep the research smaller than the setup. A count from the tool's check mode is enough, such as `ruff check --isolated --statistics` and `ruff format --isolated --check`. Without Git, recommend "not now" for a formatter without a trial, because there would be no diff and no way back.

## Code coverage

Ask whether to measure it and what should fail. Recommend this: changed lines need a share that the user picks, and the total may not fall. A high fixed total on an old project only invites tests without checks.

On a yes: one item in `validate.d` after the tests that reads what they recorded, instead of running them twice. Under `--changed`, judge only the changed lines, since the total is not known. Keep the limits in one file.

## Mutation testing

It changes the code in small ways and lists the changes that no test notices. It is the best measure of tests, and slow: every change runs tests again. Ask only where tests matter enough.

On a yes: a command of its own, `devtools/mutate`. By default it takes the changed lines, a path narrows it, and `--all` does everything. It works on a copy and finishes with exit 0 even if changes survive, because it advises and does not judge. **Never put it in `validate`, in a hook or in a required CI job.** A gate that takes half an hour gets bypassed. `validate` refuses an item that starts it.

## Linters, formatter and editorconfig

One style, enforced by tools, helps agents more than people: they copy the patterns they see, so one pattern gives one style, and the tool corrects them without anybody's time.

**What exists goes into `validate.d` at once, without asking**, as a check that changes nothing.

**Anything new needs a yes.** Before you ask:

1. List the languages with their share of the code, and what is configured already.
2. Search for the current best tool for each, for the versions in use here. Prefer one tool that lints and formats, fast enough for every run, with the fewest rules to configure.
3. Try it without changing anything: run its check mode on a scratch copy. Count the files it would rewrite and the faults that are left, and look which rules cause most.

Then ask. Say what you recommend for each language, how many files a first run would rewrite and how many faults need a person. Give these choices:

- **Now:** configure it, reformat everything in one commit of its own, and list that commit in `.git-blame-ignore-revs`.
- **Bit by bit:** configure it, and list today's files as exceptions. New and moved code must follow it, and the list may only get shorter.
- **Not now.**

A full reformat conflicts with every open branch and worktree. Name them in the question. The user decides whether the project is worth that now. On a yes, add an `.editorconfig` that agrees with the formatter, one item for each tool, `devtools/format` to apply it, and pinned versions, so that every machine gives the same answer. A formatting commit contains nothing else.
