# ccc

A launcher that resumes the latest interactive session in the current folder, or starts a new one, in Claude Code, Copilot CLI, Codex or pi.

## Why

You get back into your work in any folder with one short command and your usual settings.

## How it works

The plugin ships the script at `bin/ccc`. Its SessionStart hook compares it with `~/.local/bin/ccc`. While that file is missing or different, the hook has the agent ask whether to install it there, showing the difference first when a copy exists. If you agree, it installs the script with `install -m 755` and keeps the previous regular file at a unique `.bak-XXXXXXXX` path. When the contents match and the regular file lacks execute permission, the hook offers to add it. A symlinked `~/.local/bin/ccc` is left alone. Directories and special files at that path are skipped. If you decline, it recommends `/plugin disable ccc@ai-dev-tools` (Copilot CLI: `copilot plugin disable ccc@ai-dev-tools`).

## Install

Claude Code

```text
/plugin marketplace add /absolute/path/to/clone
/plugin install ccc@ai-dev-tools
```

GitHub Copilot CLI

```sh
copilot plugin marketplace add /absolute/path/to/clone
copilot plugin install ccc@ai-dev-tools
```

Register once per client. Replace the path with your local clone or, after publication, `alarich/marketplace`. Start a new session after installation.

To install the script by hand:

```sh
mkdir -p ~/.local/bin
install -m 755 <clone>/ccc/bin/ccc ~/.local/bin/ccc
```

## Usage

`ccc`, `ccc -n`, `ccc -w`, `ccc --copilot`, `ccc --codex`, `ccc --pi`. See `skills/ccc/SKILL.md` for the flags and how each tool behaves. Codex tests `-w` in the directory selected by `-C` or `--cd`.

## Configuration

ccc has no configuration file. Put `~/.local/bin` on `PATH` after installing the launcher. Select a harness with `--copilot`, `--codex`, `--pi` or `--claude` (the default). Claude starts with auto mode enabled and Codex with `--approve-for-me`. Set `defaultPermissionMode` in Copilot’s settings if you want assisted mode. ccc prepends a Node heap setting and retains existing `NODE_OPTIONS`.

## Data

Resume looks up sessions in the selected harness's own history. For Copilot, the launcher honors `COPILOT_HOME` and uses the newest recorded user message timestamp for this folder and skips unreadable or malformed records. For Codex, it honors `CODEX_HOME` and looks up sessions for the directory selected by `-C` or `--cd`. The launcher also reads older Codex stores and passes `ccc --codex --help` through unchanged. ccc keeps no separate session database. Launcher backups stay in `~/.local/bin`.

## Limits

Unix only. The selected harness must be on `PATH`. Copilot and Codex session lookup needs `python3`; without it, ccc starts a new session.

## Development

Run `devtools/validate --plugin ccc` from the marketplace root. When you change `bin/ccc` in the clone, bump the version in `.claude-plugin/plugin.json` and add a CHANGELOG.md entry. A local-clone install reads the folder live, so its hook offers the new script at the next session; a hosted install offers it after `/plugin update ccc@ai-dev-tools`.
