"""wsl-setup judges a machine from facts, so a fake Env stands in for one."""

from __future__ import annotations

import base64
import importlib.machinery
import importlib.util
import json
import subprocess
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "wsl-setup" / "bin" / "wsl-setup"
RELEASES = """version,codename,series,created,release,eol,eol-server
8.04 LTS,Hardy Heron,hardy,2007-10-18,2008-04-24,2011-05-12,2013-05-09
24.04 LTS,Noble Numbat,noble,2023-10-26,2024-04-25,2029-05-31,2029-05-31
25.10,Questing Quokka,questing,2025-04-17,2025-10-09,2026-07-09
26.04 LTS,Resolute Raccoon,resolute,2025-10-09,2026-04-23,2031-05-29,2031-05-29
"""
GOOD_WINDOWS = {
    "memory": 32 * 1024**3,
    "processors": 8,
    "tasks": [{"boot": True, "logon": "S4U"}],
    "wslconfig": "[wsl2]\nvmIdleTimeout=-1\n[general]\ninstanceIdleTimeout = -1\n",
    "wsl_version": "3.0.5.0",
    "sleep_ac": 0,
    "hibernate_ac": 0,
    "lid_ac": 0,
    "battery": True,
    "active_start": 23,
    "active_end": 17,
}


@pytest.fixture(scope="module")
def tool():
    loader = importlib.machinery.SourceFileLoader("wsl_setup", str(TOOL))
    spec = importlib.util.spec_from_loader("wsl_setup", loader)
    assert spec
    module = importlib.util.module_from_spec(spec)
    writes, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = writes
    return module


@pytest.fixture
def env(tool, tmp_path):
    class Fake(tool.Env):
        def __init__(self):
            super().__init__(root=tmp_path / "root", code_dir=tmp_path / "code")
            self.home = tmp_path
            self.uid = 1000
            self.user = "demo"
            self.today = date(2026, 12, 25)
            self.windows = dict(GOOD_WINDOWS)
            self.paths = {}
            self.answers = {}

        def which(self, name):
            return self.paths.get(name)

        def run(self, *argv, timeout=0):
            # What the real Env answers for a program that is not there.
            missing = (127, "FileNotFoundError")
            return tool.Run(*self.answers.get(" ".join(argv), missing))

        def put(self, path, text):
            target = self.root / path.lstrip("/")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")

    return Fake()


@pytest.mark.parametrize(
    ("version", "today", "status", "text"),
    [
        ("26.04", date(2026, 12, 25), "ok", "26.04 LTS"),
        ("24.04", date(2026, 12, 25), "warn", "current LTS is 26.04"),
        ("24.04", date(2026, 5, 1), "ok", "24.04 LTS"),
        ("25.10", date(2026, 5, 1), "warn", "not an LTS"),
        ("8.04", date(2026, 12, 25), "fail", "no longer gets"),
    ],
)
def test_release(tool, env, version, today, status, text):
    env.put("/etc/os-release", f'ID=ubuntu\nVERSION_ID="{version}"\n')
    env.put("/usr/share/distro-info/ubuntu.csv", RELEASES)
    env.today = today
    result = tool.check_release(env)
    assert result.status == status
    assert text in result.text


def test_an_old_release_with_extended_updates_is_a_warning(tool, env):
    env.put("/etc/os-release", 'ID=ubuntu\nVERSION_ID="8.04"\n')
    env.put("/usr/share/distro-info/ubuntu.csv", RELEASES)
    env.put("/etc/apt/sources.list.d/ubuntu-esm-infra.sources", "")
    result = tool.check_release(env)
    assert result.status == "warn"
    assert "extended" in result.text


def test_sudo_ignores_a_remembered_password(tool, env):
    env.answers["sudo -n true"] = (0, "")
    assert tool.check_sudo(env).status == "warn"
    env.answers["sudo -k -n true"] = (0, "")
    assert tool.check_sudo(env).status == "ok"


@pytest.mark.parametrize(
    ("release", "status"),
    [
        ("6.18.0-microsoft-standard-WSL2", "ok"),
        ("4.4.0-19041-Microsoft", "fail"),
        ("6.8.0-generic", "fail"),
    ],
)
def test_wsl2(tool, env, release, status):
    env.put("/proc/sys/kernel/osrelease", release)
    assert tool.check_wsl2(env).status == status


@pytest.mark.parametrize(
    ("tasks", "server", "status"),
    [
        ([{"boot": True, "logon": "S4U"}], True, "ok"),
        ([{"boot": True, "logon": "Password"}], True, "ok"),
        ({"boot": True, "logon": "S4U"}, True, "ok"),
        ([{"boot": True, "logon": "Interactive"}], True, "fail"),
        ([{"boot": False, "logon": "S4U"}], True, "fail"),
        ([], True, "fail"),
        ([], False, "warn"),
    ],
)
def test_boot_must_not_wait_for_a_sign_in(tool, env, tasks, server, status):
    env.windows["tasks"] = tasks
    env.server = server
    assert tool.check_boot(env).status == status


def test_windows_checks_skip_without_windows(tool, env):
    env.windows = None
    for check in ("boot", "keep-running", "sleep", "wsl-version", "active-hours"):
        run = next(c.run for c in tool.CHECKS if c.id == check)
        assert run(env).status == "skip", check


@pytest.mark.parametrize(
    ("gb", "status"), [(26, "ok"), (16, "ok"), (8, "warn"), (30, "warn")]
)
def test_memory_share(tool, env, gb, status):
    env.put("/proc/meminfo", f"MemTotal: {gb * 1024**2} kB\nSwapTotal: 0 kB\n")
    assert tool.check_memory(env).status == status


