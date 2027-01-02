# Set up a machine

`bin/agent-setup install` prepares every coding agent on a machine. Run it from a clone, or from the installed plugin's folder. It needs Python 3.9+, Node 22.20+ with npm, and network access. Run it again to update.

It does four things. If one fails, the others still run, and the command ends with an error.

1. **Rules.** It runs `agent-defaults install` for each client that has a home folder.
2. **Plugin.** It adds agent-defaults to Claude Code, Copilot CLI, Codex and Pi where it is missing. On Windows it copies this plugin's skills instead, because the hooks need a POSIX shell. Pi loads the plugin from its folder, so it is only added from a clone.
3. **External skills.** It downloads the skills in the table below.
4. **OpenSpec.** It installs the OpenSpec command and its dependencies.

| Source | Skills |
| --- | --- |
| [Fission-AI/OpenSpec](https://github.com/Fission-AI/OpenSpec) | openspec, openspec-apply-change, openspec-archive-change, openspec-explore, openspec-propose, openspec-sync-specs |
| [cursor/plugins](https://github.com/cursor/plugins) (pstack) | bro, correct, no-comments, reflect, teach, unslop, with how and why, which teach calls, and the comment-sicko agent |
| [mattpocock/skills](https://github.com/mattpocock/skills) | grill-me, grill-with-docs, improve-codebase-architecture, with grilling, domain-modeling and codebase-design, which they call |
| [t3dotgg/tstack](https://github.com/t3dotgg/tstack) | full-send |
| [anthropics/claude-plugins-official](https://github.com/anthropics/claude-plugins-official) | skill-creator |

## What is locked

This repository holds no external skill. `external/skills.json` names a commit and the SHA-256 of each file. The command downloads everything first and writes nothing if one hash differs. `external/openspec/package-lock.json` does the same for OpenSpec. `npm ci` checks each package against it and runs no install scripts.

## Where things go

- Skills go to `~/.agents/skills`, which Codex, Copilot CLI, Pi and OpenCode read, and to `~/.claude/skills`.
- For Antigravity (`agy`), `config/skills.json` points to `~/.agents/skills` and the active marketplace plugins' `skills/` folders (skipping archived `gitlab-report`), preserving existing entries and `inherits`. Run from a clone (or with Claude Code's marketplace clone present) to wire marketplace plugin skills; from a cache without one, only `~/.agents/skills` is wired and the command reports the error.
- The agent goes to the `agents` folder of Claude Code, Copilot CLI, Codex, OpenCode and Antigravity (`config/agents`), in each client's format. Pi has no agents.
- Antigravity covers `~/.gemini`, `GEMINI_HOME`, and T3 Code provider folders under `~/.t3/userdata/providers/antigravity/*/config` (an explicit `GEMINI_HOME` outside T3 Code selects only that profile).
- OpenSpec goes to `~/.local/share/ai-dev-tools/agent-defaults/`, with the command in `~/.local/bin`.

A skill that something else installed, or that you edited, is left alone, and named if it differs from the lock. `install --replace` moves it to `replaced/` in that data folder first. `agent-setup status` compares the skills and OpenSpec with the lock and needs no network.

## Change the list

Edit the commit, `skills` or `agents` of a source in `external/skills.json` and run `agent-defaults/bin/agent-setup lock`, which refreshes the hashes. Read the difference between the two upstream commits before you commit the lock, because agents follow these texts. For OpenSpec, change the version in `external/openspec/package.json` and run `npm install --package-lock-only --ignore-scripts` there.
