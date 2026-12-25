"""wsl-setup judges a machine from facts, so a fake Env stands in for one."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import subprocess
import sys
from datetime import date
from pathlib import Path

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
            code, out = self.answers.get(" ".join(argv), (1, ""))
            return tool.Run(code, out)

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
    assert "boom" in results["bad"].text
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
