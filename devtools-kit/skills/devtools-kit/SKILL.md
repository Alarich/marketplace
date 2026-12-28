---
name: devtools-kit
description: Set up, unify or update a repository's development commands in devtools/, so that every repository has the same validate command, --changed, self-loading checks and agent manual. Use when the user asks to set up, add, fix, unify, migrate or update devtools, a validate command, a check gate or a bin/ folder of development scripts, or to add code coverage, mutation testing, linters, formatters or an editorconfig to one, also as a dry run that only shows the plan. Not for running checks in a repository that is already set up; its own devtools skill covers that.
---

# Set up devtools

"Set up devtools" means: change this repository's tooling until it follows [the standard](references/standard.md). Read that file first. It has every rule with its reason, and you need the reasons when an existing tool does not fit.

`devtools-kit` below is `${CLAUDE_PLUGIN_ROOT}/bin/devtools-kit`. If that variable is not expanded, the plugin root is two folders above this skill's folder. The kit and the copied development commands require Python 3.12 or newer on Linux, macOS or WSL. The repository works without the plugin afterwards.

## Dry run

If the user asks for a dry run, a plan or a preview, change nothing in the repository, not even its Git state. Do step 1 there without running a check that writes into the folder. Do steps 3 and 4 in a scratch copy, with the isolation that step 4 describes and without private data. A plan that nobody ran is a guess.

Then report the files you would add, move and edit, with the path of the full diff, what you proved, what you could not try, and the questions of step 2. Compare the list of files with sizes and times from before and after, and say that the repository is unchanged only if they agree.

## 1. Look, change nothing

Find out and write down:

- the repository's instructions (`AGENTS.md`, `CLAUDE.md`, contribution guide) and whether other agents have uncommitted work here. If they do, use a worktree.
- whether something is running from this folder. A live process may read, hash or reload its files, so that even a comment in a test breaks it. Leave those files alone until it ends, and report what you left.
- whether this is a Git repository. Without Git, `--changed` runs everything, and inputs and related tests have no effect yet. Fill in the inputs anyway, recommend a local repository in your report with the private and generated files it must ignore, and compare a list of files with sizes and times where this text says `git status`.
- every development command: `devtools/`, `bin/`, `scripts/`, `tools/`, `Makefile`, `justfile`, the scripts in `package.json` or `composer.json`, CI jobs, Git hooks and agent hooks. For each: what it does, who calls it, how long it takes and whether it changes, sends or pays for anything.
- the languages, test systems and how tests are grouped, and every linter, formatter, type checker and `.editorconfig` that is already configured.
- what runs now, and whether it passes. Run the existing checks before you touch them. A check that already fails is a finding for the user, not something your change caused or may hide.

A program in `bin/` that users of the product run is not a development command. Leave it.

## 2. Ask once

Some things cost the user time or change their code, so they decide. Put all questions in one message, each with your recommendation and what it would mean here. [Options](references/options.md) says how to research and word them:

1. **Code coverage**: measure it, and with which limit?
2. **Mutation testing**: add `devtools/mutate`?
3. **Linters, formatter and editorconfig**: which, and when may they rewrite the code?
4. Anything you would remove, or whose behaviour callers would notice.

Skip a question that the user or the repository has already answered. If nobody can answer now, do the rest, add none of these, and put the questions in your report. **Never install a new linter or formatter, and never run one that rewrites files, before the user said yes.**

## 3. Set up

