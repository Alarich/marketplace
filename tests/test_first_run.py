import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PLUGINS = (
    "aiusage",
    "session-archive",
    "session-analyzer",
    "topic-time",
    "github-report",
    "gitlab-report",
    "t3-watchdog",
)


@pytest.mark.parametrize("home_style", ["default", "override", "xdg"])
def test_standalone_plugins_work_before_init(tmp_path, home_style):
    home = tmp_path / "home"
    home.mkdir()
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "python3").symlink_to(sys.executable)
    for plugin, executable in (("github-report", "gh"), ("gitlab-report", "glab")):
        shutil.copy2(
            ROOT / "tests" / "fixtures" / plugin / f"fake-{executable}",
            tools / executable,
        )
    for command in ("ssh", "aws", "curl", "wget", "jira"):
        stub = tools / command
        stub.write_text("#!/bin/sh\necho 'unexpected external command' >&2\nexit 99\n")
        stub.chmod(0o755)
    (tools / "sitecustomize.py").write_text(
        "import socket\n"
        "socket.gethostname = lambda: 'example-host'\n"
        "def blocked(*args, **kwargs):\n"
        "    raise AssertionError('unexpected network access')\n"
        "socket.socket.connect = socket.socket.connect_ex = socket.getaddrinfo = blocked\n"
    )
    env = {
        "HOME": str(home),
        "PATH": os.pathsep.join((str(tools), os.defpath)),
        "PYTHONPATH": str(tools),
        "PYTHONDONTWRITEBYTECODE": "1",
        "TZ": "UTC",
        "GITHUB_REPORT_TODAY": "2026-03-04",
        "GITLAB_REPORT_TODAY": "2026-03-04",
    }
    config_home, data_home = tmp_path / "config", tmp_path / "data"
    if home_style == "override":
        env.update(
            AI_DEV_TOOLS_CONFIG_HOME=str(config_home),
            AI_DEV_TOOLS_DATA_HOME=str(data_home),
        )
    elif home_style == "xdg":
        env.update(XDG_CONFIG_HOME=str(config_home), XDG_DATA_HOME=str(data_home))
        config_home /= "ai-dev-tools"
        data_home /= "ai-dev-tools"
    else:
        config_home = home / ".config" / "ai-dev-tools"
        data_home = home / ".local" / "share" / "ai-dev-tools"

    install = tmp_path / "installed"
    install.mkdir()
    for plugin in PLUGINS:
        shutil.copytree(
            ROOT / plugin,
            install / plugin,
            ignore=shutil.ignore_patterns(
                "data", "private", "logs", "__pycache__", "*.pyc"
            ),
        )

    def run(plugin, *args):
        result = subprocess.run(
            [str(install / plugin / "bin" / plugin), *args],
            cwd=tmp_path,
            env=env,
            text=True,
            capture_output=True,
            timeout=30,
        )
        assert result.returncode == 0, (plugin, args, result.stdout, result.stderr)
        return result.stdout

    today = datetime.now(timezone.utc).isoformat()
    source = home / ".claude" / "projects" / "example-project" / "example-session.jsonl"
    source.parent.mkdir(parents=True)
    records = [
        {
            "type": "user",
            "sessionId": "example-session",
            "timestamp": today,
            "message": {"content": "synthetic pricing example"},
        },
        {
            "type": "assistant",
            "sessionId": "example-session",
            "timestamp": today,
            "message": {
                "model": "claude-test",
                "content": [{"type": "text", "text": "example"}],
            },
        },
    ]
    source.write_text("".join(json.dumps(record) + "\n" for record in records))

    assert "no data yet" in run("aiusage", "report", "--no-sync")
    run("session-archive", "sync")
    assert list((data_home / "session-archive").rglob(source.name + ".gz"))
    run("session-analyzer", "sync")
    assert run("session-analyzer", "report").strip()
    assert run("topic-time", "report", "--keywords", "pricing").strip()
    assert run("github-report", "report").strip()
    assert run("gitlab-report", "report").strip()
    assert "no sweep data yet" in run("t3-watchdog", "report")

    sentinel = data_home / "aiusage" / ".doctor-write-test"
    sentinel.parent.mkdir(parents=True, exist_ok=True)
    sentinel.write_text("preserve")
    for plugin in PLUGINS:
        run(plugin, "paths")
        run(plugin, "doctor")
        assert sentinel.read_text() == "preserve"
    for plugin in PLUGINS:
        path = config_home / plugin / "config.json"
        assert not path.exists(), plugin
        run(plugin, "init")
        assert isinstance(json.loads(path.read_text()), dict)
