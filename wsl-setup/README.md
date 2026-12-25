# wsl-setup

Target layout, setup steps and a read-only checker for a Windows PC whose development happens in WSL.

## Why

A WSL machine can look finished and still fail when you need it: services that wait for a Windows sign-in, a sign-in borrowed from Windows, a tool that is really the Windows copy, or updates that never cover what you installed. This plugin writes down what a good setup looks like and checks a machine against it.

## How it works

- [The target layout](skills/wsl-setup/references/layout.md) says what belongs in Windows and what in Ubuntu, and why.
- [The setup steps](skills/wsl-setup/references/setup.md) give the commands for each check, and an acceptance test with a real restart.
- `wsl-setup doctor` compares the machine to the layout. It covers the system, resources, development tools, sign-ins, Docker, start-up without a login, remote access and updates.

The skill has the agent run the checker, agree on changes with you, make them one at a time and check again. The checker itself changes nothing.

## Install

Claude Code

```text
/plugin marketplace add https://github.com/alarich/marketplace
/plugin install wsl-setup@ai-dev-tools
```

GitHub Copilot CLI

```sh
copilot plugin marketplace add https://github.com/alarich/marketplace
copilot plugin install wsl-setup@ai-dev-tools
```

Codex

```sh
codex plugin marketplace add https://github.com/alarich/marketplace
codex plugin add wsl-setup@ai-dev-tools
```

Register the marketplace once per client. Start a new session after installation.

## Usage

Ask the agent to set up or check your WSL environment, or run the checker inside WSL from a clone:

```sh
wsl-setup/bin/wsl-setup doctor                    # a machine you sit at
wsl-setup/bin/wsl-setup doctor --server --online  # a machine that must work unattended
wsl-setup/bin/wsl-setup doctor --only docker      # one check
wsl-setup/bin/wsl-setup list                      # all checks and their ids
```

| Result | Meaning |
| --- | --- |
| `ok` | Matches the layout |
| `warn` | Works, but worth a look |
| `fail` | Blocks normal use |
| `skip` | Not checked |

It exits 0 without failures, 1 when a check fails or outside WSL 2, and 2 for wrong arguments. `--json` prints the results for scripts.

## Configuration

There is no configuration file.

- `--server` turns missing start-up and remote access from a warning into a failure.
- `--online` asks GitHub for the latest WSL release. It is the only check that looks up something on the internet for its own sake.
- `--code-dir DIR` names your code folder when it isn't `~/code`.
- `--skip ID` leaves out a check.
- `--no-windows` skips what only Windows knows, which also makes it faster.

## Data

Nothing is stored. The checker reads system settings and asks installed tools for their status, and `gh auth status` contacts GitHub. For the Windows side it runs one read-only PowerShell command. Its output has no host names, user names, email addresses or tokens.

## Limits

- WSL 2 only. The steps are written for Ubuntu, and release and package checks skip or warn on other distributions.
- It checks settings, not whether the machine really survives a restart. Do the acceptance test for that.
- Sign-in checks cover GitHub CLI, Claude Code and Codex. An account over its usage limit still counts as signed in.
- Remote access is recognised for T3 Code and for an SSH server.
- Windows checks need WSL's Windows interop. Without it they are skipped.

## Development

Run `devtools/validate --plugin wsl-setup` from the marketplace root. Each check is a function that reads a small `Env` object, so the tests in `tests/wsl-setup/` replace that object and need neither WSL nor Windows.
