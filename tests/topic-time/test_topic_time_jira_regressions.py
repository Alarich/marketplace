from __future__ import annotations

import io
import json
import sqlite3
import urllib.request
from http.client import HTTPMessage, IncompleteRead
from urllib.parse import parse_qs, urlsplit

import pytest

from test_topic_time_flow import import_report_module, run_topic_time, write_config
from test_topic_time_jira_worklogs import load_jira_worklogs, load_topic_jira


@pytest.mark.parametrize("client", ["metadata", "worklogs"])
def test_redirect_never_forwards_authentication(monkeypatch, client):
    def open_redirect(request, *, timeout):
        assert request.get_header("Authorization") == "Basic synthetic"
        redirected = urllib.request.HTTPRedirectHandler().redirect_request(
            request,
            io.BytesIO(),
            302,
            "redirect",
            HTTPMessage(),
            "https://other.example.invalid/",
        )
        assert redirected.get_header("Authorization") is None
        return io.BytesIO(b'{"total":0,"worklogs":[]}')

    monkeypatch.setattr(urllib.request, "urlopen", open_redirect)
    if client == "metadata":
        load_topic_jira()._jira_get(
            "https://jira.example.invalid", "/test", "Basic synthetic"
        )
    else:
        load_jira_worklogs()._fetch_page(
            "https://jira.example.invalid", "DEMO-1", 0, "Basic synthetic"
        )


def test_partial_jira_environment_keeps_metadata_and_fallback_on_same_server(
    tmp_path, monkeypatch
):
    jira = load_topic_jira()
    config = tmp_path / "jira.yml"
    config.write_text(
        "server: https://other.example.invalid\nlogin: dev@example.invalid\n"
    )
    monkeypatch.setenv("JIRA_BASE_URL", "https://jira.example.invalid/")
    monkeypatch.delenv("JIRA_EMAIL", raising=False)
    monkeypatch.setattr(jira, "_JIRA_CONFIG_PATH", config)
    assert jira._read_jira_config() == (
        "https://jira.example.invalid",
        "dev@example.invalid",
    )
    worklogs = load_jira_worklogs()
    monkeypatch.setenv("JIRA_API_TOKEN", "synthetic-token")
    server, login, _ = worklogs._resolve_auth_config()
    assert server == "https://jira.example.invalid"
    assert login == "dev@example.invalid"


@pytest.mark.parametrize("reply", [b"null", b"[]", b'{"issues":{}}'])
def test_bad_jira_metadata_response_is_recoverable(monkeypatch, capsys, reply):
    jira = load_topic_jira()
    monkeypatch.setattr(
        urllib.request, "urlopen", lambda *args, **kwargs: io.BytesIO(reply)
    )
    assert (
        jira.fetch_jira_metadata(
            ["DEMO-1"], "https://jira.example.invalid", "Basic synthetic"
        )
        == {}
    )
    assert "Jira metadata page" in capsys.readouterr().err


@pytest.mark.parametrize("quote", ['"', "'"])
def test_quoted_jira_cli_settings_are_unquoted(tmp_path, monkeypatch, quote):
    jira = load_topic_jira()
    config = tmp_path / "jira.yml"
    config.write_text(
        f"server: {quote}https://jira.example.invalid{quote}  # site\n"
        f"login: {quote}dev@example.invalid{quote}\n"
    )
    # Set first so monkeypatch also undoes the values _read_jira_config exports.
    monkeypatch.setenv("JIRA_BASE_URL", "")
    monkeypatch.setenv("JIRA_EMAIL", "")
    monkeypatch.setattr(jira, "_JIRA_CONFIG_PATH", config)
    assert jira._read_jira_config() == (
        "https://jira.example.invalid",
        "dev@example.invalid",
    )