def test_keep_running_needs_both_timeouts(tool, env):
    assert tool.check_keep_running(env).status == "ok"
    env.windows["wslconfig"] = "[wsl2]\nvmIdleTimeout=-1\n"
    assert tool.check_keep_running(env).status == "warn"


def test_lid_counts_only_on_a_laptop(tool, env):
    env.server = True
    env.windows["lid_ac"] = 1
    assert tool.check_sleep(env).status == "fail"
    env.windows["battery"] = False
    assert tool.check_sleep(env).status == "ok"


def test_windows_copies_do_not_count_as_installed(tool, env):
    env.paths = {name: f"/usr/bin/{name}" for name in tool.REQUIRED_TOOLS}
    assert tool.check_required_tools(env).status == "ok"
    env.paths["git"] = "/mnt/c/Program Files/Git/cmd/git.exe"
    del env.paths["make"]
    result = tool.check_required_tools(env)
    assert result.status == "fail"
    assert "missing make" in result.text
    assert "Windows copy used for git" in result.text


def github(env, tmp_path, helper, gh="\x7fELF"):
    path = tmp_path / "gh"
    path.write_text(gh, encoding="utf-8")
    env.paths["gh"] = str(path)
    env.answers["gh auth status"] = (0, "")
    query = r"git config --global --get-regexp ^credential\..*helper$"
    env.answers[query] = (0, helper)


def test_github_sign_in_must_live_in_linux(tool, env, tmp_path):
    good = "credential.https://github.com.helper !/usr/bin/gh auth git-credential"
    github(env, tmp_path, good)
    assert tool.check_github(env).status == "ok"
    github(env, tmp_path, "")
    assert tool.check_github(env).status == "warn"
    env.server = True
    github(env, tmp_path, "credential.helper /mnt/c/git-credential-manager.exe")
    assert tool.check_github(env).status == "fail"
    github(env, tmp_path, good, gh="#!/bin/sh\nexec gh.exe\n")
    assert tool.check_github(env).status == "fail"


def test_agents(tool, env):
    assert tool.check_agents(env).status == "fail"
    env.paths["claude"] = "/mnt/c/tools/claude"
    assert "only a Windows copy" in tool.check_agents(env).text
    env.paths["claude"] = "/usr/bin/claude"
    env.answers["claude auth status"] = (0, '{"loggedIn": false}')
    assert "not signed in" in tool.check_agents(env).text
    env.answers["claude auth status"] = (0, '{"loggedIn": true}')
    assert tool.check_agents(env).status == "ok"


def test_docker(tool, env):
    info = "docker info --format {{.OperatingSystem}}"
    assert tool.check_docker(env).status == "warn"
    env.paths["docker"] = "/usr/bin/docker"
    assert tool.check_docker(env).status == "fail"
    env.answers[info] = (0, "Docker Desktop")
    env.server = True
    assert tool.check_docker(env).status == "fail"
    env.answers[info] = (0, "Ubuntu 26.04 LTS")
    assert "start by itself" in tool.check_docker(env).text
    env.answers["systemctl is-enabled docker"] = (0, "enabled")
    env.answers["docker compose version"] = (0, "")
    assert tool.check_docker(env).status == "ok"
    env.windows["docker_desktop"] = True
    assert tool.check_docker(env).status == "warn"


def test_remote_access(tool, env):
    env.server = True
    assert tool.check_remote(env).status == "fail"
    env.answers["systemctl is-active ssh.socket"] = (0, "active")
    assert tool.check_remote(env).status == "ok"
    env.paths["t3"] = "/usr/bin/t3"
    assert tool.check_remote(env) == ("ok", "SSH server runs")
    del env.answers["systemctl is-active ssh.socket"]
    assert tool.check_remote(env).status == "fail"
    env.answers["systemctl --user is-enabled t3code"] = (0, "enabled")
    env.answers["systemctl --user is-active t3code"] = (0, "active")
    env.answers["t3 status --json"] = (0, '{"connect": {"enabled": false}}')
    assert "Connect is off" in tool.check_remote(env).text
    env.answers["t3 status --json"] = (0, '{"connect": {"enabled": true}}')
    assert tool.check_remote(env).status == "ok"


def test_service_path(tool, env):
    show = "systemctl --user show -p MainPID --value t3code"
    assert tool.check_service_path(env).status == "skip"
    env.answers[show] = (0, "42")
    env.put("/proc/42/environ", "A=1\0PATH=/usr/bin\0")
    assert tool.check_service_path(env).status == "warn"
    powershell = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0"
    env.put("/proc/42/environ", f"PATH={env.home}/.local/bin:{powershell}\0")
    assert tool.check_service_path(env).status == "ok"


def test_package_updates_must_cover_added_sources(tool, env):
    assert tool.check_package_updates(env).status == "warn"
    env.paths["unattended-upgrade"] = "/usr/bin/unattended-upgrade"
    env.answers["systemctl is-enabled apt-daily-upgrade.timer"] = (0, "enabled")
    on = 'APT::Periodic::Unattended-Upgrade "1";\n'
    env.answers["apt-config dump"] = (0, on)
    assert tool.check_package_updates(env).status == "ok"
    env.put("/etc/apt/sources.list.d/docker.sources", "")
    assert "not for Docker" in tool.check_package_updates(env).text
    allowed = 'Unattended-Upgrade::Allowed-Origins:: "Docker:${distro_codename}";\n'
    env.answers["apt-config dump"] = (0, on + allowed)
    assert tool.check_package_updates(env).status == "ok"
    env.answers["apt-config dump"] = (0, on.replace("1", "0"))
    assert tool.check_package_updates(env).status == "warn"


