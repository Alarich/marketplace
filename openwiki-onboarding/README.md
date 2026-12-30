# openwiki-onboarding

The `openwiki-onboarding` plugin guides a coding agent through setting up and maintaining a LangChain OpenWiki for a Git repository.

## Why

Project knowledge may span implementation, runbooks, configuration and checks. A task-oriented wiki gives agents a place to find the operative details and the source lines that support them.

## How it works

The skill builds question-based guides with source-backed Claims and checks for stale or unresolved evidence before targeted refreshes. It sets up model-free PR checks for coverage and native search and section reads. A bundled helper verifies byte-for-byte copies of selected docs and indexes ranges for exact details.

## Install

Claude Code

```text
/plugin marketplace add https://github.com/alarich/marketplace
/plugin install openwiki-onboarding@ai-dev-tools
```

GitHub Copilot CLI

```sh
copilot plugin marketplace add https://github.com/alarich/marketplace
copilot plugin install openwiki-onboarding@ai-dev-tools
```

Codex

```sh
codex plugin marketplace add https://github.com/alarich/marketplace
codex plugin add openwiki-onboarding@ai-dev-tools
```

On each machine, register the hosted marketplace once or refresh its existing entry to pick up the release, then install from the active client profile. Start a fresh session in the project root and check that `openwiki-onboarding` is listed. Repeat for each client profile used on that machine.

## Usage

Ask the agent to use the `openwiki-onboarding` skill to onboard the current repository. Specify the questions the guides should answer and the sensitive paths to exclude. For an existing wiki, request an evidence preflight and targeted refresh. Recurring discoveries and agent mistakes can become evidence-linked proposals for review before publication.

## Configuration

The plugin has no settings file. Native generation requires Node.js 22.22.0 or later, the pinned LangChain OpenWiki release, and its integration for the active client. Onboarding requires both [setup](skills/openwiki-onboarding/references/setup.md) and [maintenance](skills/openwiki-onboarding/references/maintenance.md). The snapshot helper requires Python 3.12 or later and accepts an explicit source list and output directory.

## Data

OpenWiki manages the repository wiki and its metadata. Review public-safe evidence and the project diff before publishing. The [full-text fallback](skills/openwiki-onboarding/references/snapshot.md) goes in a private external directory and contains exact copies of selected docs. Commit only public-safe check cases and coverage rules. Keep selections, snapshots, private logs and [model evaluation material](skills/openwiki-onboarding/references/evaluation.md) out of Git.

## Limits

Versioned Claims and snapshot verification locate evidence and detect drift. The agent still checks current source before relying on behavior. Search and read do not update the wiki. The fallback indexes UTF-8 text with LF or CRLF line endings and top-level ATX Markdown headings.

## Development

Run `devtools/validate --plugin openwiki-onboarding` from the marketplace root. Run `devtools/smoke --only openwiki-onboarding` for a model-free snapshot round trip or `devtools/smoke --only 05-harnesses` to check marketplace discovery in installed clients.
