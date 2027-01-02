# Set up and maintain the project wiki

## Scope and installation

Use opt-out `.openwikiignore` rules. Tracked first-party code and docs are readable by default. Any agent with checkout access can read tracked files, so use `.openwikiignore` as a source filter. It keeps git-ignored local and secret data out of committed wiki pages and filters out noisy or unreliable sources.

Exclude git-ignored local and secret files such as `.env*`, credentials, logs, caches and runtime state. Also exclude binaries and build outputs, unmodified third-party trees, ephemeral drafts such as `openspec/changes/`, fixtures and evaluation rubrics, and unchecked or archived material. Group exclusions by category and keep the wiki directory available for page jobs.

Inventory docs, ownership, runtime entrypoints, workflows, config defaults, edge cases and focused assertions. A test may establish behavior without reproducing its data. Reconcile conflicting authoritative sources with the maintainer or mark the uncertainty.

Use Node.js 22.22.0 or later and the pinned LangChain release. Check `node --version`, `openwiki --version`, and `openwiki integrations list`. Install or change the integration when the user has authorized setup on that host. Use the existing host's authenticated model and restart the agent to load its native OpenWiki skill and tools.

```sh
npm install -g openwiki@0.11.0
openwiki integrations install codex   # Codex
openwiki integrations install claude  # Claude Code
openwiki integrations install copilot # GitHub Copilot CLI
```

Run only the installer for the active host. Installation defaults to the user profile. Where appropriate and supported by that host, use `--project` from the target repository for project scope and inspect the resulting config before sharing it. Check the [pinned upstream README](https://github.com/langchain-ai/openwiki/blob/v0.11.0/README.md#quick-start) for integration scope and the [pinned upstream skill](https://github.com/langchain-ai/openwiki/blob/v0.11.0/integrations/openwiki/SKILL.md) for the generation and retrieval contracts.

## Generate and refresh

Read [maintenance](maintenance.md) during initial setup and before each refresh. Run its native evidence preflight against an existing wiki and use stale and unresolved evidence to scope the update. Review source changes too, since new behavior may lack a Claim. Treat a failed preflight as an outstanding check and record any unresolved source gaps.

Run the native lifecycle from the Git root. Use `openwiki_begin` with `init` for a new wiki and `update` for an existing wiki. Use the returned directory and durable state. Resume interrupted runs from the returned phase and queue. In planning, submit pages with source paths, related pages and the project's scope and section requirements. Include a quickstart that routes project questions to specific sections.

Use the question a reader would ask as the section heading. For example, “When does a failed import retry?” calls for the default retry limit, the transient and permanent failure cases, how to verify the result, and any extra billable requests. Where applicable, record prerequisites, permissions, side effects, resource use, pricing units, and exceptions with their source evidence. Record an unknown cost or limit as a gap.

Use `openwiki_submit_plan`, `openwiki_next_page`, `openwiki_submit_page` and `openwiki_finish` as directed by the upstream skill. Read the current assigned page and its actual evidence. Cite the narrow original source ranges, for example `repo://docs/runtime.md#L18-L26`, and cite several ranges when a fact depends on several sources. After reading current evidence, confirm a stale Claim that still holds, revise it with the same ID when the proposition needs a correction, or retract it and remove the unsupported prose. Submit a new Claim for a new material proposition. Keep unaffected accurate content and let OpenWiki own its generated metadata, Claims and indexes. A rejected submission needs correction and successful resubmission.

Inspect the completed wiki and project diff before handing off. Check quickstart routes, operational details and exceptions against current source, and verify that excluded data is absent. Run the project's relevant existing checks for commands or workflows. Wire up the [maintenance checks](maintenance.md) in the target project's validation command and verify that they fail for a representative gap. Review OpenWiki's changes to agent instructions and preserve the project's existing directives.

After a source or scope change, check the affected coverage and evidence. Run native `update` for pages with drift or new material, then rerun the preflight and affected retrieval cases. If a changed plan is requested on resume, rebuild it from current evidence. If finish reports `sourceChanged: true`, run a follow-up update when source stabilizes and recheck the affected sections.

### Avoid refresh churn

- Cite narrow, durable ranges. Exclude task checklists, dated status checkpoints, active queues, playtest lists, version lines and ranges that run to the end of append-heavy docs.
- Skip a refresh when `devtools/wiki check` exits 0 with zero issues and there is no new or changed durable behavior to document. This avoids rewriting page manifests or checkpoints without a documentation change.
- On parallel branches, workers note changes to documented behavior and leave `openwiki/` to the integrator, who refreshes it once per merge batch.

When recurring debugging discoveries or agent mistakes expose a gap, capture the reader's question, the missing or wrong guidance, narrow source ranges or a reproducible project check, and the proposed correction. Check the wiki, docs and open proposals for the same gap and update the existing proposal where possible. Share durable evidence and keep private logs and session transcripts in their original systems. Route the proposal through maintainer or designated agent review before including it in a wiki update or docs PR.

## Add project reading guidance

Adapt this paragraph to the repository's actual paths and working rules. Keep it alongside the project's existing instructions and outside OpenWiki's generated blocks.

> Search OpenWiki with the question, subsystem or symbol. Read the complete matching sections with `openwiki_read`, using the result's page, section anchors and wiki ID where applicable. Verify behavior, operational commands and defaults against the cited source. For exact details or gaps, read the verified full-text snapshot or authoritative docs and verify against current source. If guidance is stale or a recurring question is missing, record an evidence-linked proposal for review.

Reading guidance alone lets the wiki go stale, because an agent that changes code never looks under a heading about searching. Add a second rule where the project tells agents how to finish a change, next to its validation command:

> Use opt-out `.openwikiignore` rules and cite durable ranges, avoiding task checklists, dated checkpoints, active queues, playtest lists, version lines and ranges ending at the bottom of append-heavy docs. Run `devtools/wiki check` and skip the refresh if it exits 0 with zero issues and no new durable behavior needs documenting. On parallel branches, workers note documented behavior changes and the integrator refreshes `openwiki/` once per merge batch. Follow the wiki maintenance guide when a refresh is needed.

Name the project's own validation command there. The maintenance guide must give steps that work in a normal checkout on every machine where agents change the project. Follow them once before you hand off.

If retrieval tools are unavailable and an existing wiki is readable, look up its directory in `.openwiki.json` or use the default `openwiki/` and search its Markdown directly. Generation and maintenance use the native integration.