@pytest.mark.parametrize(
    ("latest", "status"),
    [("3.0.5", "ok"), ("3.0.10", "warn"), ("2.9.9", "ok"), (None, "skip")],
)
def test_wsl_version(tool, env, latest, status):
    assert tool.check_wsl_version(env).status == "skip"
    env.online = True
    answer = json.dumps({"tag_name": latest}) if latest else "offline"
    env.answers[f"curl -fsS -m 15 {tool.WSL_RELEASE_API}"] = (0, answer)
    assert tool.check_wsl_version(env).status == status


def test_code_folder(tool, env, monkeypatch):
    assert tool.check_code_dir(env).status == "warn"
    (env.code_dir / "app" / ".git").mkdir(parents=True)
    assert "1 repositories" in tool.check_code_dir(env).text
    env.home = Path("/mnt/c/Users/demo")
    assert tool.check_code_dir(env).status == "fail"


def test_a_crashing_check_does_not_hide_the_others(tool, env):
    def crash(_):
        raise RuntimeError("boom")

    good = tool.Check("good", "G", "Good", lambda _: tool.Result("ok", "fine"))
    results = tool.run_checks(env, (tool.Check("bad", "G", "Bad", crash), good))
    assert results["bad"].status == "warn"
    assert "RuntimeError" in results["bad"].text
    assert results["good"].status == "ok"


def test_commands_get_a_closed_stdin(tool):
    code = "import sys; print(repr(sys.stdin.read()))"
    assert tool.Env().run(sys.executable, "-c", code).out == "''"


def test_command_line():
    def run(*args):
        return subprocess.run(
            [sys.executable, str(TOOL), *args],
            capture_output=True,
            text=True,
            timeout=30,
        )

    listed = run("list")
    assert listed.returncode == 0
    assert listed.stdout.startswith("wsl2 ")
    assert run().returncode == 2
    unknown = run("doctor", "--skip", "nope")
    assert unknown.returncode == 2
    assert "unknown check: nope" in unknown.stderr


# --- a whole machine --------------------------------------------------------

SYSTEM_UNITS = "systemctl --failed --no-legend --plain"
USER_UNITS = "systemctl --user --failed --no-legend --plain"
CLOCK = "timedatectl show -p NTPSynchronized --value"
DOCKER_INFO = "docker info --format {{.OperatingSystem}}"
LINGER = "loginctl show-user demo -p Linger --value"
SERVICE_PID = "systemctl --user show -p MainPID --value t3code"
SERVICE_ENABLED = "systemctl --user is-enabled t3code"
SERVICE_ACTIVE = "systemctl --user is-active t3code"
APT_TIMER = "systemctl is-enabled apt-daily-upgrade.timer"
APT_ON = 'APT::Periodic::Unattended-Upgrade "1";\n'
APT_ORIGINS = """Unattended-Upgrade::Allowed-Origins:: "Docker:${distro_codename}";
Unattended-Upgrade::Allowed-Origins:: "gh:stable";
"""
GIB = 1024**3
KIB_PER_GIB = 1024**2


def meminfo(gb, swap=0):
    return f"MemTotal: {int(gb * KIB_PER_GIB)} kB\nSwapTotal: {swap * KIB_PER_GIB} kB\n"


def set_threads(tool, monkeypatch, count):
    # Only pid 0 means this process.
    monkeypatch.setattr(
        tool.os,
        "sched_getaffinity",
        lambda pid: {0: set(range(count))}[pid],
        raising=False,
    )


def set_free_disk(tool, env, monkeypatch, free):
    def usage(path):
        assert path == str(env.home)
        return SimpleNamespace(free=free)

    monkeypatch.setattr(tool.shutil, "disk_usage", usage)


@pytest.fixture
def machine(tool, env, tmp_path, monkeypatch):
    """A machine that follows the layout in every point."""
    env.windows = {**GOOD_WINDOWS, "docker_desktop": False, "reboot_pending": False}
    names = (*tool.REQUIRED_TOOLS, *tool.USEFUL_TOOLS, *tool.AGENTS)
    env.paths = {name: f"/usr/bin/{name}" for name in names}
    env.paths["t3"] = "/usr/bin/t3"
    env.paths["unattended-upgrade"] = "/usr/bin/unattended-upgrade"
    github(env, tmp_path, "credential.helper !/usr/bin/gh auth git-credential")
    env.answers.update(
        {
            SYSTEM_UNITS: (0, ""),
            USER_UNITS: (0, ""),
            CLOCK: (0, "yes"),
            LINGER: (0, "yes"),
            DOCKER_INFO: (0, "Ubuntu 26.04 LTS"),
            SERVICE_PID: (0, "42"),
            SERVICE_ENABLED: (0, "enabled"),
            SERVICE_ACTIVE: (0, "active"),
            APT_TIMER: (0, "enabled"),
            "sudo -k -n true": (0, ""),
            "git config --global user.name": (0, "Demo"),
            "git config --global user.email": (0, "demo@example.com"),
            "claude auth status": (0, '{"loggedIn": true}'),
            "codex login status": (0, "Logged in"),
            "systemctl is-enabled docker": (0, "enabled"),
            "docker compose version": (0, "Docker Compose version v5"),
            "t3 status --json": (0, '{"connect": {"enabled": true}}'),
            "apt-config dump": (0, APT_ON + APT_ORIGINS),
            f"curl -fsS -m 15 {tool.WSL_RELEASE_API}": (0, '{"tag_name": "3.0.5"}'),
        }
    )
    env.put("/proc/sys/kernel/osrelease", "6.18.0-microsoft-standard-WSL2\n")
    env.put("/proc/meminfo", meminfo(26, swap=16))
    env.put(
        "/proc/42/environ",
        f"HOME={env.home}\0PATH=/usr/bin:{env.home}/.local/bin"
        ":/mnt/c/Windows/System32/WindowsPowerShell/v1.0/\0",
    )
    env.put("/etc/os-release", 'NAME="Ubuntu"\nID=ubuntu\nVERSION_ID="26.04"\n')
    env.put("/etc/wsl.conf", "[boot]\nsystemd=true\n\n[user]\ndefault=demo\n")
    env.put("/usr/share/distro-info/ubuntu.csv", RELEASES)
    env.put("/etc/apt/sources.list.d/docker.sources", "")
    env.put("/etc/apt/sources.list.d/github-cli.list", "")
    (env.root / "run/systemd/system").mkdir(parents=True)
    env.code_dir.mkdir()
    set_threads(tool, monkeypatch, 8)
    set_free_disk(tool, env, monkeypatch, 200 * GIB)
    return env


