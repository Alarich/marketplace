---
name: ccc
description: Install, update or explain ccc, the launcher that resumes the latest interactive session in the current folder (or starts one) in Claude Code, Copilot CLI, Codex or pi. Use when the user asks about ccc, wants it installed or updated, or asks how to start or resume a harness session in a folder with their usual settings.
---

# ccc: session launcher

## Where it lives

The plugin ships the launcher at `${CLAUDE_PLUGIN_ROOT}/bin/ccc`. If that variable appears unexpanded, the plugin root is the folder two levels above this skill's folder (`<plugin root>/skills/ccc/`).

Its install location is `~/.local/bin/ccc`. Check that `command -v ccc` finds it after installation. While the two differ, the plugin's SessionStart hook asks you to offer the install. Install only with the user's consent:

```sh
mkdir -p ~/.local/bin
install -m 755 '<plugin root>/bin/ccc' ~/.local/bin/ccc
```

When `~/.local/bin/ccc` already exists and differs, show `diff ~/.local/bin/ccc '<plugin root>/bin/ccc'` first and reserve a unique backup with `mktemp ~/.local/bin/ccc.bak-XXXXXXXX` when performing the update. Copy the old launcher to that path with `cp -p` before installing. If it is a symlink, do not replace the link; point the user at the file it links to. If the user does not want it installed, recommend `/plugin disable ccc@ai-dev-tools` (Copilot CLI: `copilot plugin disable ccc@ai-dev-tools`) so the hook stops asking.

## What it does

```sh
ccc                 # resume the latest Claude Code session in this folder, or start one
ccc -n              # always start a new session
ccc -w              # new session in a fresh git worktree (ignored outside a repo, and for pi)
ccc --copilot       # Copilot CLI instead of Claude Code
ccc --codex         # Codex
ccc --pi            # pi
ccc --codex login   # harness subcommands pass straight through
ccc --codex --profile work login   # Codex global options can precede subcommands
```

Wrapper flags are read anywhere before `--`; everything else goes to the harness.

- Claude Code starts in auto mode (`--enable-auto-mode`) and resumes with `-c`.
- Copilot CLI resumes the folder's session with the most recent user message from `COPILOT_HOME` (default `~/.copilot`). Its assisted permission mode comes from `defaultPermissionMode` in Copilot's settings. Pass a starting prompt with `-i "<prompt>"`; Copilot rejects a bare one.
- Codex runs with `--approve-for-me` and resumes the latest TUI thread for the selected folder, honoring `CODEX_HOME` and `-C` or `--cd`.
- pi resumes with `-c` and has no permission mode.

ccc only starts interactive sessions. It refuses `-p`, `--print`, `--prompt`, `codex exec` and `codex review`, exits 2 and points at the harness itself. Codex's `-p` means `--profile` and passes through.

Copilot and Codex session lookup needs `python3`; without it ccc starts a new session.
