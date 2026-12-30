"""Windows, ratios, calibration, exit codes and what sync does with lost files."""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import stat
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from synthetic_archive import HARNESSES, Archive
from test_session_analyzer_flow import (
    SESSION_ANALYZER,
    make_usage_table,
)

ZERO = dict.fromkeys(("reads", "edits", "edits_blind", "user_prompts", "frustrated", "hook_blocks", "tool_errors"), 0)  # fmt: skip


@pytest.fixture
def index(tmp_path):
    """An index of an empty archive, to fill with rows."""
    archive = Archive(tmp_path, "claude-code")
    (archive.root / "hosts").mkdir(parents=True)
    archive.sync()
    counters = archive.tool.PI_SUPPORTED_COUNTERS
    pi = ({"harness": "pi", "counter": name} for name in counters)
    insert(archive, "supported_counters", *pi)
    return archive


def insert(archive: Archive, table: str, *rows: dict) -> None:
    with contextlib.closing(sqlite3.connect(archive.data / "sessions.db")) as conn:
        for row in rows:
            marks = ", ".join("?" * len(row))
            conn.execute(
                f"INSERT INTO {table} ({', '.join(row)}) VALUES ({marks})",
                list(row.values()),
            )
        conn.commit()


def daily(day: str, calls: int, harness: str = "claude-code", **counts) -> dict:
    where = {"date": day, "project": "alpha", "host": "example", "harness": harness}
    return {**where, "tool_calls": calls, **ZERO, **counts}


def with_profile(archive: Archive, *rows: dict) -> tuple[dict, ...]:
    lib = archive.tool.profile_lib
    key = {"profile_hash": lib.profile_hash(lib.DEFAULT_PROFILE)}
    return tuple({**row, **key} for row in rows)


def day_lines(text: str) -> list[list[str]]:
    return [line.split() for line in text.splitlines() if line.startswith("Feb ")]


# --- report ---------------------------------------------------------------------

WINDOW = ("--days", "3", "--end-date", "2026-02-05")


def fill_report(archive: Archive) -> None:
    rows = (
        daily("2026-02-03", 40, reads=12, edits=5, edits_blind=1, user_prompts=8, frustrated=2, hook_blocks=2, tool_errors=3),
        # Pi contributes to the hook rate but has no blind edit counts.
        daily("2026-02-03", 60, "pi", project="misc", reads=3, edits=5, user_prompts=2, tool_errors=5),
        daily("2026-02-04", 10, reads=3),
        # Just outside the window.
        daily("2026-02-02", 999, reads=9),
        daily("2026-02-06", 999, reads=9),
    )  # fmt: skip
    insert(archive, "daily_metrics", *with_profile(archive, *rows))


def test_report_ratios(index, tmp_path, monkeypatch):
    fill_report(index)
    with contextlib.closing(sqlite3.connect(tmp_path / "usage.db")) as conn:
        make_usage_table(conn, [("2026-02-03", 1.25, 9), ("2026-02-02", 7, 9)])
        conn.commit()
    monkeypatch.setattr(index.tool, "AIUSAGE_DB", tmp_path / "usage.db")
    text = index.run("report", *WINDOW).out
    assert day_lines(text) == [
        "Feb 03 Tue 100 $1.25 1.5 20.0% 20.0% 2.0% 8.0%".split(),
        "Feb 04 Wed 10 — ∞ — — 0.0% 0.0%".split(),
        "Feb 05 Thu 0 — — — — — —".split(),
    ]
    places = text.split("By project (this window):\n")[1].splitlines()[1:3]
    assert [line.split() for line in places] == [
        "misc 60 0.6 —".split(),
        "alpha 50 3.0 20.0%".split(),
    ]


def test_report_of_one_project_and_of_each(index):
    fill_report(index)
    alone = index.run("report", *WINDOW, "--project", "alpha").out
    first = "Feb 03 Tue 40 — 2.4 20.0% 25.0% 5.0% 7.5%".split()
    assert day_lines(alone)[0] == first
    assert "By project" not in alone and "Commands (this window)" not in alone
    each = index.run("report", *WINDOW, "--by-project").out
    # The whole, then misc with more calls, then alpha.
    assert each.index("--- misc ---") < each.index("--- alpha ---")
    lines = day_lines(each)
    assert lines[3] == "Feb 03 Tue 60 — 0.6 — 0.0% 0.0% 8.3%".split()
    assert lines[6] == first
    assert len(lines) == 9


