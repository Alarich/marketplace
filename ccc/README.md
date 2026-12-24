# ccc

A launcher that resumes the latest interactive session in the current folder, or starts a new one, in Claude Code, Copilot CLI, Codex or pi.

## Why

You get back into your work in any folder with one short command and your usual settings.

## How it works

The plugin ships the script at `bin/ccc`. Its SessionStart hook compares it with `~/.local/bin/ccc`. While that file is missing or different, the hook has the agent ask whether to install it there, showing the difference first when a copy exists. If you agree, it installs the script with `install -m 755` and keeps the previous regular file at a unique `.bak-XXXXXXXX` path. When the contents match and the regular file lacks execute permission, the hook offers to add it. A symlinked `~/.local/bin/ccc` is left alone, except that for a broken link the hook asks whether to restore its target or replace the link. Directories and special files at that path are skipped. If you decline, it recommends `/plugin disable ccc@ai-dev-tools` (Copilot CLI: `copilot plugin disable ccc@ai-dev-tools`).

## Install

Claude Code

```text
/plugin marketplace add https://github.com/alarich/marketplace
/plugin install ccc@ai-dev-tools
```

GitHub Copilot CLI

```sh
copilot plugin marketplace add https://github.com/alarich/marketplace
copilot plugin install ccc@ai-dev-tools
```

Register the marketplace once per client. Start a new session after installation.

To install the script by hand:

```sh
mkdir -p ~/.local/bin
git clone https://github.com/alarich/marketplace
install -m 755 marketplace/ccc/bin/ccc ~/.local/bin/ccc
```

## Usage

```sh
ccc                 # resume the latest Claude Code session in this folder, or start one
ccc -n              # always start a new session
ccc -w              # new session in a fresh git worktree (ignored outside a repo, and for pi)
ccc --copilot       # Copilot CLI; also --codex and --pi
ccc --codex login   # harness subcommands pass straight through
```

ccc reads its own flags anywhere before `--` and passes the rest to the harness. Codex tests `-w` in the directory selected by `-C` or `--cd`. Give Copilot a starting prompt with `-i "<prompt>"`, since it rejects a bare one. ccc only starts interactive sessions: it refuses `-p`, `--print`, `--prompt`, `codex exec` and `codex review` with exit code 2. Codex's `-p` means `--profile` and passes through.

## Configuration

ccc has no configuration file. Put `~/.local/bin` on `PATH` after installing the launcher. Select a harness with `--copilot`, `--codex`, `--pi` or `--claude` (the default). Claude starts with auto mode enabled and Codex with `--approve-for-me`. Set `defaultPermissionMode` in Copilot’s settings if you want assisted mode. ccc prepends a Node heap setting and retains existing `NODE_OPTIONS`.

## Data

Resume looks up sessions in the selected harness's own history. For Copilot, the launcher honors `COPILOT_HOME` and uses the newest recorded user message timestamp for this folder and skips unreadable or malformed records. For Codex, it honors `CODEX_HOME` and looks up sessions for the directory selected by `-C` or `--cd`. The launcher also reads older Codex stores and passes `ccc --codex --help` through unchanged. ccc keeps no separate session database. Launcher backups stay in `~/.local/bin`.

## Limits

Unix only. The selected harness must be on `PATH`. Copilot and Codex session lookup needs `python3`; without it, ccc starts a new session.

## Development

Run `devtools/validate --plugin ccc` from the marketplace root. When you change `bin/ccc` in the clone, bump the version in `.claude-plugin/plugin.json` and add a CHANGELOG.md entry. A local-clone install reads the folder live, so its hook offers the new script at the next session; a hosted install offers it after `/plugin update ccc@ai-dev-tools`.
