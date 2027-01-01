---
type: guide
title: "Diagnose plugin and report problems"
description: "Trace stale installations, hook events, Python paths and missing archive evidence."
tags: [troubleshooting, hooks, reports]
verified:
  - by: openwiki/0.11.0
    at: 2027-01-01T21:45:05.701Z
sources:
  - id: openwiki-source-99a485f07797095b79bedd48
    resource: repo://ccc/README.md
  - id: openwiki-source-c57ed165012643493e1b1b05
    resource: repo://docs/tool-development.md
  - id: openwiki-source-23775c3de52f3ab95a13cb8b
    resource: repo://README.md
  - id: openwiki-source-496c690ac5652680196c52b2
    resource: repo://session-analyzer/README.md
  - id: openwiki-source-6532154e1b4c84540770ba3c
    resource: repo://skill-guard/README.md
generated: { by: "claude-code", at: "2027-01-01T21:45:05.701Z" }
---

## Check what the client loaded

List installed plugins in the active client and start a fresh session. For a hosted install, verify the installed version and use that client's update command. For a local clone, Claude Code and Copilot CLI read the folder live, while Codex needs another `codex plugin add NAME@ai-dev-tools`. For a Codex hook that never fires, check trust in `/hooks` after install or an update that changed the hook. Evidence `repo://README.md#L29-L30` and `repo://README.md#L79-L81`.

If a Python plugin fails on launch, check `python3 --version` in the shell that starts the client; Python 3.9 or newer is required (works with default macOS Python). For ccc, Copilot and Codex session lookup falls back to a new session when Python is too old or unavailable. Evidence `repo://README.md#L29-L32` and `repo://ccc/README.md#L63-L69`.

## Reproduce a missing hook event

Check the client's working directory and output schema. Claude Code runs hooks from the project and passes agent context under `hookSpecificOutput`. Copilot CLI runs hooks from the plugin folder, exports the project as `CLAUDE_PROJECT_DIR`, and expects top-level `additionalContext`. Codex runs hooks from the project, uses `hookSpecificOutput`, and rejects unknown top-level fields. Run `devtools/smoke --only 05-harnesses` to exercise real clients in throwaway profiles using a stand-in model, with no login required. Evidence `repo://docs/tool-development.md#L82-L94`.

For Skill Guard, use `/guard-status` to inspect tiers and requirements. A transition outside the harness is invisible. Codex lacks a skill-use event, so Skill Guard relies on an explicit skill reference in the prompt or a shell read of the installed skill; implicit skill selection can be missed. Set `SKILL_GUARD_DEBUG=1` for hook failures on stderr. Evidence `repo://skill-guard/README.md#L55-L59` and `repo://skill-guard/README.md#L76-L88`.

## Recover an incomplete analyzer index

For Session Analyzer, run `paths` and verify the configured archive exists. Populate a missing mirror with `session-archive sync` or point `archive_root` at an existing mirror, then run `session-analyzer sync` with the profile you plan to report on. Evidence `repo://session-analyzer/README.md#L48-L68` and `repo://session-analyzer/README.md#L73-L76` and `repo://session-analyzer/README.md#L102-L106`.

If a previous source becomes unreadable, missing or damaged with fewer records, the analyzer keeps its previous index. Repair or remount the source and retry. Use `sync --allow-empty` after an intentional removal or archive-root change when the index should shrink. An intact file that got shorter is indexed with a warning. Evidence `repo://session-analyzer/README.md#L102-L106`.