@pytest.mark.parametrize(
    ("volume", "expected"),
    [
        ("40", "1.5 20.0% 20.0% 2.0% 8.0%"),
        # Only the blind edit rate depends on the 40 Claude Code calls alone.
        ("41", "1.5 — 20.0% 2.0% 8.0%"),
        ("101", "— — — — —"),
    ],
)
def test_report_hides_ratios_of_few_calls(index, volume, expected):
    fill_report(index)
    text = index.run("report", *WINDOW, "--min-volume", volume).out
    assert day_lines(text)[0][5:] == expected.split()


@pytest.mark.parametrize(
    ("command", "first"),
    [
        ("report", "2026-02-24"),
        ("forensics", "2026-02-01"),
        ("commands", "2026-02-24"),
        ("failures", "2026-02-24"),
        ("rules", "2026-02-24"),
        ("context", "2026-02-24"),
        ("cache", "2026-02-24"),
    ],
)
def test_each_report_has_a_window_and_checks_its_options(index, command, first):
    done = index.run(command, "--end-date", "2026-03-02")
    assert done.code == 0
    # Seven days, or thirty for forensics, with the last one included.
    assert f" — {first} → 2026-03-02\n" in done.out
    assert ("Legend:" in done.out) == (command == "report")
    for wrong in (("--days", "0"), ("--end-date", "2026-2-3"), ("--days", "9999999")):
        assert index.run(command, *wrong).code == 2
    if command not in ("report", "forensics"):
        assert index.run(command, "--limit", "0").code == 2


def test_commands_compare_with_the_same_number_of_days_before(index):
    def runs(day: str, *seconds: float) -> dict:
        where = {"date": day, "host": "h", "harness": "pi", "folder": "app"}
        what = {"kind": "command", "name": "make x", "outcome": "ok", "reason": ""}
        return {**where, **what, "runs": len(seconds), "retries": 0, "seconds": json.dumps(seconds)}  # fmt: skip

    insert(
        index, "command_runs",
        runs("2026-02-05", 1, 2, 3), runs("2026-02-04", 4, 5),
        # The two days before, and one that is too old.
        runs("2026-02-03", 20, 21), runs("2026-02-02", 22, 23, 24),
        runs("2026-02-01", 90, 91, 92, 93, 94, 95, 96),
    )  # fmt: skip
    text = index.run("commands", "--days", "2", "--end-date", "2026-02-05").out
    row = next(line for line in text.splitlines() if line.startswith("  make x"))
    assert row.split()[2:] == ["15s", "5", "3.0s", "22s", "5.0s", "5.0s"]


def test_forensics_lists_more_commands_than_the_report(index):
    where = {"date": "2026-02-05", "host": "h", "harness": "pi", "folder": "app"}
    what = {"kind": "command", "outcome": "failed", "reason": "exit code 2"}
    counts = {"runs": 1, "retries": 0, "seconds": "[9]"}
    rows = ({**where, **what, **counts, "name": f"tool{n}"} for n in range(14))
    insert(index, "command_runs", *rows)
    for command, shown in (("report", 5), ("forensics", 12)):
        text = index.run(command, "--end-date", "2026-02-05").out
        assert text.count("  exit code 2 (100%)") == shown


def test_windows(index):
    tool = index.tool
    assert tool.window_dates(3, date(2026, 3, 1)) == ["2026-02-27", "2026-02-28", "2026-03-01"]  # fmt: skip
    assert tool.window_dates(1)[0] == date.today().isoformat()
    assert tool._dates_before(["2026-02-04", "2026-02-05"]) == ["2026-02-02", "2026-02-03"]  # fmt: skip
    assert tool._dates_before(["0001-01-02"]) == ["0001-01-01"] * 2
    assert tool._dates_before(["0001-01-01"]) == []


def test_report_names_harnesses_with_warnings(tmp_path):
    archive = Archive(tmp_path, "claude-code")
    prompt = {"type": "user", "timestamp": "2026-02-03T10:00:00Z", "message": {"content": "Go"}}  # fmt: skip
    archive.write("-work-alpha/a.jsonl", prompt)
    archive.sync()
    assert "Harness coverage" not in archive.run("report", *WINDOW).out
    archive.write("-work-alpha/a.jsonl", prompt, "{", "{")
    archive.sync()
    assert "Harness coverage: claude-code:1/2w\n" in archive.run("report", *WINDOW).out


