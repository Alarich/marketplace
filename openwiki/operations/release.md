---
type: guide
title: "Validate and release a plugin change"
description: "Verify packaging, client behavior, public safety and release readiness."
tags: [release, validation, packaging]
verified:
  - by: openwiki/0.11.0
    at: 2027-01-02T12:38:31.218Z
sources:
  - id: openwiki-source-7f1128611d8d832ea8e26c38
    resource: repo://.github/workflows/validate.yml
  - id: openwiki-source-2e424ce6c8d48f82b581a051
    resource: repo://docs/release-checklist.md
  - id: openwiki-source-c57ed165012643493e1b1b05
    resource: repo://docs/tool-development.md
  - id: openwiki-source-23775c3de52f3ab95a13cb8b
    resource: repo://README.md
generated: { by: "claude-code", at: "2027-01-02T12:38:31.218Z" }
---

## Prepare the release candidate

Each plugin installs from its own folder. Change shared helpers at the root and run `devtools/build` to refresh plugin copies. `devtools/build --check` catches missing, changed or unlisted copies. Evidence `repo://docs/tool-development.md#L29-L31`.

Start a new plugin at `0.1.0`. Keep the newest changelog sentence aligned with the manifest, and bump published versions before distributing changed plugin files. Check the client catalog entries and documented commands against what ships. Evidence `repo://docs/release-checklist.md#L5-L9`.

## Run the validation gate

Use Python 3.9 or later and Node.js 22.22 or later. Run `devtools/install` to install the pinned checkers, pytest, OpenWiki, gitleaks, restic and rclone without sudo. It names missing system packages, and `--hooks` turns on the Git hooks. Run `devtools/validate --changed` while working and run the full `devtools/validate` unpiped on the release candidate. Inspect failures and skips. The `23-wiki` item fails when a claim of this wiki no longer matches its source. Evidence `repo://README.md#L80-L90` and `repo://docs/tool-development.md#L112-L121` and `repo://docs/release-checklist.md#L11-L13`.

GitHub runs Linux validation on pull requests, pushes to main and manual runs. The optional Apple Silicon job is advisory. Main reuses a recent successful PR check only when the merge, head, previous main commit, tree and Linux environment match. Evidence `repo://.github/workflows/validate.yml#L3-L12` and `repo://.github/workflows/validate.yml#L23-L32` and `repo://.github/workflows/validate.yml#L91-L105` and `repo://docs/tool-development.md#L109-L110`.

## Rehearse installation and upgrade

Use a disposable copy of the exact candidate and independent client, config and data profiles. Test absolute-path registration and cached installation through a temporary Git URL rewrite. After moving the origin and clone aside, verify the listed version, installed files, help, diagnostics and hooks with synthetic inputs. Evidence `repo://docs/release-checklist.md#L11-L19`.

For cached upgrades, seed synthetic state, record its hashes, publish bumped plugin versions in the disposable origin and upgrade in each client. Verify the new version and a new file in a fresh invocation, compare the state hashes before invoking the upgraded tool, then reopen its data and reports. Evidence `repo://docs/release-checklist.md#L22-L26`.

## Verify public safety and hosted installation

Inspect candidate paths, links, contents and commit identity for private material. Run `devtools/validate --only 10-public-audit,12-gitleaks` in the disposable checkout. Check hosted validation for the intended repository and default branch. Verify a fresh hosted install and, for subsequent releases, an upgrade from a previously installed version. Confirm the client uses the intended version and preserves configuration and data. Evidence `repo://docs/release-checklist.md#L38-L39` and `repo://docs/release-checklist.md#L40-L40`.

See the [original release checklist](../../docs/release-checklist.md) for the complete sequence and rehearsal history.
