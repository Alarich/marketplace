"""Request counts and back-off of the Jira and Tempo clients."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from email.message import Message
from email.utils import format_datetime
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from test_topic_time_jira_worklogs import load_jira_worklogs, load_topic_jira
from topic_time import http_retry

SERVER = "https://jira.example.invalid"


def http_error(code, headers=None):
    message = Message()
    for name, value in (headers or {}).items():
        message[name] = value
    return urllib.error.HTTPError(SERVER, code, "synthetic", message, io.BytesIO())


@pytest.fixture
def waits(monkeypatch):
    slept = []
    monkeypatch.setattr(http_retry, "_waited", 0.0)
    monkeypatch.setattr(http_retry.time, "sleep", slept.append)
    return slept


@pytest.fixture
def serve(monkeypatch, waits):
    """Answer requests with `reply(url)`: a JSON value or an exception."""

    def install(reply):
        urls = []

        def urlopen(request, *, timeout):
            urls.append(request.full_url)
            answer = reply(urlsplit(request.full_url))
            if isinstance(answer, Exception):
                raise answer
            return io.BytesIO(json.dumps(answer).encode())

        monkeypatch.setattr(urllib.request, "urlopen", urlopen)
        return urls

    return install


def batch_ids(url):
    jql = parse_qs(url.query)["jql"][0]
    return [
        int(iid) for iid in jql.removeprefix("id in (").removesuffix(")").split(",")
    ]


def issue_row(iid):
    return {"id": str(iid), "key": f"DEMO-{iid}"}


def resolve(ids):
    return load_jira_worklogs()._resolve_issue_ids_to_keys(SERVER, ids, "synthetic")


def test_issue_ids_resolve_in_paged_batches(serve):
    def reply(url):
        ids = batch_ids(url)
        if len(ids) < 100:
            return {"issues": [issue_row(iid) for iid in ids], "isLast": True}
        if "nextPageToken" in parse_qs(url.query):
            return {"issues": [issue_row(iid) for iid in ids[60:]], "isLast": True}
        rows = [issue_row(iid) for iid in reversed(ids[:60])]
        return {"issues": rows, "isLast": False, "nextPageToken": "more"}

    urls = serve(reply)
    ids = list(range(1, 121))
    assert resolve(ids) == ([f"DEMO-{iid}" for iid in ids], [])
    assert len(urls) == 3


@pytest.mark.parametrize("rejected", [False, True])
def test_ids_missing_from_a_batch_are_looked_up_then_failed(serve, rejected):
    def reply(url):
        if url.path.endswith("/search/jql"):
            return http_error(400) if rejected else {"issues": [], "isLast": True}
        iid = int(url.path.rsplit("/", 1)[1])
        return http_error(404) if iid == 2 else issue_row(iid)

    urls = serve(reply)
    assert resolve([1, 2, 3]) == (["DEMO-1", "DEMO-3"], [2])
    assert len(urls) == 4


@pytest.mark.parametrize("failure", [http_error(500), TimeoutError(), {"issues": 1}])
def test_failed_batch_page_keeps_found_ids_without_more_requests(serve, failure):
    def reply(url):
        if "nextPageToken" in parse_qs(url.query):
            return failure
        return {"issues": [issue_row(1)], "nextPageToken": "more"}

    urls = serve(reply)
    assert resolve([1, 2]) == (["DEMO-1"], [2])
    assert len(urls) == 2


def test_every_client_retries_after_the_requested_wait(serve, waits):
    worklogs = load_jira_worklogs()
    limited = set()

    def reply(url):
        kind = (url.path, url.query)
        if kind not in limited:
            limited.add(kind)
            return http_error(429 if len(limited) % 2 else 503, {"Retry-After": "3"})
        return {
            "accountId": "me",
            "key": "DEMO-1",
            "issues": [issue_row(1)],
            "isLast": True,
            "results": [],
            "total": 0,
            "worklogs": [],
        }

    serve(reply)
    day = "2026-05-01"
    assert load_topic_jira()._jira_get(SERVER, "/test", "synthetic")["total"] == 0
    assert worklogs._fetch_my_account_id(SERVER, "synthetic") == "me"
    assert worklogs._discover_tempo_worklogs(day, "me", "synthetic")[2] is False
    assert (
        worklogs._discover_native_worklog_issues(SERVER, day, "synthetic")[1] is False
    )
    assert resolve([1]) == (["DEMO-1"], [])
    assert worklogs._fetch_issue_key(SERVER, 1, "synthetic") == "DEMO-1"
    assert "error" not in worklogs.fetch_all_worklogs(SERVER, "DEMO-1", "synthetic")
    assert worklogs.fetch_tempo_worklogs_bulk(day, "2026-05-02", "synthetic") == {}
    assert waits == [3.0] * 8


def test_backoff_without_a_usable_header_grows_and_stops(serve, waits):
    urls = serve(lambda _url: http_error(503, {"Retry-After": "soon"}))
    result = load_jira_worklogs().fetch_all_worklogs(SERVER, "DEMO-1", "synthetic")
    assert "HTTP 503" in result["error"]
    assert len(urls) == http_retry.MAX_ATTEMPTS
    for attempt, wait in enumerate(waits):
        assert 2**attempt / 2 <= wait <= 2**attempt


def test_waits_are_capped_per_run_and_overlong_requests_are_not_retried(serve, waits):
    worklogs = load_jira_worklogs()
    urls = serve(lambda _url: http_error(429, {"Retry-After": "14"}))
    for _ in range(3):
        assert "HTTP 429" in worklogs.fetch_all_worklogs(SERVER, "DEMO-1", "x")["error"]
    assert waits == [14.0, 14.0]
    assert len(urls) == 5
    assert sum(waits) <= http_retry.MAX_TOTAL_WAIT

    http_retry._waited = 0.0
    urls = serve(lambda _url: http_error(429, {"Retry-After": "60"}))
    assert "HTTP 429" in worklogs.fetch_all_worklogs(SERVER, "DEMO-1", "x")["error"]
    assert len(urls) == 1


def test_retry_after_accepts_dates_and_rejects_nonsense():
    parse = http_retry._retry_after_seconds
    soon = datetime.now(timezone.utc) + timedelta(seconds=10)
    wait = parse(format_datetime(soon, usegmt=True))
    assert wait is not None and 8 <= wait <= 10
    assert parse("Wed, 01 Jan 2020 00:00:00 GMT") == 0
    assert parse("-5") == 0
    for value in (None, "", "nan", "inf", "soon"):
        assert parse(value) is None


def test_report_fallback_skips_tempo_and_outlasts_the_backoff(monkeypatch):
    jira = load_topic_jira()
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs["timeout"]))
        return SimpleNamespace(returncode=0, stdout="{}", stderr="")

    monkeypatch.setattr(jira.subprocess, "run", run)
    assert jira.fetch_full_worklogs(["DEMO-1"]) == {}
    command, timeout = calls[0]
    assert "--no-tempo" in command
    assert timeout >= jira.SUBPROCESS_TIMEOUT + http_retry.MAX_TOTAL_WAIT


def test_repeated_issue_is_fetched_once(serve, monkeypatch, capsys):
    monkeypatch.setenv("JIRA_BASE_URL", SERVER)
    monkeypatch.setenv("JIRA_EMAIL", "dev@example.invalid")
    monkeypatch.setenv("JIRA_API_TOKEN", "synthetic")
    urls = serve(lambda _url: {"total": 0, "worklogs": []})
    arguments = ["--no-tempo", "--issues", "DEMO-1,DEMO-2,DEMO-1"]
    assert load_jira_worklogs().main(arguments) == 0
    assert list(json.loads(capsys.readouterr().out)) == ["DEMO-1", "DEMO-2"]
    assert len(urls) == 2
