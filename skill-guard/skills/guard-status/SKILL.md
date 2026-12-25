---
name: guard-status
version: 0.1.0
description: Shows what skill-guard is tracking in this session. It lists configuration tiers, loaded, shadowed, skipped and disabled guards, requirements not available here, dropped phases, and each open phase's requirement state as of the last turn end. Use when a skill-guard reminder is unexpected or missing, or to check which guards are active.
allowed-tools: Bash(node:*)
---

# skill-guard status

In Claude Code, run this command and print its output to the user unchanged:

```bash
node "${CLAUDE_PLUGIN_ROOT}/scripts/hook.cjs" status --session "${CLAUDE_SESSION_ID}" --cwd "${CLAUDE_PROJECT_DIR}" --data "${CLAUDE_PLUGIN_DATA}"
```

In Copilot CLI, use the session ID from `/session info` and the session's project directory. If the plugin root is unavailable in the environment, find it two levels above this skill's real directory. Pass the Copilot plugin data directory explicitly if its environment variable is unavailable. When hooks use the default data home, omit `--data` to use that same fallback.

```bash
COPILOT_CLI=1 node "<plugin-root>/scripts/hook.cjs" status --session "<session-id>" --cwd "<project>" --data "<copilot-plugin-data>"
```

In Codex, the plugin root is also two levels above this skill's real directory. Replace `ai-dev-tools` if the marketplace has another name:

```bash
node "<plugin-root>/scripts/hook.cjs" status --session "$CODEX_THREAD_ID" --cwd "<project>" --data "${CODEX_HOME:-$HOME/.codex}/plugins/data/skill-guard-ai-dev-tools"
```

The state it reads is written at each turn end, so work done in the current turn is not shown yet. If the command fails, show its error; do not reconstruct the status by hand.