def test_jira_cli_config_with_invalid_utf8_is_a_config_error(tmp_path, monkeypatch):
    jira = load_topic_jira()
    config = tmp_path / "jira.yml"
    config.write_bytes(b"server: https://jira.example.invalid\nlogin: \xff\n")
    monkeypatch.setenv("JIRA_BASE_URL", "")
    monkeypatch.setenv("JIRA_EMAIL", "")
    monkeypatch.setattr(jira, "_JIRA_CONFIG_PATH", config)
    with pytest.raises(jira.JiraConfigError, match="cannot read Jira CLI config"):
        jira._read_jira_config()


def test_truncated_metadata_response_keeps_earlier_issues(monkeypatch, capsys):
    jira = load_topic_jira()

    class Truncated(io.BytesIO):
        def read(self, *_args):
            raise IncompleteRead(b"partial", 40)

    replies = [
        io.BytesIO(b'{"issues":[{"key":"DEMO-1"}],"nextPageToken":"more"}'),
        Truncated(),
    ]
    monkeypatch.setattr(
        urllib.request, "urlopen", lambda *args, **kwargs: replies.pop(0)
    )
    result = jira.fetch_jira_metadata(
        ["DEMO-1", "DEMO-2"], "https://jira.example.invalid", "Basic synthetic"
    )
    assert set(result) == {"DEMO-1"}
    assert "keeping earlier issues" in capsys.readouterr().err


def test_doctor_preserves_existing_probe_named_file(tmp_path, monkeypatch):
    config = write_config(tmp_path)
    root = tmp_path / "share"
    data = root / "topic-time"
    data.mkdir(parents=True)
    probe = data / ".doctor-write-test"
    probe.write_bytes(b"synthetic existing file")
    monkeypatch.setenv("AI_DEV_TOOLS_DATA_HOME", str(root))

    result = run_topic_time(config, "doctor")

    assert "ok writable data:" in result.stdout
    assert probe.read_bytes() == b"synthetic existing file"


def test_analyzer_metadata_reads_sqlite_paths_with_uri_metacharacters(
    tmp_path, monkeypatch
):
    report = import_report_module()
    data = tmp_path / "state#with?punctuation"
    data.mkdir()
    with sqlite3.connect(data / "sessions.db") as db:
        db.execute(
            "CREATE TABLE sessions (session_id, host, cwd, started_at, ended_at)"
        )
        db.execute(
            "INSERT INTO sessions VALUES ('s', 'example-host', '/example', NULL, NULL)"
        )
    monkeypatch.setattr(report, "DATA_DIR", data)
    assert report.load_sessions_db_index()[("example-host", "s")]["cwd"] == "/example"


@pytest.mark.parametrize(
    ("defaults", "args", "diagnostic"),
    [
        ({"human_cutoff_min": 10**400}, (), "must be a finite number"),
        ({"density_threshold": 3}, (), "config defaults.density_threshold"),
        ({}, ("--density-threshold", "3"), "--density-threshold"),
        ({}, ("--user-density-threshold", "nan"), "--user-density-threshold"),
        ({}, ("--before", "bad"), "must be YYYY-MM-DD"),
    ],
)
def test_report_rejects_invalid_numeric_settings_without_traceback(
    tmp_path, defaults, args, diagnostic
):
    config = write_config(tmp_path)
    data = json.loads(config.read_text())
    data["defaults"] = defaults
    config.write_text(json.dumps(data))
    result = run_topic_time(
        config, "report", "--keywords", "synthetic", *args, check=False
    )
    assert result.returncode == 2
    assert diagnostic in result.stderr
    assert "Traceback" not in result.stderr


def test_recent_tempo_enrichment_survives_old_worklogs(monkeypatch):
    worklogs = load_jira_worklogs()
    result = {
        "DEMO-1": {
            "worklogs": [
                {"started": "2026-01-01", "tempo_id": 1},
                {"started": "2026-05-01", "tempo_id": 2},
            ]
        }
    }

    def fetch(start, end, _auth):
        assert (start, end) == ("2026-03-18", "2026-05-01")
        return {2: {"description": "Review the patch"}}

    monkeypatch.setattr(worklogs, "fetch_tempo_worklogs_bulk", fetch)
    worklogs.enrich_with_tempo(result, "synthetic")
    old, recent = result["DEMO-1"]["worklogs"]
    assert "tempo" not in old
    assert recent["tempo"] == {"description": "Review the patch"}