def test_archive_caveats(index):
    for host, text in {
        "fine": '{"completed": "2026-02-03"}',
        "errors": '{"completed": "2026-02-03", "errors": 1}',
        "unfinished": '{"completed": null}',
        "damaged": "{",
        "other": "[]",
        "third": "\udcff",
    }.items():
        path = index.root / "hosts" / host / ".meta/last-sync.json"
        path.parent.mkdir(parents=True)
        path.write_text(text, encoding="utf-8", errors="surrogateescape")
    (index.root / "hosts/never").mkdir()
    lines = index.run("report", *WINDOW).out.splitlines()
    assert lines[-2:] == [
        "Archive caveat: incomplete sync metadata for 2 host(s)",
        "Archive caveat: unreadable sync metadata for 3 host(s)",
    ]


# --- percentiles and calibration ------------------------------------------------


@pytest.mark.parametrize(
    ("values", "share", "expected"),
    [
        ([], 0.5, 0.0), ([7], 0.25, 7.0), ([4, 1, 3, 2], 0.25, 1.75),
        ([4, 1, 3, 2], 0.5, 2.5), ([4, 1, 3, 2], 0.75, 3.25), ([4, 1, 3, 2], 1.0, 4.0),
        ([5, 1, 9], 0.5, 5.0),
    ],
)  # fmt: skip
def test_percentiles(index, values, share, expected):
    assert index.tool._percentile(values, share) == expected


@pytest.mark.parametrize(
    ("values", "expected"), [([], 0), ([5], 5), ([3, 1, 2], 2), ([10, 1, 4, 20], 7)]
)
def test_medians(index, values, expected):
    assert index.tool._median_int(values) == expected


def ago(days: int) -> str:
    return (date.today() - timedelta(days=days)).isoformat()


def fill_calibration(archive: Archive) -> Path:
    rows = (
        daily(ago(1), 10, reads=20, edits=10, edits_blind=1, user_prompts=10, frustrated=1),
        daily(ago(2), 20, reads=10, edits=10, edits_blind=5, user_prompts=4),
        daily(ago(3), 30, reads=80, edits=20, user_prompts=5, frustrated=1),
        daily(ago(4), 40, reads=90, edits=10, edits_blind=2, user_prompts=10, frustrated=3),
        # Today is not over yet, and the last one is too old.
        daily(ago(0), 500, reads=999, edits=1, edits_blind=1),
        daily(ago(5), 500, reads=999, edits=1, edits_blind=1),
    )  # fmt: skip
    insert(archive, "daily_metrics", *with_profile(archive, *rows))
    profile = archive.folder / "mine.json"
    profile.write_text('{"name": "mine", "note": "kept"}', encoding="utf-8")
    return profile


def test_calibration_bands(index):
    profile = fill_calibration(index)
    before = profile.read_text()
    options = ("--profile", str(profile), "--days", "4")
    done = index.run("calibrate", *options, "--dry-run")
    bands = json.loads(done.out)
    # A quarter of the days had fewer than 17 calls. That leaves three of them:
    # ratios 1, 4 and 9, blind edits 50, 0 and 20%, frustrated 0, 20 and 30%.
    assert bands == {
        "calibrated": True,
        "source": f"local {ago(4)}..{ago(1)} (min_volume: read_edit=17, edits_blind_pct=17, frustrated_pct=17)",
        "read_edit": {"direction": "higher_better", "good": 6.5, "mid": 2.5, "p25": 2.5, "p50": 4.0, "p75": 6.5},
        "edits_blind_pct": {"direction": "lower_better", "good": 10.0, "mid": 35.0, "p25": 10.0, "p50": 20.0, "p75": 35.0},
        "frustrated_pct": {"direction": "lower_better", "good": 10.0, "mid": 25.0, "p25": 10.0, "p50": 20.0, "p75": 25.0},
    }  # fmt: skip
    assert profile.read_text() == before and not list(index.folder.glob("*.bak"))

    done = index.run("calibrate", *options, "--min-volume", "30")
    assert done.code == 0
    saved = json.loads(profile.read_text())
    assert (saved["name"], saved["note"]) == ("mine", "kept")
    assert saved["bands"]["read_edit"]["p50"] == 6.5
    assert (index.folder / "mine.json.bak").read_text() == before
    # The new bands don't ask for another sync.
    assert index.run("report", "--profile", str(profile)).code == 0


