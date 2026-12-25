from __future__ import annotations

import argparse
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import urllib.error
import urllib.request
from http.client import HTTPMessage, IncompleteRead
from pathlib import Path

import pytest

from test_topic_time_flow import (
    import_report_module,
    parse_only_session,
    write_config,
    write_copilot_archive,
)
from test_topic_time_jira_worklogs import (
    TOPIC_TIME,
    load_jira_worklogs,
    load_topic_jira,
)


def load_cli():
    loader = importlib.machinery.SourceFileLoader(
        "topic_time_provider_cli", str(TOPIC_TIME)
    )
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def test_force_init_keeps_config_when_publication_fails(tmp_path, monkeypatch):
    cli = load_cli()
    config = tmp_path / "config/config.json"
    config.parent.mkdir()
    config.write_text('{"existing":true}\n')
    monkeypatch.setattr(cli, "DEFAULT_CONFIG_PATH", config)
    monkeypatch.setattr(cli, "DATA_ROOT", tmp_path / "data")
    monkeypatch.setattr(cli, "REPORT_DIR", tmp_path / "data/report")

    def fail(_source, _destination):
        raise OSError("synthetic filesystem failure")

    monkeypatch.setattr(Path, "replace", fail)
    assert cli.cmd_init(argparse.Namespace(force=True)) == 1
    assert config.read_text() == '{"existing":true}\n'
    assert list(config.parent.iterdir()) == [config]


def test_doctor_checks_existing_log_without_changing_contents(
    tmp_path, monkeypatch, capsys
):
    cli = load_cli()
    config = write_config(tmp_path)
    data = json.loads(config.read_text())
    data["logging"] = {"enabled": True, "path": str(tmp_path / "logs")}
    config.write_text(json.dumps(data))
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    log = log_dir / "topic-time.log"
    log.write_text("already written\n")
    monkeypatch.setattr(cli, "DATA_ROOT", tmp_path / "data")
    open_file = cli.os.open

    def denied(path, *args, **kwargs):
        if path == log:
            raise PermissionError("synthetic unwritable log")
        return open_file(path, *args, **kwargs)

    monkeypatch.setattr(cli.os, "open", denied)
    assert (
        cli.cmd_doctor(
            argparse.Namespace(config=str(config), archive_root=None, debug=False)
        )
        == 1
    )
    assert "synthetic unwritable log" in capsys.readouterr().out
    assert log.read_text() == "already written\n"


def test_logged_command_rejects_fifo_log_instead_of_blocking(tmp_path):
    config = write_config(tmp_path)
    data = json.loads(config.read_text())
    data["logging"] = {"enabled": True, "path": str(tmp_path / "logs")}
    config.write_text(json.dumps(data))
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    log = log_dir / "topic-time.log"
    os.mkfifo(log)
    command = [str(TOPIC_TIME), "worklogs", "--config", str(config), "--issues", ","]

    def run():
        return subprocess.run(
            command, text=True, capture_output=True, check=False, timeout=30
        )

    without_reader = run()
    assert without_reader.returncode == 2
    assert "topic-time.log" in without_reader.stderr
    assert "Traceback" not in without_reader.stderr

    reader = os.open(log, os.O_RDONLY | os.O_NONBLOCK)
    try:
        with_reader = run()
    finally:
        os.close(reader)
    assert with_reader.returncode == 2
    assert "not a regular file" in with_reader.stderr

    log.unlink()
    for _ in range(2):
        assert "--issues empty" in run().stderr
    assert log.read_text().count("start command=worklogs\n") == 2


@pytest.mark.parametrize(
    ("second_page", "complete"),
    [(["1", "2"], False), (["2", "3"], False), (["3", "4"], True)],
)
def test_repeated_worklog_rows_are_not_counted_or_reported_complete(
    monkeypatch, second_page, complete
):
    worklogs = load_jira_worklogs()

    def fetch(_server, _key, start_at, _auth):
        ids = second_page if start_at else ["1", "2"]
        return {"total": 4, "worklogs": [{"id": worklog_id} for worklog_id in ids]}

    monkeypatch.setattr(worklogs, "_fetch_page", fetch)
    result = worklogs.fetch_all_worklogs(
        "https://jira.example.invalid", "DEMO-1", "synthetic"
    )
    assert [entry["id"] for entry in result["worklogs"]] == sorted(
        {"1", "2", *second_page}
    )
    assert ("error" not in result) is complete