def answer(command, code, out=""):
    return lambda env: env.answers.update({command: (code, out)})


def windows(**facts):
    return lambda env: env.windows.update(facts)


def without(name):
    return lambda env: env.paths.pop(name)


def file(path, text):
    return lambda env: env.put(path, text)


def judge(tool, env, name):
    return next(c for c in tool.CHECKS if c.id == name).run(env)


@pytest.mark.parametrize("server", [False, True])
def test_a_good_machine_passes_every_check(tool, machine, server):
    machine.server = server
    machine.online = True
    results = tool.run_checks(machine, tool.CHECKS)
    assert list(results) == [c.id for c in tool.CHECKS]
    assert {k: r for k, r in results.items() if r.status != "ok"} == {}


def test_an_empty_machine_is_never_called_fine(tool, env, monkeypatch):
    """No program, no file and no answer from Windows."""
    env.windows = None
    env.online = True
    set_threads(tool, monkeypatch, 8)
    set_free_disk(tool, env, monkeypatch, 0)
    checks = tuple(c for c in tool.CHECKS if c.id not in ("user", "git-identity"))
    results = tool.run_checks(env, checks)
    assert {name: result.status for name, result in results.items()} == {
        "wsl2": "fail",
        "release": "skip",
        "systemd": "fail",
        "sudo": "warn",
        "clock": "skip",
        "memory": "skip",
        "cpu": "skip",
        "disk": "warn",
        "code-dir": "warn",
        "tools": "fail",
        "extra-tools": "warn",
        "github": "fail",
        "agents": "fail",
        "docker": "warn",
        "boot": "skip",
        "keep-running": "skip",
        "linger": "warn",
        "remote": "warn",
        "service-path": "skip",
        "sleep": "skip",
        "packages": "warn",
        "restart": "ok",
        "wsl-version": "skip",
        "active-hours": "skip",
    }
    assert "Windows could not be asked" in results["restart"].text
    assert not [r for r in results.values() if "the check itself failed" in r.text]


@pytest.mark.parametrize(
    ("name", "breaks", "status", "text"),
    [
        ("systemd", answer(SYSTEM_UNITS, 0, "a.service loaded failed failed A"), "warn", "failed units: a.service"),
        ("systemd", answer(USER_UNITS, 0, "b.service loaded failed failed B"), "warn", "failed units: b.service"),
        ("user", file("/etc/wsl.conf", "[user]\ndefault=root\n"), "fail", "root the default user"),
        ("clock", answer(CLOCK, 0, "no"), "warn", "not synchronized"),
        ("clock", answer(CLOCK, 1, "yes"), "skip", "not available"),
        ("extra-tools", without("jq"), "warn", "missing jq"),
        ("git-identity", answer("git config --global user.name", 1), "fail", "not set: user.name"),
        ("git-identity", answer("git config --global user.email", 1), "fail", "not set: user.email"),
        ("github", without("gh"), "fail", "not installed"),
        ("github", answer("gh auth status", 1), "fail", "not signed in"),
        ("agents", answer("codex login status", 1, "Not logged in"), "fail", "not signed in: codex"),
        ("agents", answer("claude auth status", 1, "error"), "fail", "not signed in: claude"),
        ("docker", answer(DOCKER_INFO, 1, "permission denied"), "fail", "can't reach the engine"),
        ("docker", answer("docker compose version", 1), "warn", "Compose plugin is missing"),
        ("remote", answer("t3 status --json", 0, "starting"), "warn", "could not be read"),
        ("remote", answer("t3 status --json", 0, "[]"), "warn", "could not be read"),
        ("service-path", answer(SERVICE_PID, 0, "0"), "skip", "no T3 Code service"),
        ("sleep", windows(sleep_ac=None), "skip", "could not be read"),
        ("packages", without("unattended-upgrade"), "warn", "not installed"),
        ("packages", answer("apt-config dump", 0, APT_ORIGINS), "warn", "updates are off"),
        ("packages", answer("apt-config dump", 0, APT_ON.replace("1", "0") + APT_ORIGINS), "warn", "updates are off"),
        ("packages", answer("apt-config dump", 0, APT_ON.replace("1", "") + APT_ORIGINS), "warn", "updates are off"),
        ("packages", answer(APT_TIMER, 1, "disabled"), "warn", "timer is off"),
        ("packages", answer("apt-config dump", 0, APT_ON), "warn", "not for Docker, GitHub CLI"),
        ("restart", file("/run/reboot-required", ""), "warn", "Ubuntu wants a restart"),
        ("restart", windows(reboot_pending=True), "warn", "Windows has an update waiting"),
    ],
)  # fmt: skip
@pytest.mark.parametrize("server", [False, True])
def test_one_fault_is_noticed(tool, machine, name, breaks, status, text, server):
    machine.server = server
    breaks(machine)
    result = judge(tool, machine, name)
    assert result.status == status
    assert text in result.text


