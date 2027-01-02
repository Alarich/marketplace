# Maintain a repository wiki

## Install the check in the target project

Copy the [checker](../scripts/knowledge.mjs) and [checkpoints.mjs](../scripts/checkpoints.mjs), which it loads, beside the project's existing validation helpers. Before you replace an existing copy, compare it with the new one and keep what the project added. Keep it outside the generated wiki. Use Node 24 and OpenWiki 0.11.0. The checker uses internal modules of that exact package for evidence resolution, search and read. Verify compatibility before updating it. Use a single repository in an isolated checkout without linked workspaces. Keep the project's current permission boundaries.

Create `knowledge.json` next to the copy. Replace every example value with the project's actual wiki directory, Git pathspecs, guide references, source paths and answer fragments. Omit `lessons` if there is no lesson log. The file is a project regression suite, separate from the private [answer evaluation](evaluation.md).

```json
{
  "directory": "openwiki",
  "coverage": ["docs/*.md", "jobs/*/manifest.toml"],
  "lessons": "docs/lessons",
  "cases": [
    {
      "query": "When does a failed import retry?",
      "ref": "openwiki/operations/import.md#when-does-a-failed-import-retry",
      "source": "jobs/import/manifest.toml",
      "includes": ["one retry", "permanent errors stop immediately"]
    }
  ]
}
```

Choose the files that must have a material Claim, including new guides and feature entrypoints such as workflow manifests. Exclude generated, sensitive and third-party material. Keep volatile sources such as `openspec/changes/*/tasks.md`, dated status checkpoints, active queues and playtest lists out of both `coverage` and Claim evidence. Avoid ranges that run to the end of append-heavy docs. Git's ordinary star pathspec can match nested paths. The checker applies the repository's OpenWiki ignore rules. For a large project start with core sources and record outstanding areas. Add representative cases, including exact field names, common phrasing, failure modes, permissions and costs where relevant. Check the actual setting, unit, exception and consequence. For example, a retry reserve might already be part of a price.

Each release changes the line with a version, and a claim that cites it goes stale although nothing that it says has changed. Name such lines under `versions`, and the checker refuses claims that cite them: `"versions": [{"files": ["*/plugin.json"], "line": "^\\s*\"version\":"}]`.

## Give the project one command

Copy [wiki.mjs](../scripts/wiki.mjs) beside the checker, for example in `devtools/lib/`, and keep its extension. Start it from a small `devtools/wiki` shell script that first changes to the repository root, so that it works from any folder:

```sh
#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.." >/dev/null
exec node devtools/lib/wiki.mjs "$@"
```

`wiki check` runs the checker, and `wiki begin`, `submit_plan`, `next_page`, `submit_page` and `finish` run the native update. `wiki install` downloads the pinned OpenWiki into the user's cache, and the other commands exit with 77 without it. A refresh then works on a machine whose client has no OpenWiki integration. It reads the policy from `devtools/lib/knowledge.json` if that exists, and otherwise beside the checker.

Run `devtools/wiki check` first. If it exits 0 with zero issues and no new or changed durable behavior needs documenting, skip `begin` through `finish` to avoid `.page-manifest.json` and checkpoint churn. On parallel branches, workers record changes to documented behavior and leave `openwiki/` to the integrator, who refreshes once per merge batch.

Commit `.last-update.json` and the checkpoints in `.pages/` with the pages. Without them the next refresh and the checker cannot run in a normal checkout. Ignore `.run.json` and `.page-manifest.json`.

OpenWiki itself keeps the checkpoints of all pages in `.page-manifest.json`, so two branches that refresh different pages always conflict there. `wiki` therefore gives each page a file of its own, such as `.pages/operations/import.json`. It joins them into the manifest before each step and splits them again afterwards. Run one step at a time. If a step was killed, the next one takes over what it had written.

Convert a wiki from before 0.3.0 once: run `wiki split`, add `.page-manifest.json` to `.gitignore`, and commit the deleted manifest with the new `.pages/`. The checker asks for it while the manifest is still there. Until then, an open branch that refreshed a page in the old form conflicts once: keep its manifest and run `wiki split` again. The OpenWiki tools of a client know only the manifest, so refresh with `wiki`, or run `wiki join` before them and `wiki split` afterwards.