def test_calibration_exit_codes(index, tmp_path):
    profile = fill_calibration(index)
    given = ("--profile", str(profile))
    assert index.run("calibrate", *given, "--days", "0").code == 2
    assert index.run("calibrate", *given, "--days", "9999999").code == 2
    assert index.run("calibrate", "--profile", str(tmp_path / "no.json")).code == 2
    none = index.run("calibrate", *given, "--min-volume", "501")
    assert none.code == 1 and "no qualifying observations" in none.err
    (tmp_path / "mine.json.bak").mkdir()
    blocked = index.run("calibrate", *given)
    assert blocked.code == 1 and "cannot write profile" in blocked.err
    (index.data / "sessions.db").unlink()
    assert index.run("calibrate", *given).code == 1


# --- sync -----------------------------------------------------------------------


def write_threads(archive: Archive, **lines: int) -> None:
    for name, count in lines.items():
        rows = [
            {"type": "event_msg", "timestamp": "2026-02-03T10:00:00Z", "payload": {"type": "user_message", "message": str(n)}}
            for n in range(count)
        ]  # fmt: skip
        archive.write(f"{name}.jsonl", *rows)


def test_sync_keeps_the_index_when_files_are_lost(tmp_path):
    archive = Archive(tmp_path, "codex")
    write_threads(archive, a=3, b=3, c=3, d=3, e=3)
    archive.sync()
    archive.path("a.jsonl").unlink()
    archive.path("b.jsonl").unlink()
    write_threads(archive, c=2, d=2)
    with archive.path("c.jsonl").open("a", encoding="utf-8") as handle:
        handle.write("{torn")
    # A damaged line that takes no record away is no loss.
    with archive.path("e.jsonl").open("a", encoding="utf-8") as handle:
        handle.write("{torn")
    prompts = "SELECT session_id, user_prompt_count FROM sessions ORDER BY 1"

    done = archive.run("sync")
    assert done.code == 1 and done.out == ""
    assert "sync: 2 previously indexed session file(s) are missing from the archive\n" in done.err  # fmt: skip
    assert "sync: 1 previously indexed session file(s) are damaged and have lost records\n" in done.err  # fmt: skip
    assert archive.rows(prompts) == [(name, 3) for name in "abcde"]

    done = archive.sync("--allow-empty")
    assert "warning: 1 session file(s) have fewer records than before\n" in done.err
    assert archive.rows(prompts) == [("c", 2), ("d", 2), ("e", 3)]
    again = archive.sync("--quiet")
    assert again.out == "" and "fewer records" not in again.err


def test_sync_exit_codes(tmp_path):
    archive = Archive(tmp_path, "codex")
    missing = archive.run("sync")
    assert missing.code == 1 and "archive root not found" in missing.err
    (archive.root / "hosts").mkdir(parents=True)
    # Nothing was indexed before, so an empty archive is fine.
    assert archive.sync().out.startswith("indexed 0 session(s), 0 daily row(s)")
    assert archive.run("sync", "--profile", str(tmp_path / "no.json")).code == 2
    (archive.data / ".lastsync").unlink()
    (archive.data / ".lastsync").mkdir()
    blocked = archive.run("sync")
    assert blocked.code == 1 and "cannot write lastsync" in blocked.err
    archive.configure(harnesses={"unknown": {}})
    for command in ("sync", "doctor", "paths", "report"):
        assert archive.run(command).code == 2


def test_sync_adds_up_to_the_largest_number_that_sqlite_holds(tmp_path):
    archive = Archive(tmp_path, "pi")
    largest = 2**63 - 1

    def reply(second: int, **counts) -> dict:
        message = {"role": "assistant", "content": "x", "usage": counts}
        return {"type": "message", "timestamp": f"2026-02-03T10:00:0{second}Z", "message": message}  # fmt: skip

    archive.write(
        "a.jsonl",
        {"type": "session", "id": "a"},
        reply(1, input=largest, output=2),
        reply(2, input=1, output=3),
        reply(3, input=largest + 1, output="4", cacheRead="5.0", cacheWrite=1.5),
    )
    done = archive.sync()
    assert "malformed_usage: token total overflow\n" in done.err
    assert "malformed_usage: invalid token count (x2)\n" in done.err
    found = archive.session("a")
    assert (found["input_tokens"], found["output_tokens"]) == (largest, 9)
    assert found["cache_read_tokens"] == 5
    assert archive.day("2026-02-03", "misc")["input_tokens"] == largest