@pytest.mark.parametrize(
    ("name", "breaks", "text"),
    [
        ("github", answer(r"git config --global --get-regexp ^credential\..*helper$", 0, "credential.helper /mnt/c/tools/helper"), "stored in Windows"),
        ("docker", answer(DOCKER_INFO, 0, "Docker Desktop"), "Docker Desktop"),
        ("boot", windows(tasks=[]), "nothing starts WSL"),
        ("boot", windows(tasks=[{"boot": False, "logon": "Interactive"}]), "only after a Windows sign-in"),
        ("keep-running", windows(wslconfig=""), "may stop when idle"),
        ("keep-running", windows(wslconfig="[wsl2]\nvmIdleTimeout=-1\n[general]\ninstanceIdleTimeout=15000\n"), "may stop when idle"),
        ("linger", answer(LINGER, 0, "no"), "wait for a login"),
        ("remote", without("t3"), "no T3 Code service or SSH server"),
        ("remote", answer("t3 status --json", 0, "{}"), "T3 Connect is off"),
        ("remote", answer("t3 status --json", 0, '{"connect": {"enabled": true, "revoked": true}}'), "T3 Connect is off"),
        ("remote", answer(SERVICE_ENABLED, 1, "disabled"), "not running as a service"),
        ("remote", answer(SERVICE_ACTIVE, 3, "failed"), "not running as a service"),
        ("sleep", windows(sleep_ac=1800), "the PC sleeps"),
        ("sleep", windows(hibernate_ac=3600), "the PC hibernates"),
        ("sleep", windows(sleep_ac=1800, lid_ac=1), "the PC sleeps, reacts to closing the lid"),
    ],
)  # fmt: skip
@pytest.mark.parametrize(("server", "status"), [(False, "warn"), (True, "fail")])
def test_what_only_a_server_needs(tool, machine, name, breaks, text, server, status):
    machine.server = server
    breaks(machine)
    result = judge(tool, machine, name)
    assert result.status == status
    assert text in result.text


# --- single checks ----------------------------------------------------------


def test_release_needs_ubuntu_and_its_release_list(tool, machine):
    (machine.root / "usr/share/distro-info/ubuntu.csv").unlink()
    result = tool.check_release(machine)
    assert result.status == "skip"
    assert "distro-info-data is not installed" in result.text
    machine.put("/etc/os-release", 'ID=debian\nVERSION_ID="13"\n')
    assert tool.check_release(machine) == ("skip", "not Ubuntu (debian)")


@pytest.mark.parametrize(
    ("version", "today", "status", "text"),
    [
        # A new LTS is recommended about three months after its release.
        ("24.04", date(2026, 7, 15), "ok", "24.04 LTS"),
        ("24.04", date(2026, 8, 10), "warn", "current LTS is 26.04"),
        ("24.04", date(2029, 5, 31), "warn", "current LTS is 26.04"),
        ("24.04", date(2029, 6, 1), "fail", "no longer gets"),
    ],
)
def test_release_dates(tool, machine, version, today, status, text):
    machine.put("/etc/os-release", f'ID=ubuntu\nVERSION_ID="{version}"\n')
    machine.today = today
    result = tool.check_release(machine)
    assert result.status == status
    assert text in result.text


@pytest.mark.parametrize("planned", ["28.04 LTS,Demo,demo,,,", "28.04 LTS,Demo,demo"])
def test_an_lts_without_a_release_date_is_not_recommended(tool, machine, planned):
    machine.put("/usr/share/distro-info/ubuntu.csv", RELEASES + planned + "\n")
    assert tool.check_release(machine) == ("ok", "Ubuntu 26.04 LTS")


@pytest.mark.parametrize("silent", [SYSTEM_UNITS, USER_UNITS])
def test_failed_units_count_when_the_other_manager_is_silent(tool, machine, silent):
    for command in (SYSTEM_UNITS, USER_UNITS):
        machine.answers[command] = (0, "z.service loaded failed\na.service loaded")
    machine.answers[silent] = (1, "Failed to connect to bus")
    result = tool.check_systemd(machine)
    assert result == ("warn", "failed units: a.service, z.service")


def test_root_is_no_user_to_work_as(tool, machine):
    machine.uid = 0
    result = tool.check_user(machine)
    assert result.status == "fail"
    assert "running as root" in result.text


@pytest.mark.parametrize(
    ("gb", "total", "status", "text"),
    [
        (26, 32, "ok", "26 GB, swap 16 GB, of 32 GB in the PC"),
        # The documented range: 50 to 85 percent, and 4 GB for Windows.
        (85, 100, "ok", "85 GB"),
        (86, 100, "warn", "Windows is left with too little"),
        (4, 8, "ok", "4 GB"),
        (12.01, 16, "warn", "Windows is left with too little"),
        (7, 16, "warn", "raise memory="),
    ],
)
def test_memory_split(tool, machine, gb, total, status, text):
    machine.put("/proc/meminfo", meminfo(gb, swap=16))
    machine.windows["memory"] = total * GIB
    result = tool.check_memory(machine)
    assert result.status == status
    assert text in result.text


