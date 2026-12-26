"""Logged hours from Jira and Tempo, read from a small server that pages like them."""

from __future__ import annotations

import base64
import io
import json
import subprocess
import urllib.error
import urllib.request
from email.message import Message
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from topic_sessions import report  # noqa: F401  (puts the plugin on the path)
import jira_worklogs
from topic_time import http_retry, jira

SERVER = "https://jira.example.invalid"
DAY = "2026-05-04"
ME = "account-me"


def basic(login: str, token: str) -> str:
    return "Basic " + base64.b64encode(f"{login}:{token}".encode()).decode()


class Provider:
    """Jira and Tempo, with at most `page` entries in a reply."""

    def __init__(self, page: int = 2):
        self.page = page
        self.worklogs: dict[str, list[dict]] = {}
        self.issues: dict[str, dict] = {}
        self.tempo: list[dict] = []
        self.native: list[str] = []
        self.failures: dict[str, int] = {}
        self.requests: list[tuple[str, dict]] = []

    def log(self, key, number, day, seconds, *, tempo=None, author=ME, comment=""):
        entry = {
            "id": f"{key}/{number}",
            "started": f"{day}T10:00:00.000+0200",
            "timeSpentSeconds": seconds,
            "author": {"accountId": author},
            "comment": comment,
        }
        if tempo is not None:
            entry["properties"] = [
                {"key": "other", "value": {"tempo_id": 1}},
                {"key": "tempo", "value": {"tempo_id": tempo}},
            ]
        self.worklogs.setdefault(key, []).append(entry)

    def log_tempo(self, number, issue, day, *, author=ME, text="", activity=None):
        values = [{"key": "_Activity_", "value": activity}] if activity else []
        self.tempo.append(
            {
                "tempoWorklogId": number,
                "issue": {"id": issue},
                "author": {"accountId": author},
                "startDate": day,
                "startTime": "09:00:00",
                "description": text,
                "billableSeconds": 60 * number,
                "attributes": {"values": values},
            }
        )

    def __call__(self, request, *, timeout):
        url = urlsplit(request.full_url)
        query = {key: values[0] for key, values in parse_qs(url.query).items()}
        self.requests.append((url.path, query))
        is_tempo = url.netloc == "api.tempo.io"
        expected = (
            "Bearer tempo-token" if is_tempo else basic("me@example.invalid", "t")
        )
        assert request.unredirected_hdrs["Authorization"] == expected
        code = self.failures.get(url.path)
        if code:
            raise urllib.error.HTTPError(SERVER, code, "synthetic", Message(), None)
        reply = self.tempo_page(query) if is_tempo else self.jira(url.path, query)
        return io.BytesIO(json.dumps(reply).encode())

    def tempo_page(self, query):
        rows = [
            row
            for row in self.tempo
            if query["from"] <= row["startDate"] <= query["to"]
        ]
        start = int(query["offset"])
        return {"results": rows[start : start + int(query["limit"])]}

    def jira(self, path, query):
        if path.endswith("/myself"):
            return {"accountId": ME}
        if path.endswith("/worklog"):
            rows = self.worklogs[path.split("/")[-2]]
            start = int(query["startAt"])
            page = rows[start : start + min(self.page, int(query["maxResults"]))]
            return {"total": len(rows), "worklogs": page}
        jql = query["jql"]
        if jql.startswith("id in ("):
            wanted = jql[7:-1].split(",")
            rows = [{"id": number, "key": f"DEMO-{number}"} for number in wanted]
        elif jql.startswith("key in ("):
            wanted = jql[8:-1].split(",")
            rows = [self.issues[key] for key in wanted if key in self.issues]
        else:
            assert jql == f'worklogAuthor = currentUser() AND worklogDate = "{DAY}"'
            rows = [{"key": key} for key in self.native]
        start = int(query.get("nextPageToken", 0))
        end = start + min(self.page, int(query["maxResults"]))
        more = {"nextPageToken": str(end)} if end < len(rows) else {"isLast": True}
        return {"issues": rows[start:end], **more}


