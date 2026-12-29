# Set up and maintain the project wiki

## Scope and installation

Inventory authoritative project docs and code, ownership, runtime entrypoints, operational workflows, config defaults, edge cases, and focused assertions that establish behavior. Review paths before sending any content to the host model. Use approved, current repository sources. Exclude credentials, environment dumps, private runtime state, generated output, raw history or logs, archives, third-party trees, and test or evaluation keys and answer material. A focused test may establish behavior without reproducing its data. Record exclusions by category and path pattern. Add relevant directory and file patterns to any existing `.openwikiignore`, preserve its existing rules, and honor the same scope in agent file reads. For repositories with mixed access, run in a checkout that exposes only approved sources. Reconcile conflicting authoritative sources with the maintainer or mark the uncertainty.

Use Node.js 22.22.0 or later and the pinned LangChain release. Check `node --version`, `openwiki --version`, and `openwiki integrations list`. Install or change the integration when the user has authorized setup on that host. Use the existing host's authenticated model and restart the agent to load its native OpenWiki skill and tools.

```sh
npm install -g openwiki@0.11.0
openwiki integrations install codex   # Codex
openwiki integrations install claude  # Claude Code
openwiki integrations install copilot # GitHub Copilot CLI
```

Run only the installer for the active host. Installation defaults to the user profile. Where appropriate and supported by that host, use `--project` from the target repository for project scope and inspect the resulting config before sharing it. Check the [pinned upstream README](https://github.com/langchain-ai/openwiki/blob/v0.11.0/README.md#quick-start) for integration scope and the [pinned upstream skill](https://github.com/langchain-ai/openwiki/blob/v0.11.0/integrations/openwiki/SKILL.md) for the generation and retrieval contracts.

## Generate and refresh

Run the native lifecycle from the Git root. Use `openwiki_begin` with `init` for a new wiki and `update` for an existing wiki. Use the returned directory and durable state. Resume interrupted runs from the returned phase and queue. In planning, submit task-oriented pages with source paths, related pages, and the project's scope and section requirements. Include a quickstart that routes tasks to specific sections.

Use `openwiki_submit_plan`, `openwiki_next_page`, `openwiki_submit_page` and `openwiki_finish` as directed by the upstream skill. Read the current assigned page and its actual evidence. Cite the narrow original source ranges, for example `repo://docs/runtime.md#L18-L26`, and cite several ranges when a fact depends on several sources. After reading current evidence, confirm a stale Claim that still holds, revise it with the same ID when the proposition needs a correction, or retract it and remove the unsupported prose. Submit a new Claim for a new material proposition. Keep unaffected accurate content and let OpenWiki own its generated metadata, Claims and indexes. A rejected submission needs correction and successful resubmission.

Inspect the completed wiki and project diff before handing off. Check the quickstart routes, sample conditions and exception paths against current source, and the absence of excluded data. Run the project's relevant existing checks when testing claims about commands or workflows. Review OpenWiki's changes to agent instructions and preserve the project's existing directives.

Run native `update` after source or scope changes and whenever verification reveals drift. A no-op needs no new generation. If a changed plan is requested on resume, rebuild it from current evidence. If finish reports `sourceChanged: true`, run a follow-up update when source stabilizes and recheck the affected sections. Query results never write learned facts back to the wiki.

## Add project reading guidance

Adapt this paragraph to the repository's actual paths and working rules. Keep it alongside the project's existing instructions and outside OpenWiki's generated blocks.

> For a concrete project question, search OpenWiki with the task, subsystem, or symbol. Read the complete matching sections with `openwiki_read`, using the result's page, section anchors and wiki ID where applicable. Read the cited original lines and run focused project checks when warranted before relying on behavior, operational commands, or defaults. If the guides are silent, use the approved full-text snapshot or the authoritative docs directly, and verify against current source. When evidence differs, report the discrepancy and request an explicit wiki update. Search and read are read-only and do not learn from the query.

If retrieval tools are unavailable and an existing wiki is readable, look up its directory in `.openwiki.json` or use the default `openwiki/` and search its Markdown directly. Generation and maintenance use the native integration.