@pytest.mark.parametrize(
    ("value", "width"),
    [
        ("\U0001f468\u200d\U0001f469\u200d\U0001f467", 2),  # family
        ("\U0001f469\U0001f3fd\u200d\U0001f680", 2),  # skin tone and joiner
        ("\U0001f468\U0001f469", 4),  # not joined
        ("\u0915\u200d\u0937", 2),  # joiner between letters
        ("\u65e5\u672c", 4),
    ],
)
def test_joined_emoji_count_as_one_wide_glyph(value, width):
    import_report_module()
    from topic_time import render

    assert render._cell_width(value) == width


def test_interrupted_worklog_page_keeps_rows_already_fetched(monkeypatch):
    worklogs = load_jira_worklogs()

    def fetch(_server, _key, start_at, _auth):
        if start_at:
            raise IncompleteRead(b"partial", 40)
        return {"total": 2, "worklogs": [{"id": "first"}]}

    monkeypatch.setattr(worklogs, "_fetch_page", fetch)
    result = worklogs.fetch_all_worklogs(
        "https://jira.example.invalid", "DEMO-1", "synthetic"
    )
    assert result["total"] == 2
    assert [entry["id"] for entry in result["worklogs"]] == ["first"]
    assert "IncompleteRead" in result["error"]


def test_day_warns_that_jira_index_can_miss_recent_native_worklogs(monkeypatch, capsys):
    worklogs = load_jira_worklogs()
    monkeypatch.setenv("TEMPO_API_TOKEN", "synthetic")
    monkeypatch.setattr(
        worklogs,
        "_resolve_auth_config",
        lambda: ("https://jira.example.invalid", "dev@example.invalid", "synthetic"),
    )
    monkeypatch.setattr(worklogs, "_fetch_my_account_id", lambda *_args: "synthetic")
    monkeypatch.setattr(
        worklogs, "_discover_tempo_worklogs", lambda *_args: (set(), {}, False)
    )
    monkeypatch.setattr(
        worklogs, "_discover_native_worklog_issues", lambda *_args: (set(), False)
    )
    assert worklogs.main(["--day", "2026-02-03"]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {}
    assert "can omit recently logged native entries" in captured.err


def test_day_supplements_discovery_with_direct_issue_fetches(monkeypatch, capsys):
    worklogs = load_jira_worklogs()
    monkeypatch.setenv("TEMPO_API_TOKEN", "synthetic")
    monkeypatch.setattr(
        worklogs,
        "_resolve_auth_config",
        lambda: ("https://jira.example.invalid", "dev@example.invalid", "synthetic"),
    )
    monkeypatch.setattr(worklogs, "_fetch_my_account_id", lambda *_args: "me")
    monkeypatch.setattr(
        worklogs, "_discover_tempo_worklogs", lambda *_args: (set(), {}, False)
    )
    monkeypatch.setattr(
        worklogs, "_discover_native_worklog_issues", lambda *_args: ({"DEMO-1"}, False)
    )
    fetched = []

    def fetch(_server, key, _auth):
        fetched.append(key)
        return {
            "total": 3,
            "worklogs": [
                {
                    "id": "matching",
                    "author_account_id": "me",
                    "started": "2026-02-03T10:00:00Z",
                },
                {
                    "id": "other-author",
                    "author_account_id": "other",
                    "started": "2026-02-03T10:00:00Z",
                },
                {
                    "id": "other-day",
                    "author_account_id": "me",
                    "started": "2026-02-02T10:00:00Z",
                },
            ],
        }

    monkeypatch.setattr(worklogs, "fetch_all_worklogs", fetch)
    assert (
        worklogs.main(["--day", "2026-02-03", "--issues", "demo-1,DEMO-2,demo-2"]) == 0
    )
    assert fetched == ["DEMO-1", "DEMO-2"]
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert {
        key: [entry["id"] for entry in payload["worklogs"]]
        for key, payload in result.items()
    } == {"DEMO-1": ["matching"], "DEMO-2": ["matching"]}
    assert "can omit recently logged native entries" in captured.err


@pytest.mark.parametrize(
    ("arguments", "diagnostic"),
    [
        ([], "specify --day or --issues"),
        (["--day", ""], "--day must be YYYY-MM-DD"),
        (["--day", "2026-02-03", "--issues", ","], "--issues empty"),
        (["--day", "2026-02-03", "--issues", "invalid"], "invalid issue key"),
    ],
)
def test_day_direct_issue_flags_validate_before_provider_calls(
    monkeypatch, capsys, arguments, diagnostic
):
    worklogs = load_jira_worklogs()

    def unexpected_call():
        pytest.fail("Invalid arguments reached Jira configuration")

    monkeypatch.setattr(worklogs, "_resolve_auth_config", unexpected_call)
    assert worklogs.main(arguments) == 2
    assert diagnostic in capsys.readouterr().err


@pytest.mark.parametrize("lookup", ["issue", "myself"])
def test_jira_lookup_body_timeout_is_recoverable(monkeypatch, lookup):
    worklogs = load_jira_worklogs()

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            if lookup == "issue" and request_url[0].endswith("2?fields=key"):
                return b'{"key":"DEMO-2"}'
            raise TimeoutError

    request_url = []

    def open_request(request, **_kwargs):
        request_url[:] = [request.full_url]
        if "/search/jql" in request.full_url:
            raise urllib.error.HTTPError(
                request.full_url, 400, "bad", HTTPMessage(), None
            )
        return Response()

    monkeypatch.setattr(urllib.request, "urlopen", open_request)
    server = "https://jira.example.invalid"
    if lookup == "issue":
        assert worklogs._resolve_issue_ids_to_keys(server, [1, 2], "synthetic") == (
            ["DEMO-2"],
            [1],
        )
    else:
        assert worklogs._fetch_my_account_id(server, "synthetic") is None


def test_missing_worklogs_executable_keeps_report_metadata(monkeypatch, capsys):
    jira = load_topic_jira()

    def fail(*_args, **_kwargs):
        raise PermissionError

    monkeypatch.setattr(jira.subprocess, "run", fail)
    assert jira.fetch_full_worklogs(["DEMO-1"]) == {}
    assert "keeping truncated worklogs" in capsys.readouterr().err


@pytest.mark.parametrize("since", [None, "2026-02-01"])
def test_jira_window_honors_before_without_archive_days(since):
    import_report_module()
    from topic_time import render

    report = {
        "since": since,
        "before": "2026-02-04",
        "jira_metadata": {
            "DEMO-1": {
                "worklogs": [
                    {"started": "2026-02-03", "timeSpentSeconds": 60},
                    {"started": "2026-02-04", "timeSpentSeconds": 120},
                ]
            }
        },
    }
    assert render._logged_seconds_for_key(report, "DEMO-1") == 60


@pytest.mark.parametrize(
    ("period", "minutes"),
    [
        ({}, 15),
        ({"since": "2026-02-02"}, 14),
        ({"since": "2026-02-02", "before": "2026-02-10"}, 6),
    ],
)
def test_jira_hours_cover_the_requested_period_not_only_active_days(period, minutes):
    import_report_module()
    from topic_time import render

    days = {"2026-02-01": 1, "2026-02-03": 2, "2026-02-05": 4, "2026-02-10": 8}
    report = {
        **period,
        "keywords_resolved": ["DEMO-1"],
        "per_day_active": {"2026-02-05": 30},
        "jira_metadata": {
            "DEMO-1": {
                "worklogs": [
                    {"started": day, "timeSpentSeconds": 60 * spent}
                    for day, spent in days.items()
                ]
            }
        },
    }
    assert render._topic_logged_min(report, ["DEMO-1"]) == minutes
    cadence = render._render_cadence_table(report)
    assert "2026-02-03" in cadence
    assert ("2026-02-01" in cadence) == (not period)
    assert ("2026-02-10" in cadence) == ("before" not in period)


def test_copilot_falls_back_to_record_timestamp_when_start_time_is_invalid(tmp_path):
    archive = tmp_path / "archive"
    path = write_copilot_archive(archive, gz=False)
    first, _, tail = path.read_bytes().partition(b"\n")
    row = json.loads(first)
    row["timestamp"] = "2026-02-03T11:00:00Z"
    row["data"]["startTime"] = "not-a-date"
    path.write_bytes(json.dumps(row).encode() + b"\n" + tail)
    descriptor, session = parse_only_session(archive, "copilot")
    assert session.header_ts.isoformat() == "2026-02-03T11:00:00+00:00"
    assert descriptor.start_ts == session.header_ts


def test_subcent_partially_priced_amount_retains_known_lower_bound():
    import_report_module()
    from topic_time import render

    assert render._fmt_currency(0.0042, unpriced=True) == "≥$0.0042"
    assert render._fmt_currency(0, unpriced=True) == "?"


def test_doctor_reports_invalid_classifier_rules(tmp_path):
    config = write_config(tmp_path)
    data = json.loads(config.read_text())
    data["classifier_rules"] = [{"label": "demo", "pattern": "("}]
    config.write_text(json.dumps(data))
    result = subprocess.run(
        [str(TOPIC_TIME), "doctor", "--config", str(config)],
        text=True,
        capture_output=True,
        env={**os.environ, "AI_DEV_TOOLS_DATA_HOME": str(tmp_path / "data")},
    )
    assert result.returncode == 1
    assert "error config: classifier_rules[0].pattern is invalid" in result.stdout