@pytest.fixture
def provider(monkeypatch):
    server = Provider()
    monkeypatch.setattr(urllib.request, "urlopen", server)
    monkeypatch.setattr(http_retry.time, "sleep", lambda _: None)
    monkeypatch.setattr(jira_worklogs, "TEMPO_BULK_PAGE_SIZE", 2)
    monkeypatch.setenv("JIRA_BASE_URL", SERVER + "/")
    monkeypatch.setenv("JIRA_EMAIL", "me@example.invalid")
    monkeypatch.setenv("JIRA_API_TOKEN", "t")
    monkeypatch.setenv("TEMPO_API_TOKEN", "tempo-token")
    return server


@pytest.fixture
def worklogs(provider, capsys):
    """Run `topic-time worklogs`: exit code, output and messages."""

    def run(*arguments):
        code = jira_worklogs.main(list(arguments))
        captured = capsys.readouterr()
        return code, json.loads(captured.out or "null"), captured.err

    return run


def hours(payload: dict) -> dict:
    return {
        key: sum(entry["timeSpentSeconds"] for entry in issue["worklogs"])
        for key, issue in payload.items()
    }


# --- By issue -----------------------------------------------------------------


def test_every_page_of_an_issues_worklogs_is_read(provider, worklogs):
    for number in range(5):
        provider.log("DEMO-1", number, f"2026-05-0{number + 1}", 60 * 10**number)
    provider.log("DEMO-2", 0, DAY, 30)

    code, out, err = worklogs("--no-tempo", "--issues", "DEMO-1, DEMO-2")

    assert (code, err) == (0, "")
    assert hours(out) == {"DEMO-1": 60 * 11111, "DEMO-2": 30}
    assert {key: issue["total"] for key, issue in out.items()} == {
        "DEMO-1": 5,
        "DEMO-2": 1,
    }
    starts = [query["startAt"] for _, query in provider.requests]
    assert starts == ["0", "2", "4", "0"]


def test_an_issue_named_in_two_spellings_is_listed_once(provider, worklogs):
    provider.log("DEMO-1", 0, DAY, 600)
    code, out, _ = worklogs("--no-tempo", "--issues", "DEMO-1,demo-1")
    assert (code, hours(out)) == (0, {"DEMO-1": 600})


def test_tempo_details_go_to_the_entry_they_belong_to(provider, worklogs):
    provider.log("DEMO-1", 0, "2026-05-01", 600, tempo=11, comment="Working on it")
    provider.log("DEMO-1", 1, "2026-05-02", 600, comment="Code review of the patch")
    provider.log("DEMO-1", 2, "2026-05-03", 600, tempo=13, comment="Working on it")
    provider.log("DEMO-2", 0, "2026-05-05", 600, tempo=15, comment="Working on it")
    provider.log("DEMO-2", 1, "2026-05-04", 600, tempo=99, comment="Working on it")
    provider.log_tempo(11, 1, "2026-05-01", text="Testing the gears", activity="QA")
    provider.log_tempo(12, 1, "2026-05-02", author="someone")
    provider.log_tempo(13, 1, "2026-05-03", text="x")
    provider.log_tempo(14, 1, "2026-05-04")
    provider.log_tempo(15, 2, "2026-05-05", text="Meeting with the team")

    code, out, err = worklogs("--issues", "DEMO-1,DEMO-2")

    assert (code, err) == (0, "")
    first, second, third = out["DEMO-1"]["worklogs"]
    assert first["tempo"] == {
        "description": "Testing the gears",
        "author_account_id": ME,
        "activity": "QA",
        "billable_seconds": 660,
        "start_date": "2026-05-01",
        "start_time": "09:00:00",
    }
    assert "tempo" not in second
    assert third["tempo"]["billable_seconds"] == 780
    fourth, unknown = out["DEMO-2"]["worklogs"]
    assert fourth["tempo"]["billable_seconds"] == 900
    assert "tempo" not in unknown
    # Tempo's text tells the activity, unless it is too short to say anything.
    kinds = [w["classified_activity"] for w in (first, second, third, fourth)]
    assert kinds == ["Testing", "Review", "Implementation", "Meeting"]
    # One range from the first to the last linked entry, in three pages.
    tempo = [query for path, query in provider.requests if path == "/4/worklogs"]
    assert [query["offset"] for query in tempo] == ["0", "2", "4"]
    assert {(query["from"], query["to"]) for query in tempo} == {
        ("2026-05-01", "2026-05-05")
    }