1. Run `devtools-kit install`. It adds the shared files and never replaces a file that is there. If it reports a file as left alone, merge what the kit's version adds, or keep the old one and say why.
2. **Move the existing checks** into `devtools/validate.d/NN-name`, one clear thing for each item, fast ones first. Every linter, type checker, test suite and other check that exists goes in. None may get lost: compare with your list from step 1. The one exception is tests of the development commands themselves. Recommend to remove them, and to take `devtools/` out of coverage. A check of generated output judges the last build and not the code. Build into a temporary folder and check that, or make it a command of its own.
3. Give each item its lines `inputs`, `needs`, `time limit` and `side by side`. `devtools/lib/run_parts.py` explains them at its top. Name inputs generously. A forgotten input means that a check is left out when it matters.
4. **Connect the tests** to `--changed`, as in [the standard](references/standard.md#related-tests). Give tests the group of their feature where groups are missing and it is clear what they cover. Skip both for an item that takes a few seconds or has one test file, and let it run whole.
5. **Move the other development commands** to `devtools/<command>`. Give each a description on line 2 and `--help`. Split one into `devtools/<command>.d/` only if it has parts that make sense on their own. Leave a one-line wrapper at the old path if something outside the repository calls it, and see that the options those callers pass still work. Otherwise update the callers.
6. **Point the gates at it.** Git hooks and CI run `devtools/validate`. Don't add an agent hook that does, because it lets a commit through when it runs out of time and holds up every command that only mentions a commit. If there is one already, point it at the new path and recommend in your report to remove it.
7. **Fill in the manual**, `.agents/skills/devtools/SKILL.md`: a row for each command with when to use it, and what is special here, such as a slow item, a shared device or a command that costs money. Then replace old command lists in `AGENTS.md`, `CLAUDE.md` and the README by one line that says to read it.
8. Add the options that the user chose.

For Rust, connect the generated [cache helper](../../docs/rust-cache.md) to any existing installer, document it in the manual and use the isolated CI setup only in trusted jobs with repeated builds. Preserve existing Cargo wrappers and warm targets.

Keep the project's own good solutions. If it already has a runner that does what the standard asks, extend that one instead of replacing it, and copy only what is missing.

## 4. Prove it

Do all of this and read the output. A setup that only looks right is worse than none. If the full run takes minutes, do it once before your changes and once at the end, and prove the rest with `--only` and `--changed`. Mutation testing has its own dangers, see [Options](references/options.md#mutation-testing).

- `devtools/validate` passes in full, or fails only where the old checks failed too.
- Everything the old commands checked is still checked. Go through your list from step 1.
- **Break something on purpose for each important item** in a scratch copy or worktree, never in the user's files, and see `devtools/validate` fail and name that item.
  - Run the unchanged copy first. If that control fails, a later failure proves nothing. Keep the logs outside the copy, for example with `DEVTOOLS_STATE`.
  - A copy is not isolated by itself. Tools that find things through the home folder check the original, and may write to shared state. Call them by path, redirect their state folders, and use made-up data for private data.
  - Break values too, not only code: a limit, a threshold, a price or a default that the instructions or comments call approved, measured or fixed. Lowering one is a small edit that no crash gives away.
  - **If the damage is not noticed, you found a gap.** Report it, list the files under `untested:` in `devtools/lib/inputs.txt` if no check loads them, name it in the manual, and ask before you add a test. Never add one for a development command.
- **`devtools/validate` passes with only the files that Git has.** A check that reads an ignored file, such as private data, a build result or a model, passes here and fails in every worktree, clone and CI job. Copy what Git would keep, your uncommitted files included, into an empty folder and run it there:

  ```bash
  git ls-files -z --cached --others --exclude-standard | tar --null -T - -cf - | tar -xf - -C "$copy"
  ```

  `tar` reports files that you deleted but did not commit, and copies the rest. Run `git init` and commit in the copy if a check needs Git. If an item fails, let its test make a stand-in for the missing file. Never commit the private file, and don't skip the check.
- `--changed` picks the right items and tests for a changed source file, a changed test, a new file and a file that no item knows. Without Git it runs everything.
- `--only` with a wrong name exits with 2. A second full run waits.
- `git status` shows only what you meant to change, and no check leaves files behind.

## 5. Report

Say what moved where, what runs now that did not before, what failed before and still does, which code no check covers, how long the full run and a typical `--changed` run take, and the open questions. Commit only if the user asked for it.

## When the repository gets Git later

Until then `--changed` ran everything, so nobody has seen the inputs work. Write `.gitignore` before the first `git add`, and read `git status --short --untracked-files=all` for private, large and generated files. After the first commit, do the two points on `--changed` and on the files that Git has in "Prove it", and correct the manual where it says that there is no Git.

## Update a repository that has the kit

Run `devtools-kit status`, then `devtools-kit install`. Then compare the repository with the standard, since its own files are not updated: go through "Prove it" and correct what no longer fits, including the manual.