@pytest.mark.parametrize(
    ("threads", "host", "status", "text"),
    [
        (8, 8, "ok", "all 8 threads"),
        (4, 8, "warn", "4 of 8 threads"),
        (4, None, "skip", "4 threads"),
    ],
)
def test_cpu(tool, machine, monkeypatch, threads, host, status, text):
    set_threads(tool, monkeypatch, threads)
    machine.windows["processors"] = host
    result = tool.check_cpu(machine)
    assert result.status == status
    assert text in result.text


def test_cpu_is_skipped_where_python_cannot_count_threads(tool, machine, monkeypatch):
    monkeypatch.delattr(tool.os, "sched_getaffinity", raising=False)
    result = tool.check_cpu(machine)
    assert result.status == "skip"
    assert "unknown threads" in result.text


@pytest.mark.parametrize(
    ("free", "status", "text"),
    [
        (20 * GIB, "ok", "20 GB free"),
        (20 * GIB - 1, "warn", "20 GB free"),
        (3 * GIB, "warn", "3 GB free"),
    ],
)
def test_disk(tool, machine, monkeypatch, free, status, text):
    set_free_disk(tool, machine, monkeypatch, free)
    result = tool.check_disk(machine)
    assert result.status == status
    assert text in result.text


def test_a_code_folder_linked_to_the_windows_drive_fails(tool, machine, tmp_path):
    drives = tmp_path.resolve() / "drives"
    machine.put("/etc/wsl.conf", f"[automount]\nroot={drives}/\n")
    machine.code_dir.rmdir()
    machine.code_dir.symlink_to(drives / "c/code")
    result = tool.check_code_dir(machine)
    assert result.status == "fail"
    assert "on the Windows drive" in result.text


def test_every_signed_out_agent_is_named(tool, machine):
    machine.answers["claude auth status"] = (0, '{"loggedIn": false}')
    machine.answers["codex login status"] = (1, "Not logged in")
    assert tool.check_agents(machine) == ("fail", "not signed in: claude, codex")
    for name in ("claude", "codex"):
        del machine.paths[name]
    assert tool.check_agents(machine) == ("ok", "copilot, pi")


@pytest.mark.parametrize("unit", ["ssh.socket", "ssh"])
def test_an_ssh_server_is_remote_access(tool, machine, unit):
    del machine.paths["t3"]
    machine.server = True
    machine.answers[f"systemctl is-active {unit}"] = (0, "active")
    assert tool.check_remote(machine) == ("ok", "SSH server runs")


@pytest.mark.parametrize(
    ("folders", "present", "absent"),
    [
        (("{home}/.local/bin",), "Windows PowerShell", "~/.local/bin"),
        (
            ("/usr/bin", "/mnt/c/Windows/System32/WindowsPowerShell/v1.0"),
            "~/.local/bin",
            "Windows PowerShell",
        ),
    ],
)
def test_service_path_names_what_is_missing(tool, machine, folders, present, absent):
    path = ":".join(folders).format(home=machine.home)
    machine.put("/proc/42/environ", f"A=1\0PATH={path}\0")
    result = tool.check_service_path(machine)
    assert result.status == "warn"
    assert present in result.text
    assert absent not in result.text


@pytest.mark.parametrize(
    ("origins", "status"),
    [
        ('Origins-Pattern:: "origin=Docker,archive=${distro_codename}"', "ok"),
        ('Origins-Pattern:: "o=Docker"', "ok"),
        ('Allowed-Origins:: "Dockerish:stable"', "warn"),
        ('Allowed-Origins:: "gh:stable"', "warn"),
    ],
)
def test_ways_to_allow_an_added_source(tool, machine, origins, status):
    (machine.root / "etc/apt/sources.list.d/github-cli.list").unlink()
    machine.answers["apt-config dump"] = (0, f"{APT_ON}Unattended-Upgrade::{origins};")
    assert tool.check_package_updates(machine).status == status


@pytest.mark.parametrize(
    ("have", "latest", "status"),
    [
        ("3.0.0.0", "3.0.1", "warn"),
        ("3.0.1", "3.0.1.0", "ok"),
        ("3.0.5.0", "v3.1.0", "warn"),
        ("3.0.5.0", None, "skip"),
    ],
)
def test_wsl_versions_of_different_length(tool, machine, have, latest, status):
    machine.online = True
    machine.windows["wsl_version"] = have
    reply = {"tag_name": latest} if latest else {"message": "rate limit"}
    machine.answers[f"curl -fsS -m 15 {tool.WSL_RELEASE_API}"] = (0, json.dumps(reply))
    result = tool.check_wsl_version(machine)
    assert result.status == status
    assert result.text.startswith(have)


def test_the_latest_wsl_is_looked_up_only_on_request(tool, machine):
    result = tool.check_wsl_version(machine)
    assert result.status == "skip"
    assert "--online" in result.text


def test_active_hours(tool, machine):
    machine.windows.update(active_start=8, active_end=2)
    expected = ("ok", "update restarts only between 02:00 and 08:00")
    assert tool.check_active_hours(machine) == expected
    # Midnight is an hour like any other.
    machine.windows["active_end"] = 0
    assert tool.check_active_hours(machine).status == "ok"
    for key in ("active_start", "active_end"):
        machine.windows = {**GOOD_WINDOWS, key: None}
        assert tool.check_active_hours(machine) == ("skip", "active hours are not set")