@pytest.mark.parametrize(
    ("days", "asked_from", "said"),
    [(44, "2026-03-22", False), (45, "2026-03-22", True), (200, "2026-03-22", True)],
)
def test_tempo_is_asked_for_the_latest_45_days(
    provider, worklogs, days, asked_from, said
):
    first = jira_worklogs.dt.date(2026, 5, 5) - jira_worklogs.dt.timedelta(days=days)
    provider.log("DEMO-1", 0, first.isoformat(), 600, tempo=1)
    provider.log("DEMO-1", 1, "2026-05-05", 600, tempo=2)

    code, _, err = worklogs("--issues", "DEMO-1")

    ((_, query),) = [r for r in provider.requests if r[0] == "/4/worklogs"]
    assert (query["from"], query["to"]) == (asked_from, "2026-05-05")
    assert ("limited to" in err) is said
    assert code == 0


def test_entries_without_a_tempo_link_need_no_tempo(provider, worklogs):
    provider.log("DEMO-1", 0, DAY, 600)

    code, out, err = worklogs("--issues", "DEMO-1")

    assert (code, hours(out), err) == (0, {"DEMO-1": 600}, "")
    assert all(path != "/4/worklogs" for path, _ in provider.requests)


@pytest.mark.parametrize(
    ("status", "message"),
    [(401, "Tempo auth rejected (401)"), (403, "(403)"), (500, "offset=0: HTTP 500")],
)
def test_jira_hours_survive_a_failing_tempo(provider, worklogs, status, message):
    provider.log("DEMO-1", 0, DAY, 600, tempo=1)
    provider.failures["/4/worklogs"] = status

    code, out, err = worklogs("--issues", "DEMO-1")

    assert (code, hours(out)) == (0, {"DEMO-1": 600})
    assert "tempo" not in out["DEMO-1"]["worklogs"][0]
    assert message in err


def test_a_tempo_range_with_too_many_pages_says_it_is_cut(
    provider, worklogs, monkeypatch
):
    monkeypatch.setattr(jira_worklogs, "TEMPO_BULK_MAX_PAGES", 2)
    for number in range(5):
        provider.log("DEMO-1", number, DAY, 60, tempo=number)
        provider.log_tempo(number, 1, DAY)

    code, out, err = worklogs("--issues", "DEMO-1")

    enriched = ["tempo" in entry for entry in out["DEMO-1"]["worklogs"]]
    assert enriched == [True, True, True, True, False]
    assert (code, "truncated at 2 page(s)" in err) == (0, True)


def test_one_failing_issue_keeps_the_others_and_exits_4(provider, worklogs):
    provider.log("DEMO-1", 0, DAY, 600)
    provider.failures["/rest/api/3/issue/DEMO-2/worklog"] = 500

    code, out, err = worklogs("--no-tempo", "--issues", "DEMO-2,DEMO-1")

    assert (code, hours(out)) == (4, {"DEMO-2": 0, "DEMO-1": 600})
    assert out["DEMO-2"]["error"] == "HTTP 500 on DEMO-2 startAt=0"
    assert "error" not in out["DEMO-1"]
    assert "DEMO-2: HTTP 500" in err


def test_an_entry_that_is_no_entry_makes_the_list_incomplete(provider, worklogs):
    provider.log("DEMO-1", 1, DAY, 600)
    provider.worklogs["DEMO-1"].append("damaged")

    code, payload, _ = worklogs("--issues", "DEMO-1", "--no-tempo")

    assert code == 4
    assert "invalid worklog entry on DEMO-1" in payload["DEMO-1"]["error"]
    assert [w["timeSpentSeconds"] for w in payload["DEMO-1"]["worklogs"]] == [600]


