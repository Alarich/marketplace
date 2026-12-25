"""The quota script of delegate-work, with made-up readings and a stand-in for copilot."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
QUOTA = ROOT / "agent-defaults/skills/delegate-work/scripts/quota"
NOW = time.time()


def iso(moment: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(moment))


@pytest.fixture
def home(tmp_path):
    (tmp_path / "bin").mkdir()
    return tmp_path


def quota(home: Path, *args: str) -> dict[str, str]:
    """What the script prints for each subscription."""
    # Without the PATH of this machine, or a test could ask the real copilot.
    env = {
        **os.environ,
        "HOME": str(home),
        "DELEGATE_WORK_CACHE": str(home / "neon.json"),
        "PATH": f"{home / 'bin'}:/usr/bin:/bin",
    }
    result = subprocess.run(
        [shutil.which("python3") or "python3", str(QUOTA), *args],
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    lines = [line.split(maxsplit=1) for line in result.stdout.splitlines()]
    return {line[0]: line[1] for line in lines}


def write(path: Path, *rows: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(f"{json.dumps(row)}\n" for row in rows))


def copilot(home: Path, text: str, code: int = 0) -> None:
    program = home / "bin/copilot"
    program.write_text(f"#!/bin/sh\necho '{text}'\nexit {code}\n")
    program.chmod(0o755)


def codex_record(moment: float, used: int, resets: float) -> dict:
    limits = {"primary": {"used_percent": used, "resets_at": resets}}
    return {"timestamp": iso(moment), "payload": {"rate_limits": limits}}


def test_without_readings_everything_is_unknown(home):
    found = quota(home, "--no-probe")
    assert {name: text.split()[0] for name, text in found.items()} == {
        "claude": "unknown",
        "codex": "unknown",
        "neon": "unknown",
    }


@pytest.mark.parametrize(("used", "use"), [(89, "use"), (90, "skip")])
def test_more_than_ten_percent_must_be_left(home, used, use):
    usage = home / ".cache/ccstatusline/usage-a.json"
    reading = {"weeklyUsage": used, "sessionUsage": 5, "weeklyResetAt": iso(NOW + 9000)}
    write(usage, reading)
    log = home / ".codex/sessions/2026/01/02/log.jsonl"
    # The newest record counts, wherever it stands.
    new, old = (
        codex_record(NOW, used, NOW + 9000),
        codex_record(NOW - 99, 1, NOW + 9000),
    )
    write(log, new, old, {"rate_limits": "damaged"})
    found = quota(home, "--no-probe")
    for name in ("claude", "codex"):
        assert found[name].split()[:2] == [use, f"{100 - used}%"]


def test_a_limit_that_has_reset_is_free_again(home):
    reading = {"weeklyUsage": 99, "weeklyResetAt": iso(NOW - 60)}
    write(home / ".cache/ccstatusline/usage-a.json", reading)
    write(home / ".codex/sessions/2026/01/02/a.jsonl", codex_record(NOW, 99, NOW - 60))
    found = quota(home, "--no-probe")
    assert found["claude"].startswith("use      100% left")
    assert found["codex"].startswith("use      100% left")


def test_neon_is_asked_and_an_exhausted_answer_is_remembered(home):
    assert "not installed" in quota(home)["neon"]
    copilot(home, "READY")
    assert quota(home)["neon"].startswith("use")
    copilot(home, "something else", 1)
    assert "something else" in quota(home)["neon"]
    copilot(home, "429 quota. Resets in 2h30m", 1)
    assert quota(home)["neon"].startswith("skip")
    until = json.loads((home / "neon.json").read_text())["until"]
    assert until == pytest.approx(NOW + 9000, abs=120)
    copilot(home, "READY")
    assert "exhausted until" in quota(home)["neon"]


def test_one_damaged_reading_does_not_hide_the_others(home):
    write(home / ".cache/ccstatusline/usage-a.json", {})
    (home / ".cache/ccstatusline/usage-a.json").write_text("{")
    found = quota(home, "--no-probe")
    assert "unreadable" in found and "codex" in found and "neon" in found
