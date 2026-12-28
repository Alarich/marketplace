# autocleanup

Give Bash commands a private temporary directory and reclaim it when the session ends on Linux.

## Why

Concurrent builds, tests and downloads can fill a shared temporary directory long before the daily cleanup runs.

## How it works

The plugin creates a directory under `/tmp/autocleanup-<uid>/<client>-<uuid>`. Claude Code uses its sandbox workspace under `/tmp/claude-<uid>` instead and sets TMPDIR through its environment file. Copilot CLI adds a TMPDIR export to Bash commands without deciding permissions. Codex reads a Bash startup file. Pi sets the environment for its Bash tool and interactive shell commands.

On exit, a detached process checks for live jobs and mounts before moving each eligible directory aside and removing it. Claude Code also cleans its session scratchpad.

## Install

Linux with Python 3.12 or newer. Register the marketplace once per client.

Claude Code

```text
/plugin marketplace add https://github.com/alarich/marketplace
/plugin install autocleanup@ai-dev-tools
```

GitHub Copilot CLI

```sh
copilot plugin marketplace add https://github.com/alarich/marketplace
copilot plugin install autocleanup@ai-dev-tools
```

Codex

```sh
codex plugin marketplace add https://github.com/alarich/marketplace
codex plugin add autocleanup@ai-dev-tools
```

Review the plugin in `/hooks` and configure Bash below.

Pi, from a marketplace checkout

```sh
pi install "$PWD/autocleanup"
```

## Usage

Start a fresh session and run `mktemp` in Bash. Save anything you want to keep outside the private directory before exiting, clearing or switching sessions. Resuming a conversation does not restore deleted files.

## Configuration

For Codex, point `BASH_ENV` in `[shell_environment_policy.set]` in `~/.codex/config.toml` at the absolute path of `autocleanup/hooks/codex-env.bash` in your checkout or installed plugin. If you already use a startup file, source the script from there. Remove this setting when uninstalling. Other clients need no settings.

## Data

Cleanup targets only the session directory and, for Claude, `/tmp/claude-<uid>/<project>/<session-id>/scratchpad`. It reads mount information and checks local process environments for the temporary directory or Claude session ID. Each start creates a local marker so a shared session stays intact until its last client exits. A missed exit can leave a marker until OS cleanup. No data leaves the machine. Transcripts stay in place.

## Limits

Programs that hardcode `/tmp` ignore TMPDIR. Jobs that hide or discard the identifying environment may go undetected. A busy directory, unsafe permissions, a mount, a crash or a forced stop can leave files behind. Keep OS temporary file cleanup enabled.

Ending a turn leaves the session open. Closing a Claude Agent SDK query triggers cleanup on a normal exit. In a host application archive behavior depends on whether it closes the session.

## Development

Run `devtools/validate --plugin autocleanup`, `devtools/smoke --only 88-autocleanup` and `devtools/smoke --only 05-harnesses` from the marketplace root.