@pytest.mark.parametrize("status", [401, 403])
def test_rejected_credentials_exit_3_without_output(provider, worklogs, status):
    provider.failures["/rest/api/3/issue/DEMO-1/worklog"] = status

    code, out, err = worklogs("--issues", "DEMO-1")

    assert (code, out) == (3, None)
    assert f"auth rejected ({status})" in err


@pytest.mark.parametrize("name", ["JIRA_BASE_URL", "JIRA_EMAIL", "JIRA_API_TOKEN"])
def test_each_missing_credential_is_named(provider, monkeypatch, capsys, name):
    monkeypatch.setenv(name, " ")

    with pytest.raises(SystemExit) as stopped:
        jira_worklogs.main(["--issues", "DEMO-1"])

    assert stopped.value.code == 2
    assert f"missing {name}. " in capsys.readouterr().err
    assert provider.requests == []


# --- By day -------------------------------------------------------------------


def test_a_day_holds_my_hours_of_that_day_and_nobody_elses(provider, worklogs):
    # Through Tempo: Jira gives the service account as author, and may give a
    # different date. Tempo knows both.
    provider.log("DEMO-1", 0, "2026-05-03", 600, tempo=11, author="service")
    provider.log("DEMO-1", 1, DAY, 5000, tempo=12, author="service")
    provider.log("DEMO-1", 2, DAY, 5000, tempo=13, author="service")
    provider.log("DEMO-1", 3, DAY, 40, tempo=14, author="service")
    provider.log_tempo(11, 1, DAY, text="Testing the gears")
    provider.log_tempo(12, 1, DAY, author="someone")
    provider.log_tempo(13, 1, "2026-05-03")
    provider.log_tempo(14, 1, DAY)
    # Straight in Jira.
    provider.native = ["DEMO-7", "DEMO-8", "DEMO-9"]
    provider.log("DEMO-7", 0, DAY, 3)
    provider.log("DEMO-7", 1, DAY, 5000, author="someone")
    provider.log("DEMO-7", 2, "2026-05-05", 5000)
    provider.log("DEMO-8", 0, "2026-05-05", 5000)
    provider.log("DEMO-9", 0, DAY, 1)

    code, out, err = worklogs("--day", DAY)

    assert (code, hours(out)) == (0, {"DEMO-1": 640, "DEMO-7": 3, "DEMO-9": 1})
    assert [issue["total"] for issue in out.values()] == [2, 1, 1]
    assert out["DEMO-1"]["worklogs"][0]["classified_activity"] == "Testing"
    assert "missing" not in err


def test_a_day_says_when_a_tempo_entry_is_not_in_jira(provider, worklogs):
    provider.log("DEMO-1", 0, DAY, 600, tempo=11)
    provider.log_tempo(11, 1, DAY)
    provider.log_tempo(12, 1, DAY)

    code, out, err = worklogs("--day", DAY)

    assert (code, hours(out)) == (4, {"DEMO-1": 600})
    assert "1 discovered Tempo worklog(s) missing from Jira's results" in err


def test_a_day_keeps_the_error_of_an_issue_without_hours(provider, worklogs):
    provider.native = ["DEMO-7", "DEMO-9"]
    provider.failures["/rest/api/3/issue/DEMO-7/worklog"] = 500
    provider.log("DEMO-9", 0, DAY, 60)

    code, out, _ = worklogs("--day", DAY)

    assert (code, hours(out)) == (4, {"DEMO-7": 0, "DEMO-9": 60})
    assert "HTTP 500" in out["DEMO-7"]["error"]


@pytest.mark.parametrize(
    ("path", "status", "code", "message"),
    [
        ("/rest/api/3/myself", 401, 3, "rejected credentials"),
        ("/rest/api/3/myself", 403, 3, "rejected credentials"),
        ("/rest/api/3/myself", 500, 4, "could not resolve"),
        ("/4/worklogs", 500, 4, "Tempo bulk fetch failed: HTTP 500"),
        ("/4/worklogs", 401, 4, "Tempo bulk fetch failed: HTTP 401"),
    ],
)
def test_a_day_without_its_sources_gives_no_hours(
    provider, worklogs, path, status, code, message
):
    provider.failures[path] = status

    found = worklogs("--day", DAY)

    assert found[:2] == (code, None)
    assert message in found[2]