@pytest.mark.parametrize("tempo_author", ["me", None])
def test_day_combines_native_jira_and_tempo_using_their_own_dates(
    monkeypatch, capsys, tempo_author
):
    worklogs = load_jira_worklogs()
    monkeypatch.setenv("TEMPO_API_TOKEN", "synthetic-token")
    monkeypatch.setattr(
        worklogs,
        "_resolve_auth_config",
        lambda: ("https://jira.example.invalid", "dev@example.invalid", "synthetic"),
    )
    day = "2026-05-01"
    tempo_requests = []

    def provider(request, *, timeout):
        url = urlsplit(request.full_url)
        if url.path == "/rest/api/3/myself":
            reply = {"accountId": "me"}
        elif url.path == "/4/worklogs":
            tempo_requests.append(request.full_url)
            assert parse_qs(url.query)["from"] == [day]
            reply = {
                "results": [
                    {
                        "tempoWorklogId": 15,
                        "issue": {"id": 7},
                        "author": {"accountId": tempo_author},
                        "startDate": day,
                    },
                ]
            }
        elif url.path == "/rest/api/3/search/jql":
            jql = parse_qs(url.query)["jql"][0]
            if jql == "id in (7)":
                reply = {"issues": [{"id": "7", "key": "DEMO-1"}], "isLast": True}
            else:
                assert "currentUser()" in jql
                reply = {"issues": [{"key": "DEMO-2"}], "isLast": True}
        elif url.path == "/rest/api/3/issue/DEMO-1/worklog":
            reply = {
                "total": 1,
                "worklogs": [
                    {
                        "id": "tempo",
                        "started": "2026-04-30T23:00:00-0200",
                        "properties": [{"key": "tempo", "value": {"tempo_id": 15}}],
                    },
                ],
            }
        else:
            assert url.path == "/rest/api/3/issue/DEMO-2/worklog"
            reply = {
                "total": 2,
                "worklogs": [
                    {
                        "id": "native",
                        "started": day + "T12:00:00.000+0000",
                        "comment": "Review the patch",
                        "author": {"accountId": "me"},
                    },
                    {
                        "id": "other",
                        "started": day + "T12:00:00.000+0000",
                        "author": {"accountId": "teammate"},
                    },
                ],
            }
        return io.BytesIO(json.dumps(reply).encode())

    monkeypatch.setattr(urllib.request, "urlopen", provider)
    assert worklogs.main(["--day", day]) == (0 if tempo_author else 4)
    assert len(tempo_requests) == 1
    output = capsys.readouterr()
    data = json.loads(output.out)
    assert [row["id"] for row in data["DEMO-2"]["worklogs"]] == ["native"]
    assert data["DEMO-2"]["worklogs"][0]["comment"] == "Review the patch"
    if tempo_author:
        assert data["DEMO-1"]["worklogs"][0]["tempo"]["start_date"] == day
    else:
        assert "DEMO-1" not in data
        assert "incomplete author" in output.err


def test_native_jira_worklog_discovery_paginates(monkeypatch):
    worklogs = load_jira_worklogs()
    tokens = []

    def provider(request, *, timeout):
        token = parse_qs(urlsplit(request.full_url).query).get("nextPageToken")
        tokens.append(token)
        reply = (
            {"issues": [{"key": "DEMO-1"}], "isLast": False, "nextPageToken": "next"}
            if token is None
            else {"issues": [{"key": "DEMO-2"}], "isLast": True}
        )
        return io.BytesIO(json.dumps(reply).encode())

    monkeypatch.setattr(urllib.request, "urlopen", provider)
    assert worklogs._discover_native_worklog_issues(
        "https://jira.example.invalid", "2026-05-01", "Basic synthetic"
    ) == ({"DEMO-1", "DEMO-2"}, False)
    assert tokens == [None, ["next"]]
