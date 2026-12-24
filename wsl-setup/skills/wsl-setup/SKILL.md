---
name: wsl-setup
description: Set up, check or repair a Windows PC whose development happens in WSL. Covers the target layout, always-on remote access, sign-ins, Docker, memory, automatic updates and restarts. Use when the user sets up a new WSL or Ubuntu machine, asks whether their environment is set up properly, wants to send work to it from another machine, or reports that something didn't come back after a restart.
---

# wsl-setup

Bring a WSL machine to a known-good state and prove that it is there. The tool only looks. You make the changes, one at a time, with the user's agreement.

## Running the tool

`wsl-setup` below means the executable `${CLAUDE_PLUGIN_ROOT}/bin/wsl-setup`. If that variable appears unexpanded, the plugin root is the folder two levels above this skill's real folder, after resolving symlinks such as `.agents/skills/<name>`. Run it inside the Linux distribution, as the user who will do the work.

## Readiness check

```sh
wsl-setup doctor                    # a machine somebody sits at
wsl-setup doctor --server --online  # a machine that must work unattended
```

It exits 1 when a check fails. `ok` needs nothing. `warn` is worth raising with the user. `fail` blocks normal use. `skip` was not checked, so never report it as passed. `--json` prints the same for scripts, `--only ID` reruns one check and `wsl-setup list` shows all ids.

## Workflow

1. Run `doctor` first. On a new machine without a distribution, start from [the target layout](references/layout.md) instead.
2. Read [the layout](references/layout.md) for what the machine should look like and why.
3. Tell the user what is wrong, in order of effect. Ask only about real choices: the machine's role, memory split, restart hours, passwordless sudo.
4. Fix items with [the setup steps](references/setup.md), listed by check id. Rerun the check after each fix.
5. Collect the sign-ins and give them to the user together. Codes expire within about 15 minutes, so start them when the user is there.
6. Finish with the [acceptance test](references/setup.md#acceptance-test). A green `doctor` shows the configuration, not that the machine survives a restart.

## Rules

- **Look for running work before stopping anything.** `wsl --shutdown`, `wsl --update` and a Windows restart end every task, container and session. Check for agents, containers and uncommitted work, and ask when something runs.
- **Look inside before deleting** a distribution, disk image or program profile. `wsl --unregister` can't be undone. Set up the replacement first, then remove the old one.
- **Never work around the Windows admin prompt.** When it is declined or times out, say what it was for and let the user start it again.
- **Don't take a success message as proof.** An installer can hand over to a background process and return early. Check the result.
- **Give Windows programs a closed stdin** (`</dev/null`) in scripts. Otherwise they swallow the rest of a script that is piped to the shell.
- **Keep secrets out of the chat and the repository.** Use device codes, and never print tokens.

## Setup and configuration

There is no configuration file and nothing is stored. Use `--code-dir DIR` when code is not in `~/code`, and `--skip ID` for something the user has chosen to leave out.

## Reporting

Say what was checked, what was changed and what is still open. Name the parts that were not tested, such as a real restart or access from another machine.
