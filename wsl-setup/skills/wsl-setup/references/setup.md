# Setup steps

Steps by check id, in the order for a new machine. `<distro>` is the name `wsl -l -v` shows and `<user>` is the Linux user. Blocks marked PowerShell run in Windows. Look up current versions and install commands instead of trusting old ones, and read an install script before running it.

## wsl2, release

PowerShell. The update stops everything in WSL, so check for running work first.

```powershell
wsl --update
wsl --list --online
wsl --install Ubuntu-26.04 --no-launch
```

To replace an old distribution, install the new one beside it and move what matters. List the old home folder, services and databases, show the user what would be lost, and only then run `wsl --unregister <old>`.

## user, systemd

As root in the distribution (`wsl -d <distro> -u root`):

```sh
useradd -m -s /bin/bash -G sudo <user>
```

The new user has no password, so `sudo` can't work yet. Ask the user to run `wsl -d <distro> -u root passwd <user>` and type one; never ask for it in the chat.

`/etc/wsl.conf`:

```ini
[boot]
systemd=true

[user]
default=<user>
```

Apply it with `wsl --terminate <distro>`. For a failed unit, read `systemctl status <unit>` and `journalctl -u <unit>`.

## sudo

Only with the user's agreement. Always check the file before installing it, because a broken one locks `sudo`:

```sh
echo '<user> ALL=(ALL:ALL) NOPASSWD: ALL' > /tmp/90-user
visudo -cf /tmp/90-user && sudo install -m 0440 -o root -g root /tmp/90-user /etc/sudoers.d/90-user
```

## clock

`timedatectl set-ntp true`. After Windows sleeps, the clock can lag for a short time.

## memory, cpu, keep-running

Write `%UserProfile%\.wslconfig` as shown in [layout.md](layout.md#resources), sized for the machine. It takes effect after `wsl --shutdown`.

## disk

`docker system df` and the package caches are the usual causes. The disk image in Windows doesn't shrink by itself. Never delete `ext4.vhdx`: it is the whole distribution.

## code-dir

Create `~/code` and clone into it. For a repository on the Windows drive, push or copy uncommitted work, stashes and ignored files first, then clone again. Copying the folder brings wrong line endings and execute bits along.

## tools, extra-tools

```sh
sudo apt-get update
sudo apt-get install -y build-essential pkg-config libssl-dev git git-lfs curl jq ripgrep fd-find shellcheck python3-venv python3-pip unzip zip rsync tmux
```

Install GitHub CLI and Docker from their own apt repositories, uv and Rust with their official installers, and Node from nodejs.org or a version manager. Compare checksums where they are published. Put links to tools that services need in `/usr/local/bin` or `~/.local/bin`.

## git-identity, github

```sh
git config --global user.name '<name>'
git config --global user.email '<id>+<login>@users.noreply.github.com'
gh auth login --hostname github.com --git-protocol https --web --skip-ssh-key
gh auth setup-git
```

`gh auth login` prints a code for <https://github.com/login/device>, which the user can enter on any device. Without a keyring in Linux, gh keeps the token in `~/.config/gh/hosts.yml`, readable by this user only. Add `-s workflow` if the user pushes GitHub Actions files.

## agents

Install each agent in Linux and sign in there. Use a device code where there is one, such as `codex login --device-auth`. `claude auth login` prints a link and waits for the code from the page. Then run one real task, because a sign-in can be valid while the account is over its usage limit.

## docker

Install `docker-ce`, `docker-ce-cli`, `containerd.io`, `docker-buildx-plugin` and `docker-compose-plugin` from Docker's apt repository, then:

```sh
sudo systemctl enable --now docker
sudo usermod -aG docker <user>
```

The group applies to new sessions. Membership equals root access. If Docker Desktop is installed, list its containers, volumes and images before offering to uninstall it.

## linger

`sudo loginctl enable-linger <user>`

## boot

PowerShell as administrator. The task runs as the user whether signed in or not and stores no password:

```powershell
$a = New-ScheduledTaskAction -Execute "$env:SystemRoot\System32\wsl.exe" -Argument '-d <distro> --exec /usr/bin/sleep infinity'
$t = New-ScheduledTaskTrigger -AtStartup
$s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 20 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew
$p = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType S4U -RunLevel Limited
Register-ScheduledTask -TaskName 'Start Ubuntu at boot (WSL)' -Action $a -Trigger $t -Settings $s -Principal $p
```

`sleep infinity` keeps the distribution open. Test it without a restart: stop WSL, start only this task, and check that services, GitHub and one agent task work. Wi-Fi must be saved for all users to connect before a sign-in.

## remote, service-path

For T3 Code, install the Linux version, run `t3 up --connect`, and give the service the PATH it needs in `~/.config/systemd/user/t3code.service.d/path.conf`:

```ini
[Service]
Environment=PATH=%h/.local/bin:%h/.cargo/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/mnt/c/Windows/System32/WindowsPowerShell/v1.0:/mnt/c/Windows/System32
```

Then `systemctl --user daemon-reload && systemctl --user restart t3code`. The restart ends running tasks. After a start, the public address can take one to two minutes to answer, and T3 Code may log that it isn't reachable until then.

To keep this computer's agent sessions in an archive on another one, it also needs an SSH server. The `session-archive` skill on that other computer has the steps.

## sleep

PowerShell. This changes only the plugged-in settings of the current power plan:

```powershell
powercfg /setacvalueindex SCHEME_CURRENT SUB_BUTTONS LIDACTION 0
powercfg /change standby-timeout-ac 0
powercfg /change hibernate-timeout-ac 0
powercfg /setactive SCHEME_CURRENT
```

Warn that a closed laptop still gets warm, so it doesn't belong in a bag while it's plugged in.

## packages

Install `unattended-upgrades` and allow the added sources in `/etc/apt/apt.conf.d/52unattended-upgrades-local`. Find each origin with `apt-cache policy`, in the `o=` field:

```text
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
Unattended-Upgrade::Allowed-Origins {
  "${distro_id}:${distro_codename}-updates";
  "Docker:${distro_codename}";
  "gh:stable";
};
```

Check with `sudo unattended-upgrade --dry-run --debug`.

## restart, wsl-version

Plan `wsl --update`, `wsl --shutdown` and a Windows restart together, at a time when nothing runs.

## active-hours

Settings > Windows Update > Advanced options > Active hours, set manually. Choose with the user when a restart hurts least.

## Lean Windows

Not part of `doctor`, because it is a matter of taste. List programs, startup entries, services and scheduled tasks with their memory use. Let the user decide, and check for saved logins, mail and unsynced files before uninstalling. Leave security software, drivers and power management alone. High memory use right after an update is often a scan that ends by itself.

## Acceptance test

1. `wsl-setup doctor --server --online` has no `fail`, and the user knows about every `warn`.
2. Run a small task through the remote service with each agent: host name, `gh api user --jq .login`, `docker run --rm hello-world`.
3. With nothing running, restart Windows and **don't sign in**.
4. From another machine, connect and run the same task.
5. Sign in and compare the times: `uptime -s` in Ubuntu must be earlier than the Windows sign-in.

Without a second machine, say that steps 3 and 4 were not tested.
