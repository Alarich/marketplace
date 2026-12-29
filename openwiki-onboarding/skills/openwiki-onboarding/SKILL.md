---
name: openwiki-onboarding
description: Set up or refresh a project's LangChain OpenWiki with source-grounded task guides, a lossless documentation fallback, and an isolated retrieval evaluation plan. Use when onboarding a repository to OpenWiki or reconciling its wiki after source drift.
---

# OpenWiki onboarding

1. Resolve the Git root and record the source revision and dirty state. Read the project's instructions and map authoritative docs, entrypoints, config, workflows, and focused checks. Record which sources answer each task, any conflicts or gaps, and which paths are excluded. Preserve existing source docs, instructions, checks, and custom wiki layout.
2. Follow [setup and maintenance](references/setup.md) to check the pinned OpenWiki and its native integration for the active host. Review generation scope and model access before reading project data. Use the upstream OpenWiki skill for tool schemas and the durable generation lifecycle.
3. Plan pages around tasks people actually do. Use headings that name the action or decision. Make each section usable on its own with the relevant scope, exact conditions, defaults, exceptions, failure behavior, commands, and verification where applicable. Cite exact repository-relative source line ranges and submit matching versioned Claims. If the docs and implementation disagree, record which applies and why from current evidence.
4. Finish through OpenWiki, then test focused search and complete-section reads for representative tasks. Check the returned text and Claims against the current source, including boundary cases. After source drift, run an explicit update and recheck affected sections. Merge the reading guidance from [setup](references/setup.md) into the project's existing agent instructions.
5. Build and verify the [full-text fallback](references/snapshot.md) with an approved selection of source docs. Keep its output outside the checkout. After the selection or source changes, build a fresh snapshot and verify it before switching readers to it.
6. Deliver the source revision, wiki and snapshot locations, verified sample queries, unresolved gaps, and refresh commands. Supply the [evaluation plan](references/evaluation.md) with project-specific cases and a private rubric. Execute metered evaluation runs only with explicit authorization.

For an existing wiki, inspect its directory setting, current pages, and run state first. Apply only the relevant steps and resume through the update lifecycle.