`wiki finish` gives `.last-update.json` the same content every time, without OpenWiki's time and commit. Otherwise two branches that refresh different pages always conflict in it. The checkpoint of each page has its commit, and Git has the time. The checker reports a file that still has a commit, as after an upgrade from before 0.2.3 or a refresh with the OpenWiki tools of a client. Then run `wiki begin`, `wiki submit_plan '{"pages":[]}'` and `wiki finish`. If the main branch already has the fixed file, restoring it from there is enough.

## Run with the project's validation

Call `wiki install` from the project's install command and `wiki check` from its validation command, as one more check beside the linters. In a project with `devtools/validate.d/` that is an item such as `23-wiki`. A page can cite any file, so run it for every change. CI then needs no step of its own, and a stale claim shows up before the push.

If the project has no validation command, add the following to its existing trusted PR job with read-only repository access. Use its checkout of the proposed merge, including the base commit in Git history. Set `BASE_SHA` to the PR base from the host event and adapt the script path. Keep dependency installation outside the checkout. Use a locked installation when the project provides one.

```sh
set -eu
tools=$(mktemp -d)
trap 'rm -rf -- "$tools"' EXIT
npm install --prefix "$tools" --no-audit --no-fund --ignore-scripts openwiki@0.11.0
node tools/knowledge.mjs --cli "$tools/node_modules/openwiki" --base "$BASE_SHA"
```

For local use pass the installed package directory with `--cli`. Omit `--base` for current state only. Use `--policy PATH` for a suite at another location. Run after the main test suite or in a separate job so an installation failure cannot suppress other checks. Keep a failed exit status visible. The check runs without a model.

- Preflight reports stale and unresolved source ranges, missing or orphaned Claim files, unfinished updates and changes to a page outside the native update process. Read the actual sources and use [targeted refresh](setup.md#generate-and-refresh). Never edit generated metadata to silence a finding.
- Coverage fails on uncited required files. Inspect the reported owners of changed sources and uncited Markdown for behavior outside existing evidence. A file-level citation alone cannot prove coverage of a new feature inside it. Add a question and precise Claim when behavior changes.
- Search requests three matches. The first must have the expected reference. The complete section must contain every required phrase after whitespace normalization. Its page must cite the specified source in Claims and provenance. Verify semantic support during review. If the guide misses, check the [full copy](snapshot.md) and original, then improve the guide.
- Prove failure detection in a disposable copy. Add an uncited selected file, change a cited value, then separately alter an expected heading and a required phrase in a temporary policy. Require the corresponding diagnostics and a nonzero exit each time. Verify the unchanged checkout passes. Keep these probes out of the blind comparison.

## Turn repeat discoveries into proposals

Add the recording command to project agent instructions. After confirming a debugging discovery or agent mistake, supply one sanitized JSON object on standard input. Use a private, repository-specific path outside the checkout in a trusted directory. Never use raw logs, secrets, customer data or conversation text. Adapt the synthetic example to current source lines.

```sh
node tools/knowledge.mjs --cli "$cli" --observations "$private/discoveries.jsonl" --record <<'JSON'
{"event":"case-a","page":"/openwiki/operations/import.md","question":"Which errors retry?",
 "answer":"Only transient errors get one retry.","evidence":"repo://jobs/import/manifest.toml#L12-L15"}
JSON
```

A saved observation has its own confirmation even if the wiki check fails. The checker identifies and skips broken or obsolete history lines while rejecting invalid new input. Archive or correct the reported lines privately.

Use an event ID unique across the private log for each independent occurrence. Reuse it for retries. Before correcting a saved event, archive or edit the original row, even when its evidence is unavailable. For old logs containing duplicate IDs, the latest well-formed record takes precedence. Omit `--record` to review accumulated reports locally. The checker validates each page and evidence range, groups matching questions per page, and proposes one correction after two distinct events. Conflicting answers require investigation. If the project logs lessons as Markdown headings such as `## retry-errors`, the PR diff also suggests unlinked new lessons without accessing private reports. Use relative links or GitHub blob permalinks to the same repository as the checkout's origin, including the exact heading anchor.

Check proposed text against current lines, tests and existing proposals. Resolve obsolete evidence and archive addressed records privately. Have a maintainer or designated agent review before turning the correction into a source change, question, Claim and regression case in a PR. The checker never edits the wiki, sends a message or publishes its suggestions.
