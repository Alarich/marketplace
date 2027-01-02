# Maintain the marketplace OpenWiki

The [quickstart](../openwiki/quickstart.md) routes catalog, setup, client and release questions. The wiki lives at the Git root under `openwiki/`. Original docs and implementation stay authoritative. Some guides summarize conditions and leave exhaustive options to their cited sections. The installed [openwiki-onboarding plugin](../openwiki-onboarding/README.md) is a reusable tool with its own release lifecycle.

## Refresh after a change

Do this in the branch of the change. It needs Node.js 22.22 or later and calls no model. [The allowlist](../.openwikiignore) covers catalog docs and selected manifests, hooks, workflow and path implementation, and OpenWiki reads nothing else. Review a new source before allowing it.

1. Run `devtools/wiki check`. It names each claim whose source changed or disappeared, sources without a claim and questions that no longer find their answer. Look at your own diff too: new behavior has no claim yet.
2. Run `devtools/wiki begin`, then `devtools/wiki submit_plan` with the pages to change. Pages with a stale claim are added by themselves. For example `{"pages": [{"path": "/openwiki/PAGE.md", "title": "Its title", "purpose": "What changes"}]}`.
3. `devtools/wiki next_page` names one page, its job ID and the claims to decide. Read the cited lines as they are now and edit only that page. Then send the decisions with `devtools/wiki submit_page -`. A claim that still holds goes in `confirmedClaimIds`. One that changed goes in `claims` with its old `id`, the new `statement` and `evidence` such as `[{"resource": "repo://path/file.rs#L10-L24"}]`. A new claim has no `id`. One that no longer holds goes in `retractedClaimIds`, and its sentence leaves the page. Repeat until the status is `complete`.
4. Run `devtools/wiki finish` and `devtools/wiki check`, and commit `openwiki/` with your change. If `finish` says `sourceChanged`, start again at step 2.

Each page has a checkpoint of its own in `openwiki/.pages/`, so branches that refresh different pages do not conflict. `devtools/wiki` joins them into the `.page-manifest.json` that OpenWiki expects, for the length of a step.

Never edit `.claims`, `.pages` or `.last-update.json` by hand. If the OpenWiki tools are installed in your client, `openwiki_begin` and the others do the same steps. Run `devtools/wiki join` before them and `devtools/wiki split` afterwards, and then restore `openwiki/.last-update.json` from `main`: `devtools/wiki finish` keeps the content of `.last-update.json` fixed, so that parallel refreshes do not conflict in it. The [upstream skill](https://github.com/langchain-ai/openwiki/blob/v0.11.0/integrations/openwiki/SKILL.md) has the full contract.

`devtools/lib/knowledge.json` lists the sources that must have a claim, and questions with their expected answers. Add a question when a page gets a new section.

## Refresh the full-text fallback

The snapshot covers the Markdown paths in the source allowlist except this maintenance guide, which contains evaluation questions. It omits implementation, contributor prompts, private-overlay docs and worker-specific docs that discuss evals. Check [the worker catalog row](../README.md#plugins) for availability. Follow source links in the real checkout when the selected docs lack detail. The snapshot keeps links verbatim and covers only selected targets. Its index records the original path and complete section line and byte ranges.

From a stable checkout using Python 3.9 or later, build into a new path in an owner-only directory outside the repo. For example:

```sh
umask 077
root="$(git rev-parse --show-toplevel)"
snapshot_parent="$(mktemp -d)"
selection="$snapshot_parent/selection.txt"
helper="$root/openwiki-onboarding/skills/openwiki-onboarding/scripts/snapshot.py"
git -C "$root" rev-parse HEAD > "$snapshot_parent/revision"
git -C "$root" status --porcelain=v1 > "$snapshot_parent/checkout-status"
sed -n '\|^!/docs/openwiki\.md$|d; s|^!/\(.*\.md\)$|\1|p' "$root/.openwikiignore" > "$selection"
python3 "$helper" build "$root" "$selection" "$snapshot_parent/snapshot" &&
    python3 "$helper" verify "$root" "$selection" "$snapshot_parent/snapshot" &&
    rg --no-ignore -n 'upgrade ai-dev-tools' "$snapshot_parent/snapshot/files"
```

Record the path privately. After any selection or source change, build and verify at a fresh path before switching readers. Keep copies, indexes and records outside Git.

## Evaluate retrieval

Freeze the source revision, verified snapshot and completed wiki. Use these questions for a first round and keep required facts, exact evidence, expected abstentions and score sheets in a separate private rubric.

- How do I pick up a source change to a locally registered plugin in Codex?
- Can Session Analyzer report immediately after installing it, and which state must exist first?
- Which config and data roots win when their overrides are relative, and how do I isolate two cooperating tools?
- How do I reproduce a hook problem in all three clients without using my own profile or a paid model?
- Which checks and install profiles do I use for a release candidate, and what does a version bump change?
- What is the right Google Drive account for the maintainer's own backup?

For each case, prepare two physically separate read-only directories. The original-only directory gets the verified snapshot files and section index. The wiki-only directory gets only the generated wiki pages and the retrieval index or metadata needed for complete-section reads. For native wiki retrieval, initialize an empty Git directory in the wiki-only root with `git -c init.templateDir= init -q "$wiki_only"`. It provides a Git root with no commits or remotes. Neither corpus receives a shared checkout, Git history, rubric, previous sessions, personal config or access to the other directory. Bind the retrieval broker to one fixed corpus root and allow only search and complete-section reads. Give the tested agent no shell, arbitrary file tools, Git tools or alternate roots. Mount the selected corpus read-only if the runner has filesystem access. Use fresh isolated sessions with tools restricted to the assigned corpus. Keep original citation paths as labels in the wiki arm and disable dereferencing them, cross-source fallback and network access. Before trials, verify both file inventories and exercise the tool boundaries with deliberate denied reads.

Run fixed-section and agent-chosen search as separate tracks. Give each arm equivalent instructions, model, effort, context and tool budgets. Randomize paired runs and ask for evidence or an explicit abstention. For fixed sections, give corpus-specific locations chosen before any answers. Log the complete text returned per tool call, retrieval failures, latency, token usage and cost. Score anonymized answers against the private rubric and report grounded correctness, partial answers, unsupported claims, misses, valid abstentions and contamination separately. Keep generation and refresh costs apart from query costs. Follow the [onboarding evaluation protocol](../openwiki-onboarding/skills/openwiki-onboarding/references/evaluation.md) and obtain explicit authorization before paid trials.
