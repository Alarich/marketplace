# Target layout

What a good WSL development machine looks like. The ids in brackets are the checks of `wsl-setup doctor`.

## Who does what

| Windows | Ubuntu in WSL |
| --- | --- |
| Boots the machine and starts WSL | Holds all code, tools, agents and containers |
| Power, sleep, update restarts, drivers | Runs services through systemd |
| Browser, editor window | Serves remote access |

Keep Windows thin. Every program that starts with it takes memory from WSL.

## System

- WSL 2 with the newest Ubuntu LTS, about three months after its release [wsl2, release].
- systemd on [systemd], and a normal user as default, never root [user]. Agents refuse unattended mode as root.
- `sudo` without a password only if unattended tasks should install software [sudo]. It gives every task full control of the distribution, and through it access to the user's Windows files. Ask first.

## Resources

- All CPU threads [cpu]. The scheduler shares them well.
- 50 to 85 percent of the memory, with at least 4 GB left for Windows, 6 GB when somebody also works in Windows [memory]. WSL takes memory as it needs it, so the limit is a ceiling.
- Swap of about half the WSL memory, so a large build slows down instead of being killed.

`%UserProfile%\.wslconfig` on a 32 GB machine:

```ini
[wsl2]
memory=26GB
swap=16GB
processors=8
vmIdleTimeout=-1

[general]
instanceIdleTimeout=-1
```

## Files

```text
~/code/<repo>          repositories, one folder each
~/.local/bin           tools installed for the user
~/.config/systemd/user services of the user
```

Code stays on the Linux disk [code-dir]. Under `/mnt/c` file access is many times slower, symlinks arrive as text files, and execute bits and file watching are unreliable. From Windows, open `\\wsl.localhost\<distribution>\home\<user>\code`.

## Tools and sign-ins

- Everything is installed in Linux [tools, extra-tools]. WSL adds the Windows PATH, so a missing Linux tool can silently resolve to a Windows copy.
- Project tools follow the versions each repository pins.
- Git has a name and email [git-identity]. GitHub's `noreply` address keeps the real one out of public commits.
- GitHub, and each agent, has its own sign-in inside Linux [github, agents]. A sign-in borrowed from Windows can be locked until somebody signs in there.
- Docker Engine runs in Ubuntu as a service [docker]. Docker Desktop isn't needed: it starts after a Windows sign-in and can take over the `docker` command.

## Always on

For a machine that receives work from elsewhere. All of it must hold before anyone signs in to Windows.

- A scheduled task starts WSL **at boot**, as the user, without a stored password [boot]. A task at sign-in isn't enough, because an update restart leaves the machine at the sign-in screen.
- WSL doesn't stop when idle [keep-running], and lingering keeps the user's services running without a login [linger].
- Remote access is a service in Ubuntu, such as T3 Code with T3 Connect, or an SSH server [remote]. Prefer an outgoing tunnel or a private network over open ports.
- The service has its own PATH [service-path]. It doesn't read shell profiles, so tools that work in a terminal can be missing there.
- The PC stays awake when plugged in, also with a closed lid [sleep].

## Updates

Four things update separately:

| What | How | Interrupts work |
| --- | --- | --- |
| Ubuntu, Docker and other apt packages [packages] | `unattended-upgrades`, daily | A Docker update can restart containers |
| Tools with their own installer: agents, uv, Rust, Node, T3 Code | Their own update command | Only their own service |
| WSL and its kernel [wsl-version] | `wsl --update` by hand | **Stops everything in WSL** |
| Windows [active-hours, restart] | Automatic, outside active hours | **Restarts the PC** |

- By default `unattended-upgrades` only covers Ubuntu's own packages. Added sources, such as Docker and GitHub CLI, must be allowed by origin.
- WSL installed through the Microsoft Store can update by itself. Otherwise nobody updates it, so check it about once a month, together with a planned restart.
- Active hours can protect at most 18 hours. Put the remaining window where a restart hurts least. A yearly Windows version upgrade takes much longer than a normal update, and the settings need a check afterwards.
