# Changelog

## 0.4.0

Defaults to opt-out `.openwikiignore`, fixes snapshot selection examples, and limits wiki refresh churn with stable citations and one refresh per merge batch.

## 0.3.1

Leaves the checkpoint of a page alone that a refresh did not check, because two branches could still conflict there.

## 0.3.0

Keeps a checkpoint file for each wiki page, so branches that refresh different pages no longer conflict in `.page-manifest.json`, and lets the checker refuse claims that cite a version line; run `wiki split` once after the upgrade.

## 0.2.4

Restores Python 3.9+ compatibility for the snapshot helper.

## 0.2.3

Keeps the content of `.last-update.json` fixed, so branches that refresh different wiki pages no longer conflict in it, and asks for one refresh after the upgrade to convert an existing file.

## 0.2.2

Moves the wiki check into the project's validation command and the OpenWiki download into a separate `wiki install` step.

## 0.2.1

Adds a `wiki` command that checks and refreshes a wiki without a client integration, and a rule for project instructions to refresh the wiki in the pull request that changes its sources.

## 0.2.0

Adds targeted evidence refreshes, model-free PR checks, and reviewed documentation proposals to question-based OpenWiki onboarding.

## 0.1.0

Adds an OpenWiki onboarding skill with source-grounded guides, lossless snapshots of selected documentation, and a retrieval evaluation plan.