# --- reading the machine ----------------------------------------------------


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("[user]\ndefault=demo\n", "demo"),
        ("\ufeff[USER]\r\n Default = demo \r\n", "demo"),
        ("default=a\n[boot]\ndefault=b\n[user]\ndefault=demo\n", "demo"),
        ("[user]\n#default=a\n;default=b\n=\ndefault=demo\n", "demo"),
        ("[user]\nother=a=b\nlist=[x]\ndefault=demo\n", "demo"),
        ("[user]\ndefault=a=b\n", "a=b"),
        ("[user]\n# default=demo\n[boot]\ndefault=demo\n", None),
        ("", None),
    ],
)
def test_ini_value(tool, text, value):
    assert tool.ini_value(text, "user", "default") == value


def test_commands_report_what_happened(tool, tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    env = tool.Env()
    code = "import sys; print('out', flush=True); print('err', file=sys.stderr); sys.exit(3)"
    assert env.run(sys.executable, "-c", code) == (3, "out\nerr")
    code = r"import sys; sys.stdout.buffer.write(b'\xff ok\n')"
    assert env.run(sys.executable, "-c", code) == (0, "\ufffd ok")
    assert env.run("no-such-demo-program") == (127, "FileNotFoundError")
    code = "import time; time.sleep(30)"
    assert env.run(sys.executable, "-c", code, timeout=0) == (127, "TimeoutExpired")


def test_files_and_programs_are_looked_up(tool, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", str(tmp_path))
    env = tool.Env(root=tmp_path)
    assert env.code_dir == tmp_path / "code"
    assert env.which("demo") is None
    assert env.exists("/demo") is False
    assert env.read("/demo") == ""
    program = tmp_path / "demo"
    program.write_bytes(b"caf\xe9")
    program.chmod(0o755)
    assert env.which("demo") == str(program)
    assert env.exists("/demo") is True
    assert env.read("/demo") == "caf\ufffd"


@pytest.fixture
def powershell(tool, machine, tmp_path):
    """Windows drives mounted in a folder of the test, and what PowerShell says."""
    drives = tmp_path / "drives"
    program = drives / "c" / tool.POWERSHELL
    program.parent.mkdir(parents=True)
    program.touch()
    machine.put("/etc/wsl.conf", f"[automount]\nroot = {drives}/\n")
    machine.windows = None

    def says(code, out):
        script = base64.b64encode(tool.WINDOWS_PROBE.encode("utf-16-le")).decode()
        command = f"{program} -NoProfile -EncodedCommand {script}"
        machine.answers[command] = (code, out)

    says(0, json.dumps(GOOD_WINDOWS))
    return says


@pytest.mark.parametrize(
    ("out", "facts"),
    [
        ('{"memory": 1}', {"memory": 1}),
        ('a warning\n{"memory": 1}', {"memory": 1}),
        ('{"memory": ', None),
        ("access denied", None),
        ("", None),
    ],
)
def test_windows_answers(tool, machine, powershell, out, facts):
    powershell(0, out)
    assert tool.read_windows(machine) == facts


def test_no_windows_drive_means_no_windows_facts(tool, machine, tmp_path):
    machine.put("/etc/wsl.conf", f"[automount]\nroot={tmp_path}/nowhere/\n")
    assert tool.read_windows(machine) is None


def test_windows_drives_are_under_mnt_by_default(tool, machine, monkeypatch):
    asked = []
    monkeypatch.setattr(tool.Path, "exists", lambda path: asked.append(str(path)))
    assert tool.read_windows(machine) is None
    assert asked == [f"/mnt/c/{tool.POWERSHELL}"]


# --- the command ------------------------------------------------------------


@pytest.fixture
def doctor(tool, machine, powershell, monkeypatch, capsys):
    """Run the command on the good machine: exit code, output, errors."""

    def make(code_dir=None):
        machine.code_dir = code_dir or machine.code_dir
        machine.windows = None
        return machine

    monkeypatch.setattr(tool, "Env", make)

    def run(*args):
        code = tool.main(["doctor", *args])
        return (code, *capsys.readouterr())

    return run


def test_doctor_json(tool, doctor):
    code, out, _ = doctor("--json", "--online", "--server")
    rows = json.loads(out)["checks"]
    assert code == 0
    assert [r["id"] for r in rows] == [c.id for c in tool.CHECKS]
    assert {r["status"] for r in rows} == {"ok"}
    assert rows[0] == {
        "id": "wsl2",
        "group": "System",
        "title": "WSL version",
        "status": "ok",
        "detail": "WSL 2",
    }


def test_doctor_text(machine, doctor):
    machine.answers["sudo -k -n true"] = (1, "")
    machine.answers["gh auth status"] = (1, "")
    chosen = ("github", "wsl2", "sudo", "wsl-version")
    code, out, _ = doctor(*(word for name in chosen for word in ("--only", name)))
    assert code == 1
    assert [" ".join(line.split()) for line in out.splitlines() if line] == [
        "System",
        "ok WSL version WSL 2 [wsl2]",
        "warn sudo asks for a password, so unattended tasks can't install [sudo]",
        "Development",
        "fail GitHub gh is not signed in [github]",
        "Updates",
        "skip WSL itself 3.0.5.0; add --online to compare with the latest [wsl-version]",
        "wsl-setup: 1 ok, 1 warn, 1 fail, 1 skip",
        "Fixes are listed by [id] in the skill's references/setup.md.",
    ]


def test_doctor_names_fixes_only_when_there_is_something_to_fix(machine, doctor):
    code, out, _ = doctor("--only", "sudo", "--only", "wsl-version")
    assert code == 0
    assert "Fixes" not in out
    machine.answers["sudo -k -n true"] = (1, "")
    code, out, _ = doctor("--only", "sudo")
    assert code == 0
    assert "Fixes" in out


def test_server_turns_a_warning_into_a_failure(machine, doctor):
    machine.answers[LINGER] = (0, "no")
    assert doctor("--only", "linger")[0] == 0
    assert doctor("--only", "linger", "--server")[0] == 1


def test_skipped_checks_do_not_count(tool, machine, doctor):
    machine.answers["gh auth status"] = (1, "")
    assert doctor()[0] == 1
    code, out, _ = doctor("--skip", "github", "--json")
    assert code == 0
    ids = [r["id"] for r in json.loads(out)["checks"]]
    assert ids == [c.id for c in tool.CHECKS if c.id != "github"]
    _, out, _ = doctor("--json", "--only", "sudo", "--only", "user", "--skip", "user")
    assert [r["id"] for r in json.loads(out)["checks"]] == ["sudo"]


def test_no_windows_leaves_windows_alone(doctor):
    assert "starts with Windows" in doctor("--only", "boot")[1]
    code, out, _ = doctor("--only", "boot", "--no-windows")
    assert code == 0
    assert "Windows could not be asked" in out


def test_code_dir_can_be_named(machine, doctor, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "projects" / "app" / ".git").mkdir(parents=True)
    assert "0 repositories" in doctor("--only", "code-dir")[1]
    assert (
        "1 repositories" in doctor("--only", "code-dir", "--code-dir", "~/projects")[1]
    )


def test_doctor_stops_outside_wsl_2(machine, doctor):
    machine.put("/proc/sys/kernel/osrelease", "6.8.0-generic")
    code, out, err = doctor("--only", "sudo")
    assert code == 1
    assert out == ""
    assert "this is not WSL" in err


def test_list_names_every_check(tool, capsys):
    assert tool.main(["list"]) == 0
    listed = [line.split()[0] for line in capsys.readouterr().out.splitlines()]
    assert listed == [c.id for c in tool.CHECKS]


# Bad answers that once counted as good


@pytest.mark.parametrize(
    ("first", "second", "status", "text"),
    [
        ((127, "FileNotFoundError"), (127, "FileNotFoundError"), "fail", "missing"),
        ((128, "fatal: bad config line 1"), (0, "a@example.com"), "fail", "can't read"),
        ((1, ""), (0, "a@example.com"), "fail", "not set: user.name"),
        ((0, "A"), (0, ""), "fail", "not set: user.email"),
        ((0, "A"), (0, "a@example.com"), "ok", "are set"),
    ],
)
def test_git_errors_are_no_identity(tool, machine, first, second, status, text):
    machine.answers["git config --global user.name"] = first
    machine.answers["git config --global user.email"] = second
    result = tool.check_git_identity(machine)
    assert result.status == status
    assert text in result.text


def test_silent_service_managers_are_not_fine(tool, machine):
    machine.answers["systemctl --failed --no-legend --plain"] = (1, "no bus")
    text = "the state of system services could not be read"
    assert tool.check_systemd(machine) == ("warn", text)


@pytest.mark.parametrize(
    ("name", "conf", "status"),
    [
        ("docker.list", 'Allowed-Origins:: "Docker:x"', "ok"),
        ("docker.list", 'Origins-Pattern:: "origin=Docker"', "ok"),
        ("docker.list", 'Package-Blacklist:: "docker-ce"', "warn"),
        ("docker.list.save", 'Mail "x"', "ok"),
    ],
)
def test_only_allowed_origins_of_active_sources_count(
    tool, machine, name, conf, status
):
    folder = machine.root / "etc/apt/sources.list.d"
    for old in folder.iterdir():
        old.unlink()
    (folder / name).touch()
    on = 'APT::Periodic::Unattended-Upgrade "1";\n'
    dump = f"{on}Unattended-Upgrade::{conf};\n"
    machine.answers["apt-config dump"] = (0, dump)
    assert tool.check_package_updates(machine).status == status
    machine.answers["apt-config dump"] = (0, 'APT::Periodic::Enable "0";\n' + dump)
    text = "automatic package updates are off"
    assert tool.check_package_updates(machine) == ("warn", text)


def test_windows_copies_are_seen_under_another_mount_root(tool, machine):
    machine.put("/etc/wsl.conf", "[automount]\nroot = /win\n")
    machine.paths["git"] = "/win/c/tools/git.exe"
    assert "Windows copy used for git" in tool.check_required_tools(machine).text
    machine.paths["git"] = "/mnt/c/tools/git"
    assert tool.check_required_tools(machine).status == "ok"


def test_a_failed_check_names_no_path(tool, env):
    def broken(_):
        raise PermissionError(13, "Permission denied", "/home/someone/code")

    checks = (tool.Check("x", "X", "X", broken),)
    text = "the check itself failed: PermissionError"
    assert tool.run_checks(env, checks) == {"x": ("warn", text)}


def test_unknown_memory_is_not_too_little(tool, machine):
    machine.put("/proc/meminfo", "")
    assert tool.check_memory(machine).status == "skip"