def test_a_day_with_a_failed_search_still_gives_the_tempo_hours(provider, worklogs):
    provider.log("DEMO-1", 0, DAY, 600, tempo=11)
    provider.log_tempo(11, 1, DAY)
    provider.failures["/rest/api/3/search/jql"] = 500

    code, out, err = worklogs("--day", DAY)

    # Neither the key of the Tempo entry nor native entries can be found.
    assert (code, out) == (4, {})
    assert "1 issue ID(s) could not be resolved" in err
    assert "native Jira worklog search was incomplete" in err
    # An issue named by hand needs no search.
    code, out, _ = worklogs("--day", DAY, "--issues", "DEMO-1")
    assert (code, hours(out)) == (4, {"DEMO-1": 600})


# --- Metadata for the report --------------------------------------------------


def issue(key: str, **fields) -> dict:
    return {"key": key, "fields": fields}


def test_metadata_of_every_key_over_batches_and_pages(provider):
    keys = [f"DEMO-{number}" for number in range(1, 121)]
    provider.page = 30
    provider.issues = {key: issue(key, summary=f"about {key}") for key in keys[:-1]}

    found = jira.fetch_jira_metadata(
        [*keys, "not a key"], SERVER, basic("me@example.invalid", "t")
    )

    assert {key: meta["summary"] for key, meta in found.items()} == {
        key: f"about {key}" for key in keys[:-1]
    }
    # 50 keys to a search and 30 issues to a page: 30+20, 30+20 and 19.
    assert len(provider.requests) == 5


def test_metadata_fields(provider):
    entries = [
        {
            "started": f"{DAY}T10:00:00.000+0200",
            "timeSpentSeconds": 90,
            "comment": None,
        },
        {"started": f"{DAY}T11:00:00.000+0200", "timeSpentSeconds": 30},
        "damaged",
    ]
    provider.issues = {
        "DEMO-1": issue(
            "DEMO-1",
            summary="Gears",
            issuetype={"name": "Story"},
            status={"name": "Doing"},
            parent={"key": "DEMO-9"},
            timetracking={"timeSpentSeconds": 7200, "originalEstimateSeconds": 60},
            worklog={"total": 3, "worklogs": entries},
        ),
        "DEMO-2": issue("DEMO-2", worklog={"total": 2, "worklogs": entries}),
        "DEMO-3": issue("DEMO-3", summary=None, status="odd", worklog=None),
    }

    found = jira.fetch_jira_metadata(
        list(provider.issues), SERVER, basic("me@example.invalid", "t")
    )

    first = found["DEMO-1"]
    assert [entry["timeSpentSeconds"] for entry in first.pop("worklogs")] == [90, 30]
    assert first == {
        "summary": "Gears",
        "issuetype": "Story",
        "status": "Doing",
        "parent": "DEMO-9",
        "timeSpentSeconds": 7200,
        "originalEstimateSeconds": 60,
        "worklog_total": 3,
        "worklog_truncated": True,
    }
    assert found["DEMO-2"]["worklog_truncated"] is False
    assert found["DEMO-2"]["parent"] is None
    assert found["DEMO-3"] == {
        "summary": "",
        "issuetype": None,
        "status": None,
        "parent": None,
        "timeSpentSeconds": 0,
        "originalEstimateSeconds": None,
        "worklog_total": 0,
        "worklog_truncated": False,
        "worklogs": [],
    }


# --- Subtasks from the jira command -------------------------------------------


@pytest.fixture
def jira_command(tmp_path, monkeypatch):
    """A `jira` command that answers a search for a parent with a shell body."""

    def install(**answers):
        cases = "\n".join(
            f'"parent = {key.replace("_", "-")}") {body} ;;'
            for key, body in answers.items()
        )
        command = tmp_path / "jira"
        command.write_text(
            f'#!/bin/sh\n[ "$1 $2 $3" = "issue list --jql" ] || exit 9\n'
            f'case "$4" in\n{cases}\n*) exit 8 ;;\nesac\n'
        )
        command.chmod(0o755)
        monkeypatch.setenv("PATH", str(tmp_path))

    return install


