# devtools-kit

Sets up `devtools/` in a repository, so that agents find, run and trust the same commands everywhere.

## Why

Agents write their own scripts when they can't find yours, run the whole test suite for a small change, and believe a gate that says "ok" after it left out a check. Each repository solves this a little differently, so nothing an agent learns in one helps in the next.

## How it works

Tell an agent to set up devtools. The `devtools-kit` skill has it look at what the repository has, ask you about the optional parts, move the existing checks and commands, and prove that they still catch faults.

The repository gets:

- `devtools/validate`, one gate with a file for each check in `devtools/validate.d/`. It lists all failures, keeps the full output and never skips in silence.
- `devtools/validate --changed`, which runs only the checks and tests that your changes can affect. It uses the last fetched default branch on `origin` when available, without fetching. It finds tests by name, by use and by group, and runs everything when it isn't sure.
- `devtools/help` and a `devtools` skill in the repository that tells agents when to use which command. A check fails when it is out of date.
- the same runner for your other commands, as soon as they have several parts.

You decide about code coverage, mutation testing and new linters or formatters. Nothing rewrites your code before you say so. Mutation testing always stays out of the gate.

[The standard](skills/devtools-kit/references/standard.md) has every rule and its reason.

## Install

Claude Code

```text
/plugin marketplace add https://github.com/alarich/marketplace
/plugin install devtools-kit@ai-dev-tools
```

GitHub Copilot CLI

```sh
copilot plugin marketplace add https://github.com/alarich/marketplace
copilot plugin install devtools-kit@ai-dev-tools
```

Codex

```sh
codex plugin marketplace add https://github.com/alarich/marketplace
codex plugin add devtools-kit@ai-dev-tools
```

Register the marketplace once per client. Start a new session after installation.

## Usage

Ask: "Set up devtools in this repository", or later "Update devtools".

Ask "Why do pull request checks take longer than local validation? Do a dry run." The [optimize-ci skill](skills/optimize-ci/SKILL.md) follows the slowest checks down to individual tests. It also works in repositories without the kit.

The files alone, without the judgement of an agent:

```sh
devtools-kit/bin/devtools-kit install PATH   # add or update the shared files
devtools-kit/bin/devtools-kit status PATH    # what is current, outdated or edited
```

`install` never replaces a file that was there before or that someone edited.

For a project with a root or nested Cargo manifest, run the generated `devtools/install` once on a trusted account. It installs [Rust compiler caching](docs/rust-cache.md). If the repository already has an installer, integrate the helper there.

## Configuration

The plugin has none. A repository's own settings are in its `devtools/lib/inputs.txt` and in the first lines of each check. `DEVTOOLS_JOBS` sets how many checks run at once.

## Data

The kit writes into the repository you name. Running the optional Rust installer also updates your Cargo home. Its commands keep logs and timings of the last 20 runs in `~/.local/state/devtools/`, or in the folder that `DEVTOOLS_STATE` names. Logs can contain what your checks print.

## Limits

- The kit and its development commands require Python 3.12 or newer on Linux, macOS or WSL.
- The search for related tests reads names and text, not the running program. Groups close that gap, and the full run is still required before a merge.
- The skill changes tooling, so review its work like any other change.

## Development

Run `devtools/validate --plugin devtools-kit` from the marketplace root. The files that get copied are in `kit/`, and `tests/devtools-kit/` tries them in throwaway repositories.
