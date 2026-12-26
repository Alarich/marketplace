from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TIMEOUT = ROOT / "devtools/lib/portable/timeout"


@pytest.mark.parametrize(
    ("code", "status"),
    [
        ("import sys; sys.exit(0)", 0),
        ("import sys; sys.exit(42)", 42),
        (
            "import os, signal; os.kill(os.getpid(), signal.SIGTERM)",
            128 + signal.SIGTERM,
        ),
    ],
)
def test_timeout_preserves_child_status(code, status):
    result = subprocess.run(
        [TIMEOUT, "10", sys.executable, "-c", code], timeout=5, check=False
    )
    assert result.returncode == status


def test_timeout_kills_command_and_descendants(tmp_path):
    started = tmp_path / "child-started"
    survived = tmp_path / "child-survived"
    child = (
        "import signal, sys, time; from pathlib import Path; "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "Path(sys.argv[1]).touch(); time.sleep(2); Path(sys.argv[2]).touch()"
    )
    parent = (
        "import subprocess, sys; "
        "subprocess.Popen([sys.executable, '-c', *sys.argv[1:]]).wait()"
    )
    result = subprocess.run(
        [TIMEOUT, "1", sys.executable, "-c", parent, child, started, survived],
        capture_output=True,
        timeout=5,
        check=False,
    )
    assert result.returncode == 124
    assert started.exists()
    # The descendant inherited the pipe. It must close when timeout exits.
    assert not survived.exists()


@pytest.mark.parametrize("signum", [signal.SIGHUP, signal.SIGINT, signal.SIGTERM])
def test_cancelling_timeout_kills_command_and_descendants(signum):
    child = (
        "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "print('ready', flush=True); time.sleep(30)"
    )
    parent = (
        "import subprocess, sys; "
        "subprocess.Popen([sys.executable, '-c', sys.argv[1]]).wait()"
    )
    with subprocess.Popen(
        [TIMEOUT, "20", sys.executable, "-c", parent, child],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ) as wrapper:
        assert wrapper.stdout.readline() == "ready\n"
        wrapper.send_signal(signum)
        # The descendant holds the pipes, so this returns only once it is gone.
        _, stderr = wrapper.communicate(timeout=5)
    assert wrapper.returncode == 128 + signum
    assert stderr == ""


def test_timeout_reports_command_not_found(tmp_path):
    result = subprocess.run(
        [TIMEOUT, "10", tmp_path / "missing"],
        capture_output=True,
        timeout=5,
        check=False,
    )
    assert result.returncode == 127


def test_plugin_suite_exposes_fallback_to_test_commands(tmp_path):
    tools = tmp_path / "bin"
    tools.mkdir()
    for name in ("bash", "cat", "dirname", "mktemp", "rm"):
        (tools / name).symlink_to(shutil.which(name))
    (tools / "python3").symlink_to(sys.executable)

    suite_runner = Path("devtools/validate.d/85-plugin-suites")
    marketplace = tmp_path / ".claude-plugin/marketplace.json"
    marketplace.parent.mkdir()
    marketplace.write_text('{"plugins": [{"name": "example", "source": "./example"}]}')
    (tmp_path / "example").mkdir()
    helpers = Path("devtools/lib")
    for path in (
        suite_runner,
        TIMEOUT.relative_to(ROOT),
        helpers / "plugin-folders.py",
        helpers / "plugin_checks.py",
    ):
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / path, target)
    suite = tmp_path / "tests" / "example" / "run.sh"
    suite.parent.mkdir(parents=True)
    suite.write_text(
        '[[ "$(command -v timeout)" == "$PWD/devtools/lib/portable/timeout" ]] && '
        ' timeout 3 bash -c "exit 0"\n',
        encoding="utf-8",
    )

    result = subprocess.run(
        [tmp_path / suite_runner],
        env={**os.environ, "PATH": str(tools), "VALIDATE_PLUGIN_FOLDER": "example"},
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)


def test_timeout_rejects_oversized_deadlines_before_starting(tmp_path):
    marker = tmp_path / "started"
    result = subprocess.run(
        [TIMEOUT, "9" * 400, sys.executable, "-c", f"open({str(marker)!r}, 'w')"],
        capture_output=True,
        timeout=5,
        check=False,
    )
    assert result.returncode == 125
    assert not marker.exists()


@pytest.mark.parametrize("limit", ["soon", "-1", "1.5", "", "10s"])
def test_timeout_refuses_a_deadline_that_is_no_number(tmp_path, limit):
    marker = tmp_path / "started"
    result = subprocess.run(
        [TIMEOUT, limit, "touch", marker], capture_output=True, timeout=5, check=False
    )
    assert result.returncode == 125
    assert not marker.exists()


def test_timeout_without_a_command_is_no_success():
    for args in ([], ["10"]):
        result = subprocess.run(
            [TIMEOUT, *args], capture_output=True, timeout=5, check=False
        )
        assert result.returncode == 125


def test_timeout_reports_a_command_that_cannot_start(tmp_path):
    plain = tmp_path / "plain"
    plain.write_text("exit 0\n")
    result = subprocess.run(
        [TIMEOUT, "010", plain], capture_output=True, timeout=5, check=False
    )
    assert result.returncode == 126


def test_timeout_zero_means_no_deadline():
    result = subprocess.run([TIMEOUT, "0", "sleep", "0.3"], timeout=5, check=False)
    assert result.returncode == 0
