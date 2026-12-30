---
name: openwiki-onboarding
description: Set up or maintain a project's LangChain OpenWiki with question-based guides, a lossless source fallback, and model-free coverage and retrieval checks. Use for onboarding, source drift, or turning verified project discoveries into proposed documentation updates.
---

# OpenWiki onboarding

1. Before reading project files or invoking OpenWiki, confirm which sources the host model may access, following [scope and setup](references/setup.md). If scope is unclear, ask the maintainer. For mixed access, use a checkout containing only approved sources. Apply this to refreshes and snapshots too.
2. Read [maintenance](references/maintenance.md) before onboarding or refreshing a wiki. Record the Git root, revision and dirty state. Map tasks to approved docs, entrypoints, config, workflows and checks. Before refreshing, run the native evidence preflight and use its stale or unresolved results to select pages and Claims to repair. Use the pinned upstream skill for generation and tool schemas.
3. Use headings that state real project questions. Answer each with the conditions, defaults, exceptions, commands, failure behavior and verification it needs. Where relevant, include prerequisites, side effects, resource or billing costs and the conditions that change them. Cite narrow repository-relative source ranges and submit matching versioned Claims. Record gaps and conflicting evidence.
4. Finish through OpenWiki, then run the maintenance checks. Set up automatic PR checks for coverage of new workflows, features and docs, and deterministic native search and section reads for representative questions. Prove the checks detect a coverage gap and a retrieval miss. Merge the [reading guidance and the update rule](references/setup.md#add-project-reading-guidance) into the existing agent instructions.
5. Build and verify the [full-text fallback](references/snapshot.md) with an approved selection of source docs. Keep its output outside the checkout. After the selection or source changes, build a fresh snapshot and verify it before switching readers to it.
6. Route recurring debugging discoveries and agent mistakes into deduplicated, evidence-linked documentation proposals for maintainer or designated agent review before publication. Use approved source ranges and keep private logs out of the proposals.
7. Deliver the source revision, wiki and snapshot locations, preflight and PR check results, unresolved gaps, and refresh commands. Use the [evaluation plan](references/evaluation.md) for separate model comparisons only with explicit authorization.

For an existing wiki, after confirming scope, inspect its directory setting, current pages and run state. Resume through the update lifecycle.
