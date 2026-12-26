"""The quota script of delegate-work, with made-up readings and a stand-in for copilot."""

from __future__ import annotations

import json
import os
import re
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


def quota(home: Path, *args: str, cache: Path | None = None) -> dict[str, str]:
    """What the script prints for each subscription."""
    # Without the PATH of this machine, or a test could ask the real copilot.
    env = {
        **os.environ,
        "HOME": str(home),
        "DELEGATE_WORK_CACHE": str(cache or home / "neon.json"),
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
    assert until == pytest.approx(time.time() + 9000, abs=120)
    copilot(home, "READY")
    assert "exhausted until" in quota(home)["neon"]


def test_one_damaged_reading_does_not_hide_the_others(home):
    write(home / ".cache/ccstatusline/usage-a.json", {})
    (home / ".cache/ccstatusline/usage-a.json").write_text("{")
    found = quota(home, "--no-probe")
    assert "unreadable" in found and "codex" in found and "neon" in found


DATE = r"\w+ \d\d \w+ \d\d:\d\d"


def test_when_a_limit_resets_and_how_old_the_reading_is(home):
    usage = home / ".cache/ccstatusline/usage-a.json"
    write(usage, {"weeklyUsage": 30, "weeklyResetAt": iso(NOW + 9000)})
    os.utime(usage, (time.time() - 310, time.time() - 310))
    log = home / ".codex/sessions/2026/01/02/a.jsonl"
    write(log, codex_record(NOW, 40, NOW + 9000))
    found = quota(home, "--no-probe")
    claude = rf"use +70% left +week resets {DATE}, read 5 min ago"
    assert re.fullmatch(claude, found["claude"])
    assert re.fullmatch(rf"use +60% left +resets {DATE}", found["codex"])


@pytest.mark.parametrize("reading", [{"weeklyUsage": 5}, {"weeklyResetAt": iso(NOW)}])
def test_a_reading_without_figures_is_unknown(home, reading):
    write(home / ".cache/ccstatusline/usage-a.json", reading)
    assert quota(home, "--no-probe")["claude"].startswith("unknown")


def test_codex_uses_the_newest_log_and_only_its_own_limit(home):
    folder = home / ".codex/sessions/2026/01/02"
    for number in range(30):
        log = folder / f"{number}.jsonl"
        used = 25 if number == 17 else 99
        write(log, codex_record(NOW - used, used, NOW + 9000))
        os.utime(log, (NOW - used, NOW - used))
    other = codex_record(NOW + 5, 98, NOW + 9000)
    other["payload"]["rate_limits"]["limit_id"] = "another"
    empty = codex_record(NOW + 5, 0, 0)
    empty["payload"]["rate_limits"]["primary"] = None
    with (folder / "17.jsonl").open("a") as log:
        log.write(f"{json.dumps(other)}\n{json.dumps(empty)}\n")
    assert quota(home, "--no-probe")["codex"].startswith("use      75% left")


@pytest.mark.parametrize(
    ("answer", "seconds", "note"),
    [
        ("Resets in 1h2m3s", 3723, ""),
        ("Resets in 2h", 7200, ""),
        ("Resets in 45s", 45, ""),
        ("try later", 1800, " (no reset time given)"),
    ],
)
def test_how_long_neon_stays_exhausted(home, answer, seconds, note):
    copilot(home, f"quota reached. {answer}", 1)
    before = time.time()
    # The folder for the reading may not exist yet.
    found = quota(home, cache=home / "new/folder/neon.json")["neon"]
    after = time.time()
    until = json.loads((home / "new/folder/neon.json").read_text())["until"]
    assert before + seconds <= until <= after + seconds
    assert re.fullmatch(
        rf"skip +0% left +exhausted until {DATE}{re.escape(note)}", found
    )


@pytest.mark.parametrize(("text", "code"), [("READY", 1), ("not now", 0)])
def test_neon_must_answer_as_asked(home, text, code):
    copilot(home, text, code)
    assert quota(home)["neon"].startswith("unknown")
    assert not (home / "neon.json").exists()


def test_without_copilot_neon_has_nothing_left(home):
    assert re.fullmatch(r"skip +0% left +copilot is not installed", quota(home)["neon"])