# --- init, doctor and paths -----------------------------------------------------


def test_init_keeps_files_unless_forced(isolated_storage_homes):
    def init(*args: str) -> str:
        return subprocess.run(
            [str(SESSION_ANALYZER), "init", *args],
            text=True,
            capture_output=True,
            check=True,
            timeout=30,
        ).stdout

    home = isolated_storage_homes["AI_DEV_TOOLS_CONFIG_HOME"] / "session-analyzer"
    data = isolated_storage_homes["AI_DEV_TOOLS_DATA_HOME"] / "session-analyzer"
    config, profile = home / "config.json", home / "profiles/default.json"
    text = init()
    assert f"created config: {config}\n" in text
    assert f"created profile: {profile}\n" in text
    assert stat.S_IMODE(os.stat(data).st_mode) == 0o700
    defaults = config.read_text(), profile.read_text()
    enabled = json.loads(defaults[0])["harnesses"]
    assert enabled == {name: {"enabled": True} for name in HARNESSES}

    config.write_text("{}")
    profile.write_text('{"name": "mine"}')
    text = init()
    assert f"config exists: {config}\n" in text
    assert f"profile exists: {profile}\n" in text
    assert (config.read_text(), profile.read_text()) == ("{}", '{"name": "mine"}')
    profile.unlink()
    assert f"created profile: {profile}\n" in init()
    assert config.read_text() == "{}"
    init("--force")
    assert (config.read_text(), profile.read_text()) == defaults


def test_doctor_names_what_differs_and_what_is_broken(tmp_path):
    archive = Archive(tmp_path, "pi")
    done = archive.run("doctor")
    assert done.code == 1 and f"missing archive-root: {archive.root}\n" in done.out
    archive.root.mkdir()
    done = archive.run("doctor")
    assert done.code == 0
    changed = "archive_root, data_dir, projects, harnesses.claude-code, harnesses.codex, harnesses.copilot, harnesses.opencode"  # fmt: skip
    assert f"ok keys changed from defaults: {changed}\n" in done.out
    assert "ok logs: disabled" in done.out
    logs = tmp_path / "logs"
    archive.configure(logging={"enabled": True, "path": str(logs)})
    done = archive.run("doctor")
    assert f"{changed}, logging.enabled, logging.path\n" in done.out
    assert f"ok logs: enabled {logs}\n" in done.out
    assert f"logs:   {logs} (enabled)\n" in archive.run("paths").out
    archive.sync()
    assert "start command=sync\n" in (logs / "session-analyzer.log").read_text()
    # Each fault is named, and one is enough.
    profile = tmp_path / "mine.json"
    profile.write_text('{"match": "none"}')
    archive.configure(profile=str(profile))
    done = archive.run("doctor")
    assert done.code == 1 and "doctor: profile error: " in done.err
    archive.configure(data_dir=str(profile))
    assert "doctor: writable data error: " in archive.run("doctor").err


def test_without_a_command_the_report_is_shown(tmp_path, capsys):
    tool = Archive(tmp_path, "pi").tool
    assert tool.main([]) == 1
    assert "session-analyzer report: missing index at " in capsys.readouterr().err


def test_sync_times_are_private_and_recover_after_partial_sync(index):
    path = index.root / "hosts/second/.meta/last-sync.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "started": "2026-03-02T04:00:00+04:00",
                "completed": None,
                "errors": ["private-detail"],
            }
        )
    )
    partial = index.run("report", *WINDOW).out
    assert "incomplete (attempted 2026-03-02T00:00:00Z)" in partial
    assert "private-detail" not in partial
    path.write_text(json.dumps({"completed": "2026-03-03T00:00:00Z"}))
    complete = index.run("report", *WINDOW).out
    assert "synced 2026-03-03T00:00:00Z" in complete
    assert "incomplete sync metadata" not in complete
