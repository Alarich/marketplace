# openwiki-onboarding

The `openwiki-onboarding` plugin guides a coding agent through setting up and maintaining a LangChain OpenWiki for a Git repository.

## Why

Project knowledge may span implementation, runbooks, configuration and checks. A task-oriented wiki gives agents a place to find the operative details and the source lines that support them.

## How it works

The skill inventories approved sources, guides the host's native OpenWiki page and Claim workflow, and checks focused retrieval against source. Its bundled helper verifies byte-for-byte copies of selected docs with a range index for exact details. The skill includes a protocol for comparing retrieval and grounded answers across the two sources.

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

Ask the agent to use the `openwiki-onboarding` skill to onboard the current repository. Specify the tasks agents should be able to answer and any sensitive paths to exclude. For an existing wiki, request a refresh and give the details that changed or need verification.

## Configuration

The plugin has no settings file. Native generation requires Node.js 22.22.0 or later, the pinned LangChain OpenWiki release, and its integration for the active client. Follow [setup and maintenance](skills/openwiki-onboarding/references/setup.md) when onboarding a project. The snapshot helper requires Python 3.12 or later and accepts an explicit source list and output directory.

## Data

OpenWiki manages the repository wiki and its metadata. Review the project diff and approved generation scope before publishing. The [full-text fallback](skills/openwiki-onboarding/references/snapshot.md) goes in a private external directory and contains exact copies of selected docs. Keep selections, snapshots and [evaluation](skills/openwiki-onboarding/references/evaluation.md) material out of Git.

## Limits

Versioned Claims and snapshot verification locate evidence and detect drift. The agent still checks current source before relying on behavior. Search and read do not update the wiki. The fallback indexes UTF-8 text with LF or CRLF line endings and top-level ATX Markdown headings.

## Development

Run `devtools/validate --plugin openwiki-onboarding` from the marketplace root. Run `devtools/smoke --only openwiki-onboarding` for a model-free snapshot round trip or `devtools/smoke --only 05-harnesses` to check marketplace discovery in installed clients.