def test_a_key_brings_in_its_subtasks_once(jira_command, capsys):
    jira_command(
        DEMO_1="echo KEY; echo DEMO-2; echo 'DEMO-3  text'; echo",
        DEMO_2="echo 'No result found' >&2; exit 1",
    )
    parents: dict[str, str] = {}

    found = jira.expand_jira_parents(["gears", "demo-1", "DEMO-2", "Demo-1"], parents)

    assert found == ["gears", "demo-1", "DEMO-2", "DEMO-3"]
    assert parents == {"demo-2": "demo-1", "demo-3": "demo-1"}
    err = capsys.readouterr().err
    assert "Expanded DEMO-1" in err
    assert "DEMO-2" not in err  # having no subtasks is no failure


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("echo KEY; echo DEMO-2; echo 'no login' >&2; exit 1", "  no login"),
        ("echo KEY; echo 'demo two'", "returned 1 rows for DEMO-1"),
    ],
)
def test_a_failed_expansion_says_so_and_keeps_the_key(
    jira_command, capsys, body, message
):
    jira_command(DEMO_1=body, OPS_1="echo KEY; echo OPS-2")
    parents: dict[str, str] = {}

    found = jira.expand_jira_parents(["DEMO-1", "OPS-1"], parents)

    assert found == ["DEMO-1", "OPS-1", "OPS-2"]
    assert parents == {"ops-2": "ops-1"}
    assert message in capsys.readouterr().err


def test_a_slow_or_missing_command_keeps_the_keys(
    jira_command, monkeypatch, tmp_path, capsys
):
    jira_command()

    def hang(command, **options):
        raise subprocess.TimeoutExpired(command, options["timeout"])

    with monkeypatch.context() as patch:
        patch.setattr(jira.subprocess, "run", hang)
        assert jira.expand_jira_parents(["DEMO-1"]) == ["DEMO-1"]
    assert "could not run for DEMO-1" in capsys.readouterr().err

    (tmp_path / "jira").unlink()
    assert jira.expand_jira_parents(["DEMO-1", "gears"]) == ["DEMO-1", "gears"]
    assert "not installed" in capsys.readouterr().err
    assert jira.expand_jira_parents(["gears"]) == ["gears"]
    assert capsys.readouterr().err == ""


# --- The report asks its own worklogs command ---------------------------------


@pytest.mark.parametrize(
    ("code", "stdout", "stderr", "kept", "message"),
    [
        (0, '{"DEMO-1": {"total": 1}}', "", {"DEMO-1": {"total": 1}}, ""),
        (
            4,
            '{"DEMO-1": {"total": 1}, "DEMO-2": {"error": "HTTP 500"}}',
            "\nDEMO-2: HTTP 500\n",
            {"DEMO-1": {"total": 1}, "DEMO-2": {"error": "HTTP 500"}},
            "exit=4, 1 key(s) returned good data",
        ),
        (3, "", "auth rejected", {}, "  auth rejected"),
        (0, "no JSON", "", {}, "returned non-JSON"),
    ],
)
def test_full_worklogs_keep_what_could_be_fetched(
    monkeypatch, capsys, tmp_path, code, stdout, stderr, kept, message
):
    commands = []

    def run(command, **_):
        commands.append(command[1:])
        return SimpleNamespace(returncode=code, stdout=stdout, stderr=stderr)

    monkeypatch.setattr(jira.subprocess, "run", run)
    config = tmp_path / "config.json"
    monkeypatch.setattr(jira, "_WORKLOGS_CONFIG_PATH", config)

    assert jira.fetch_full_worklogs(["DEMO-1", "DEMO-2"]) == kept

    err = capsys.readouterr().err
    assert message in err
    assert bool(err) == bool(message)
    selected = ["--no-tempo", "--issues", "DEMO-1,DEMO-2"]
    assert commands == [["worklogs", "--config", str(config), *selected]]
    assert jira.fetch_full_worklogs([]) == {}
    assert len(commands) == 1
