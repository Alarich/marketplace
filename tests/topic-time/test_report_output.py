"""The numbers a person reads in the report, and what the commands answer."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from test_topic_time_provider_edges import load_cli
from topic_sessions import (
    CLIENTS,
    HOST,
    START,
    pi_entries,
    pi_header,
    reply,
    report,
    result,
    call,
    talk,
    typed,
    write_claude,
    write_pi,
    write_rows,
)
from topic_time import jira as topic_jira
from topic_time import render


def tables(text: str) -> list[list[list[str]]]:
    """The cells of each table, row by row. Lines between groups are left out."""
    found: list[list[list[str]]] = []
    for line in text.splitlines():
        if line.startswith("┌"):
            found.append([])
        elif line.startswith("│"):
            found[-1].append([cell.strip() for cell in line.strip("│").split("│")])
    return found


def worklog(day: str, minutes: float) -> dict:
    return {
        "started": f"{day}T09:00:00.000+0000",
        "timeSpentSeconds": round(minutes * 60),
    }


@pytest.fixture
def ticket_topic(archive, jira):
    usage = {"input_tokens": 1000}
    write_claude(archive, "a", talk("DEMO-2", 130, usage=usage))
    write_claude(archive, "b", talk("DEMO-1", 10, usage=usage, model="new"))
    late = START + timedelta(days=2)
    rows = [typed(0, "OPS-9", late), call(240, start=late)]
    message = {"model": "demo-model", "usage": usage}
    rows += [result(2700, start=late), reply(2700, "ok", late, message=message)]
    write_claude(archive, "c", rows)
    metadata = {
        "DEMO-1": {"summary": "Gears", "status": "Doing", "issuetype": "Story"},
        "DEMO-2": {
            "summary": "Teeth\nand  a title that does not fit in here",
            "status": "Done",
            "parent": "DEMO-1",
            "worklogs": [
                worklog("2026-03-10", 60),
                worklog("2026-03-11", 30.5),
                worklog("2026-03-11", 0.5),
            ],
        },
        "DEMO-3": {"parent": "DEMO-1", "worklogs": [worklog("2026-03-05", 119)]},
        "OPS-9": {
            "status": "Doing",
            "parent": "OPS-1",
            "issuetype": "Task",
            "worklogs": [worklog("2026-03-12", 90), {"started": None}],
        },
    }
    jira(metadata, subtasks=[("DEMO-1", "DEMO-2"), ("DEMO-1", "DEMO-3")])

    def run(since=None, before=None):
        since_dt = report._parse_since(since) if since else None
        out = report.run_report(
            ["OPS-9", "DEMO-1"], since_dt, None, jira=True, before_raw=before
        )
        return report.render_markdown(out)

    return run


def test_a_ticket_report_sets_the_agents_time_against_the_logged_time(ticket_topic):
    text = ticket_topic()

    subtasks, cadence = tables(text)
    assert subtasks == [
        ["Subtask", "Status", "User", "Assistant(A)", "API", "API$"],
        ["DEMO-1 Gears", "Doing", "—", "10m", "0:00h", "?"],
        [
            "DEMO-2 Teeth and a title that does n…",
            "Done",
            "1:31h",
            "2:10h",
            "0:00h",
            "$1.00",
        ],
        ["DEMO-3", "—", "1:59h", "0:00h", "0:00h", "$0.00"],
        ["Other", "", "", "", "", ""],
        ["OPS-9", "Doing", "1:30h", "45m", "4m", "$1.00"],
        ["Total (in-window)", "", "5:00h", "3:05h", "4m", "≥$2.00"],
    ]
    # Days with logged hours or agent work, and none in between.
    assert cadence == [
        ["Date", "DEMO-2", "DEMO-3", "OPS-9", "Total", "Assistant(A)"],
        ["2026-03-05", "", "1:59h", "", "1:59h", ""],
        ["2026-03-10", "1:00h", "", "", "1:00h", "2:20h"],
        ["2026-03-11", "31m", "", "", "31m", ""],
        ["2026-03-12", "", "", "1:30h", "1:30h", "45m"],
        ["Total", "1:31h", "1:59h", "1:30h", "5:00h", "3:05h"],
    ]
    assert text.startswith("OPS-9/DEMO-1 · Topic · Doing, Done\n")
    assert "Window: 2026-03-10 → 2026-03-12 · 3 sessions kept (0 incidental" in text
    assert "AI coverage: 3:05h on 5:00h = 0.6×" in text
    assert "API / Assistant(A) = 2%" in text


def test_a_window_cuts_sessions_and_logged_hours_alike(ticket_topic):
    text = ticket_topic("2026-03-10", "2026-03-12")

    subtasks, cadence = tables(text)
    logged = {row[0].split()[0]: row[2] for row in subtasks[1:]}
    assert logged == {
        "DEMO-1": "—",
        "DEMO-2": "1:31h",
        "DEMO-3": "—",
        "Other": "",
        "OPS-9": "—",
        "Total": "1:31h",
    }
    assert cadence == [
        ["Date", "DEMO-2", "Total", "Assistant(A)"],
        ["2026-03-10", "1:00h", "1:00h", "2:20h"],
        ["2026-03-11", "31m", "31m", ""],
        ["Total", "1:31h", "1:31h", "2:20h"],
    ]
    assert "AI coverage: 2:20h on 1:31h = 1.5×" in text


def test_hours_come_from_the_issue_when_it_lists_no_entries():
    metadata = {"DEMO-1": {"timeSpentSeconds": 5400}}
    keys = [{"keyword": "DEMO-1"}]
    out = {"jira_metadata": metadata, "per_keyword_unique": keys}

    assert "on 1:30h" in render._render_coverage_line(out)
    # They have no date, so no window can hold them.
    assert "on — = n/a" in render._render_coverage_line({**out, "since": "2026-03-01"})


def test_a_text_report_lists_kept_sessions_by_time_with_the_totals(archive):
    usage = {"input_tokens": 1000}
    write_claude(archive, "short", talk("gearbox", 5, usage=usage))
    long = talk("gearbox", 65, usage=usage, model="new")
    long += [typed(3900 + 180, "gearbox go on"), reply(3900 + 300, "done")]
    write_claude(archive, "long", long)
    passing = [reply(n, "text") for n in range(60)] + [reply(61, "gearbox")]
    write_claude(archive, "passing", passing)
    steps = [(0, "prompt", "gearbox"), (240, "reply", "done")]
    write_pi(archive, "pi", [pi_header("pi"), *pi_entries(steps)])

    text = report.render_markdown(report.run_report(["gearbox"], None, None))

    (sessions,) = tables(text)
    assert sessions == [
        ["Session", "Host", "Harness", "Hands-on", "Supervised"]
        + ["Assistant(A)", "API", "API$", "Confidence"],
        ["long", HOST, "claude-code", "3m", "0:00h"] + ["1:07h", "2m", "?", "dominant"],
        ["short", HOST, "claude-code", "0:00h", "0:00h"]
        + ["5m", "0:00h", "$1.00", "dominant"],
        ["pi", HOST, "pi", "0:00h", "0:00h"] + ["4m", "4m", "$4.80", "dominant"],
        ["Total (in-window)", "", "", "3m", "0:00h"] + ["1:16h", "6m", "≥$5.80", ""],
    ]
    assert "Sources: claude-code:2, pi:1" in text
    assert "3 sessions kept (1 incidental excluded)" in text
    assert "hands-on 3m + supervised 0:00h = 3m" in text
    assert "= n/a" in text


def test_a_report_without_sessions_has_no_tables(archive):
    text = report.render_markdown(report.run_report(["gearbox"], None, None))

    assert tables(text) == []
    assert "Window: (no kept days) · 0 sessions kept (0 incidental" in text
    assert "AI coverage: 0:00h on — = n/a" in text


@pytest.mark.parametrize(
    ("minutes", "text"),
    [
        (None, "—"),
        (0, "0:00h"),
        (1, "1m"),
        (59, "59m"),
        (60, "1:00h"),
        (1505, "25:05h"),
    ],
)
def test_minutes_as_text(minutes, text):
    assert render._fmt_duration_min(minutes) == text


@pytest.mark.parametrize(
    ("cost", "unpriced", "text"),
    [
        (None, False, "—"),
        (None, True, "?"),
        (0, False, "$0.00"),
        (0, True, "?"),
        (9.99, False, "$9.99"),
        (12.4, False, "$12"),
        # A lower bound may not be rounded up.
        (1.999, True, "≥$1.99"),
        (12.9, True, "≥$12"),
    ],
)
def test_costs_as_text(cost, unpriced, text):
    assert render._fmt_currency(cost, unpriced) == text


def test_flagged_sessions_say_how_long_they_really_were():
    flagged = {"session_id": "0123456789", "host": HOST, "active_min": 421}
    flagged.update(wall_min=3 * 1440 + 125, git_branches=["a", "b"], dominant=True)

    text = render._render_inflated_warnings({"inflated_sessions": [flagged]})

    assert "`01234567` example-host [dominant] — A 7:01h over W 3d 2h" in text
    assert text.endswith("branches: a, b")


@pytest.mark.parametrize(
    ("ages", "line"),
    [
        ([], ""),
        ([timedelta(minutes=5, seconds=30)], "Archive last synced 5 min ago"),
        ([timedelta(hours=1, minutes=1)], "Archive last synced 1h ago"),
        ([timedelta(hours=23, minutes=59)], "Archive last synced 23h ago"),
        ([timedelta(days=2, hours=1)], "Archive last synced 2d ago"),
        (
            [timedelta(days=9), timedelta(hours=3, minutes=1), timedelta(days=4)],
            "Archive last synced 3h ago",
        ),
    ],
)
def test_the_report_says_how_old_its_data_is(archive, ages, line):
    # A zone other than UTC, which must not be taken for UTC.
    now = datetime.now(timezone(timedelta(hours=-7)))
    for number, age in enumerate(ages):
        path = archive / "hosts" / f"host-{number}" / ".meta" / "last-sync.json"
        write_rows(path, [{"completed": (now - age).isoformat()}])
    write_rows(archive / "hosts/host-x/.meta/last-sync.json", [{"completed": 5}])

    assert render._render_archive_freshness_line({}) == line


# --- Commands -----------------------------------------------------------------


@pytest.fixture
def command(archive, tmp_path, monkeypatch, capsys):
    """Run topic-time in this process: exit code, output and messages."""
    cli = load_cli()
    home = tmp_path / "home"
    monkeypatch.setattr(cli, "DEFAULT_CONFIG_PATH", home / "config/config.json")
    monkeypatch.setattr(cli, "DATA_ROOT", home / "data")
    monkeypatch.setattr(cli, "REPORT_DIR", home / "data/report")
    monkeypatch.setattr(cli, "DEFAULT_LOG_DIR", home / "data/logs")
    monkeypatch.setattr(topic_jira, "_WORKLOGS_CONFIG_PATH", None)

    def run(*arguments):
        code = cli.main(list(arguments))
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    return run


def configure(tmp_path, **settings) -> None:
    write_rows(tmp_path / "home/config/config.json", [settings])


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (["report", "--keywords", " "], "--keywords K1,K2,... is required"),
        (["report", "--keywords", ", ,"], "at least one non-empty token"),
        (["report", "--keywords", "gear,x"], "at least 2 characters (got ['x'])"),
        (["report", "--keywords", "gear", "--since", "10.3.2026"], "--since must be"),
        (["report", "--keywords", "gear", "--json", "--markdown"], "exclusive"),
        (
            ["report", "--keywords", "gear", "--density-threshold", "1.1"],
            "--density-threshold must be between 0 and 1",
        ),
        (
            ["report", "--keywords", "gear", "--user-density-threshold", "-0.1"],
            "--user-density-threshold must be between 0 and 1",
        ),
        (["candidates", "--keywords", ""], "--keywords K1,K2,... is required"),
        (["candidates", "--keywords", ","], "at least one non-empty token"),
        (["candidates", "--keywords", "x"], "at least 2 characters (got ['x'])"),
        (["candidates", "--keywords", "gear", "--since", "x"], "--since must be"),
        (["show", "s", "--sample", "0"], "--sample must be a positive integer"),
    ],
)
def test_wrong_use_exits_2_with_the_reason_and_no_output(command, arguments, message):
    code, out, err = command(*arguments)

    assert (code, out) == (2, "")
    assert message in err


@pytest.mark.parametrize(
    "arguments",
    [
        ["report", "--keywords", "gear"],
        ["candidates", "--keywords", "gear"],
        ["time", "s"],
        ["show", "s"],
    ],
)
def test_without_an_archive_every_command_exits_1(command, tmp_path, arguments):
    missing = str(tmp_path / "nowhere")

    with pytest.raises(SystemExit) as stopped:
        command(*arguments, "--archive-root", missing)

    assert stopped.value.code == 1


def test_thresholds_come_from_the_flag_then_the_config(command, archive, tmp_path):
    rows = [reply(5 * n, "gearbox" if n == 0 else "text") for n in range(10)]
    write_claude(archive, "sparse", rows)  # 10%
    rows = [typed(0, "gearbox"), reply(60, "ok")]
    for n in range(1, 10):
        rows += [typed(120 * n, "text"), reply(120 * n + 60, "ok")]
    write_claude(archive, "one-prompt", rows)  # 10% of the prompts, 5% of the texts

    def confidence(*flags):
        code, out, _ = command("report", "--keywords", "gearbox", "--json", *flags)
        assert code == 0
        return {r["sid"]: r["confidence"] for r in json.loads(out)["per_session"]}

    assert confidence() == {"sparse": "medium", "one-prompt": "low"}
    configure(
        tmp_path, defaults={"density_threshold": 0.5, "user_density_threshold": 0.1}
    )
    assert confidence() == {"sparse": "incidental", "one-prompt": "dominant"}
    flags = ["--density-threshold", "0", "--user-density-threshold", "1"]
    assert confidence(*flags) == {"sparse": "medium", "one-prompt": "low"}


def test_filters_reach_both_searches(command, archive):
    write_claude(archive, "early", talk("gearbox", 5, cwd="/src/a"))
    later = START + timedelta(days=1)
    write_claude(archive, "later", talk("gearbox", 7, later, cwd="/src/a"))
    write_claude(archive, "elsewhere", talk("gearbox", 9, later, cwd="/tmp/b"))
    window = ["--since", "2026-03-11", "--before", "2026-03-12"]
    folder = ["--cwd-match", "/src/*"]

    def sids(*flags):
        code, out, _ = command("candidates", "--keywords", " gearbox , teeth", *flags)
        _, full, _ = command("report", "--json", "--keywords", "gearbox", *flags)
        found = {row["sid"] for row in json.loads(out)}
        assert code == 0
        assert found == {row["sid"] for row in json.loads(full)["per_session"]}
        return found

    assert sids() == {"early", "later", "elsewhere"}
    assert sids(*window) == {"later", "elsewhere"}
    assert sids(*folder) == {"early", "later"}
    assert sids(*window, *folder) == {"later"}


def test_the_cutoff_prints_as_it_was_given(command, archive):
    write_claude(archive, "s", talk("gearbox", 5))

    def cutoff(value):
        flags = ["--json", "--human-cutoff", value]
        _, out, _ = command("report", "--keywords", "gearbox", *flags)
        return repr(json.loads(out)["human_cutoff_min"])

    assert (cutoff("7"), cutoff("7.5")) == ("7", "7.5")


def test_missing_sessions_are_named_beside_the_total(command, archive):
    write_claude(archive, "s", talk("gearbox", 5))

    code, out, err = command("time", "s", "gone", "s")

    assert (code, json.loads(out)["total_active_min"]) == (0, 5)
    assert "1 of 2 sid(s) not found in archive" in err
    assert command("time", "s")[2] == ""


def test_an_old_archive_is_named_before_the_numbers(command, archive):
    old = datetime.now(timezone.utc) - timedelta(days=9, hours=1)
    path = archive / "hosts" / HOST / ".meta/last-sync.json"
    write_rows(path, [{"completed": old.isoformat()}])

    for arguments in (["report", "--keywords", "gear"], ["time", "s"], ["show", "s"]):
        code, _, err = command(*arguments)
        assert (code, "last synced 9 days ago" in err) == (0, True)


def test_debug_counts_what_was_read_and_skipped(command, archive):
    write_claude(archive, "s", talk("gearbox", 5))
    write_claude(archive, "other", talk("teeth", 5))
    steps = [(0, "prompt", "gearbox")]
    early = START - timedelta(days=9)
    write_pi(archive, "old", [pi_header("old", start=early), *pi_entries(steps, early)])

    flags = ["--keywords", "gearbox", "--since", "2026-03-10", "--debug"]
    _, out, err = command("candidates", *flags)

    assert [row["sid"] for row in json.loads(out)] == ["s"]
    for line in (
        "descriptors_discovered=3",
        "sessions_skipped_descriptor=1",
        "sessions_skipped_search=1",
        "sessions_parsed=1",
    ):
        assert f"topic-time debug: {line}\n" in err


def test_init_writes_the_defaults_once_and_again_only_with_force(command, tmp_path):
    config = tmp_path / "home/config/config.json"
    data = tmp_path / "home/data"

    code, out, _ = command("init")

    written = json.loads(config.read_text(encoding="utf-8"))
    assert (code, f"created config: {config}" in out) == (0, True)
    assert set(written["harnesses"]) == set(CLIENTS)
    assert all(entry["enabled"] is True for entry in written["harnesses"].values())
    assert written["jira"] == {"expand": False}
    assert written["logging"] == {"enabled": False}
    assert written["defaults"] == {
        "density_threshold": 0.03,
        "user_density_threshold": 0.2,
        "human_cutoff_min": 10,
    }
    assert (data / "report").is_dir()
    assert data.stat().st_mode & 0o777 == 0o700
    assert [path.name for path in config.parent.iterdir()] == ["config.json"]

    config.write_text('{"archive_root": "/mine"}\n', encoding="utf-8")
    code, out, _ = command("init")
    assert (code, "use --force to overwrite" in out) == (0, True)
    assert config.read_text(encoding="utf-8") == '{"archive_root": "/mine"}\n'

    code, out, _ = command("init", "--force")
    assert (code, f"created config: {config}" in out) == (0, True)
    assert json.loads(config.read_text(encoding="utf-8")) == written


def test_a_parent_that_is_a_child_itself_is_listed_once():
    metadata = {"DEMO-2": {"parent": "DEMO-1"}, "DEMO-3": {"parent": "DEMO-2"}}

    groups = render._group_rows_by_parent(["DEMO-1", "DEMO-2", "DEMO-3"], metadata)

    assert groups == [("DEMO-1", ["DEMO-1", "DEMO-2"]), ("DEMO-2", ["DEMO-3"])]


def test_coverage_for_offline_and_returning_hosts_keeps_totals(archive):
    write_claude(archive, "short", talk("gearbox", 5))
    active = archive / "hosts" / HOST / ".meta/last-sync.json"
    second = archive / "hosts/other/.meta/last-sync.json"
    write_rows(active, [{"completed": "2026-03-03T03:00:00+03:00"}])
    write_rows(
        second,
        [
            {
                "completed": None,
                "errors": ["private-detail"],
                "started": "2026-03-02T00:00:00Z",
            }
        ],
    )
    before = report.run_report(["gearbox"], None, None)
    assert before["archive_hosts"] == [
        {"host": "1", "status": "complete", "completed": "2026-03-03T00:00:00Z"},
        {"host": "2", "status": "incomplete", "attempted": "2026-03-02T00:00:00Z"},
    ]
    text = report.render_markdown(before)
    assert "host 2 incomplete (attempted 2026-03-02T00:00:00Z)" in text
    assert "private-detail" not in text
    assert "Newest host sync" in text
    write_rows(second, [{"completed": "2026-03-04T00:00:00Z"}])
    after = report.run_report(["gearbox"], None, None)
    assert after["total_active_min"] == before["total_active_min"] == 5
    assert "host 2 synced 2026-03-04T00:00:00Z" in report.render_markdown(after)
    assert "incomplete" not in report.render_markdown(after)


def test_unreadable_sync_metadata_preserves_totals(archive, monkeypatch):
    import session_archive_layout as layout

    write_claude(archive, "short", talk("gearbox", 5))
    real = layout.require_safe_file

    def denied(path, root, label, **kwargs):
        if label == "sync metadata":
            raise layout.ArchiveSafetyError("private-detail") from PermissionError()
        return real(path, root, label, **kwargs)

    monkeypatch.setattr(layout, "require_safe_file", denied)
    result = report.run_report(["gearbox"], None, None)
    assert result["total_active_min"] == 5
    assert result["archive_hosts"] == [{"host": "1", "status": "unreadable"}]
    assert "host 1 unreadable" in report.render_markdown(result)

    def offline(root):
        raise layout.ArchiveSafetyError("private-detail") from OSError()

    monkeypatch.setattr(report, "host_syncs", offline)
    result = report.run_report(["gearbox"], None, None)
    assert result["total_active_min"] == 5
    assert result["archive_coverage_unavailable"]
    assert "Archive coverage unavailable" in report.render_markdown(result)
    assert "private-detail" not in report.render_markdown(result)


def test_unmount_leaving_mountpoint_preserves_totals(archive, monkeypatch):
    write_claude(archive, "short", talk("gearbox", 5))
    real = report.host_syncs

    def unmount(root):
        (root / "hosts").rename(root / "unmounted")
        return real(root)

    with monkeypatch.context() as patch:
        patch.setattr(report, "host_syncs", unmount)
        result = report.run_report(["gearbox"], None, None)
    assert archive.is_dir() and not (archive / "hosts").exists()
    assert result["total_active_min"] == 5
    assert result["archive_coverage_unavailable"]
    assert "Archive coverage unavailable" in report.render_markdown(result)
    empty = report.run_report(["gearbox"], None, None)
    assert not empty.get("archive_coverage_unavailable")
