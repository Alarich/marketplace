# Options that the user decides

Research first, then ask with a recommendation. A good question names the tool, what it would find or cost **in this repository**, and what happens on a yes. Look things up when you ask: the best linter changes from year to year, so don't answer from memory. Take version numbers from the package registry, not from a search result. If you can't search the web, say that your advice may be out of date.

Keep the research smaller than the setup. A count from the tool's check mode is enough, such as `ruff check --isolated --statistics` and `ruff format --isolated --check`. Without Git, recommend "not now" for a formatter without a trial, because there would be no diff and no way back.

## Code coverage

Ask whether to measure it and what should fail. Recommend this: changed lines need a share that the user picks, and the total may not fall. A high fixed total on an old project only invites tests without checks.

Count only the product. `devtools/` and Git hooks have no tests, so leave them out of the figures, the limits and the list of files that no test runs.

On a yes: one item in `validate.d` after the tests that reads what they recorded, instead of running them twice. Under `--changed`, judge only the changed lines, since the total is not known. Keep the limits in one file.

- **Never judge new code by old counts.** Measure and compare in one go, or store a checksum of the code and tests with the counts and refuse counts whose checksum differs.
- Tests often start programs as processes of their own. See that the tool counts in those too, or code that is tested well looks untested.
- Measuring can change what is tested, such as the version of the language that started programs use. If it does, keep the plain run too.
- Name the files that no test runs. Many tools leave them out of the total without a word.

## Mutation testing

It changes the code in small ways and lists the changes that no test notices. It is the best measure of tests, and slow: every change runs tests again. Ask only where tests matter enough.

On a yes: a command of its own, `devtools/mutate`. By default it takes the changed lines of the product, a path narrows it, and `--all` does everything. It never changes `devtools/`. It works on a copy and finishes with exit 0 even if changes survive, because it advises and does not judge. **Never put it in `validate`, in a hook or in a required CI job.** A gate that takes half an hour gets bypassed. `validate` refuses an item that starts it.

**It runs changed code, and changed code can do anything.** An `in` that becomes a `not in` can end every process of the user or delete the wrong folder. A copy of the repository does not protect against that.

- Run every changed program in a sandbox or container that has its own processes, no network, and can write only to its copy. Refuse to start without one. If there is none, list the files that send signals, delete files or write outside the project, and never change those. Tests can reach such a file through another one, so check what they start.
- First run the tests there without a change. If that control fails, the results mean nothing.
- Print each survivor, or at least each file, as soon as it is known. A run that is stopped otherwise loses everything.
- Give each program a memory and a time limit. A changed loop can be endless.

## Linters, formatter and editorconfig

One style, enforced by tools, helps agents more than people: they copy the patterns they see, so one pattern gives one style, and the tool corrects them without anybody's time.

**What exists goes into `validate.d` at once, without asking**, as a check that changes nothing.

**Anything new needs a yes.** Before you ask:

1. List the languages with their share of the code, and what is configured already.
2. Search for the current best tool for each, for the versions in use here. Prefer one tool that lints and formats, fast enough for every run, with the fewest rules to configure.
3. Try it without changing anything: run its check mode on a scratch copy. Count the files it would rewrite and the faults that are left, and look which rules cause most.
4. Read what a formatter would do to Markdown, even if you want it for another language. Some format every file type they know, and have broken the header of a `SKILL.md` and padded wide tables. Limit it to the file types you chose.

Then ask. Say what you recommend for each language, how many files a first run would rewrite and how many faults need a person. Give these choices:

- **Now:** configure it, reformat everything in one commit of its own, and list that commit in `.git-blame-ignore-revs`.
- **Bit by bit:** configure it, and list today's files as exceptions. New and moved code must follow it, and the list may only get shorter.
- **Not now.**

A full reformat conflicts with every open branch and worktree. Name them in the question. The user decides whether the project is worth that now. On a yes, add an `.editorconfig` that agrees with the formatter, one item for each tool, `devtools/format` to apply it, and pinned versions, so that every machine gives the same answer. A formatting commit contains nothing else.

A type checker belongs here too. Start with all of its rules and look at the real code behind the findings before you switch a rule off, because the ones that look noisy can hide a crash. Switch off what is left for tests or for one file, with the reason beside it.

Two traps when tools get their files or programs:

- `git ls-files --cached` still names files that were deleted or renamed without `git add`, and many tools fail on them. Skip names that don't exist, in one lister that all items share.
- An installer can remove what other projects use. `playwright install` deletes browsers of other versions from the folder that projects share. Give it a folder of its own with `PLAYWRIGHT_BROWSERS_PATH`, and set `PLAYWRIGHT_SKIP_BROWSER_GC=1`.
