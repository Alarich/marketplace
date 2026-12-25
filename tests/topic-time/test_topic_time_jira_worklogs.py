from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
JIRA_WORKLOGS = ROOT / "topic-time" / "jira_worklogs.py"
TOPIC_TIME = ROOT / "topic-time" / "bin" / "topic-time"
sys.path.insert(0, str(ROOT / "topic-time"))


def load_topic_jira():
    spec = importlib.util.spec_from_file_location(
        "topic_time_jira", ROOT / "topic-time" / "topic_time" / "jira.py"
    )
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def load_jira_worklogs():
    spec = importlib.util.spec_from_file_location(
        "topic_time_jira_worklogs", JIRA_WORKLOGS
    )
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def clean_jira_env(monkeypatch):
    for name in ("JIRA_BASE_URL", "JIRA_EMAIL", "JIRA_API_TOKEN"):
        monkeypatch.delenv(name, raising=False)


def test_jira_metadata_preserves_worklog_comment_text(monkeypatch):
    jira = load_topic_jira()

    def fake_get(_server, _path, _auth_header, _params=None):
        return {
            "issues": [
                {
                    "key": "DEMO-1",
                    "fields": {
                        "summary": "Synthetic task",
                        "issuetype": {"name": "Task"},
                        "status": {"name": "Done"},
                        "timetracking": {"timeSpentSeconds": 60},
                        "worklog": {
                            "total": 1,
                            "worklogs": [
                                {
                                    "started": "2026-02-03T10:00:00.000+0000",
                                    "timeSpent": "1m",
                                    "timeSpentSeconds": 60,
                                    "comment": {
                                        "type": "doc",
                                        "content": [
                                            {
                                                "type": "paragraph",
                                                "content": [
                                                    {
                                                        "type": "text",
                                                        "text": "public",
                                                    },
                                                    {
                                                        "type": "text",
                                                        "text": "note",
                                                    },
                                                ],
                                            }
                                        ],
                                    },
                                }
                            ],
                        },
                    },
                }
            ]
        }

    monkeypatch.setattr(jira, "_jira_get", fake_get)

    metadata = jira.fetch_jira_metadata(
        ["DEMO-1"], "https://jira.example.invalid", "auth"
    )

    assert metadata["DEMO-1"]["worklogs"][0]["comment_text"] == "public note"


def test_jira_worklogs_requires_original_env_names(monkeypatch):
    jira_worklogs = load_jira_worklogs()
    clean_jira_env(monkeypatch)
    monkeypatch.setenv("JIRA_API_TOKEN", "token")

    try:
        jira_worklogs._resolve_auth_config()
    except SystemExit as exc:
        assert exc.code == 2
    else:
        raise AssertionError("incomplete Jira env unexpectedly resolved")


def test_topic_time_worklogs_subcommand_validates_selectors_before_env(monkeypatch):
    clean_jira_env(monkeypatch)

    result = subprocess.run(
        [str(TOPIC_TIME), "worklogs", "--issues", "not-an-issue"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 2
    assert "invalid issue key" in result.stderr
    assert "JIRA_BASE_URL" not in result.stderr


def test_topic_time_worklogs_subcommand_rejects_day_no_tempo(monkeypatch):
    clean_jira_env(monkeypatch)

    result = subprocess.run(
        [str(TOPIC_TIME), "worklogs", "--day", "2026-05-01", "--no-tempo"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 2
    assert "--day is incompatible with --no-tempo" in result.stderr


def test_topic_time_worklogs_subcommand_requires_tempo_for_day(monkeypatch):
    clean_jira_env(monkeypatch)
    monkeypatch.setenv("JIRA_BASE_URL", "https://jira.example.invalid/")
    monkeypatch.setenv("JIRA_EMAIL", "person@example.invalid")
    monkeypatch.setenv("JIRA_API_TOKEN", "token")
    monkeypatch.delenv("TEMPO_API_TOKEN", raising=False)

    result = subprocess.run(
        [str(TOPIC_TIME), "worklogs", "--day", "2026-05-01"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 2
    assert "requires TEMPO_API_TOKEN" in result.stderr
    assert "jira.example" not in result.stderr
    assert "person@example" not in result.stderr


def test_topic_time_worklogs_help_is_discoverable():
    top = subprocess.run(
        [str(TOPIC_TIME), "--help"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
    )
    sub = subprocess.run(
        [str(TOPIC_TIME), "worklogs", "--help"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
    )

    assert "worklogs" in top.stdout
    assert "--issues" in sub.stdout
    assert "--day" in sub.stdout
    assert "--no-tempo" in sub.stdout
    assert "JIRA_BASE_URL" in sub.stdout


def test_jira_worklogs_resolves_original_env_names(monkeypatch):
    jira_worklogs = load_jira_worklogs()
    clean_jira_env(monkeypatch)
    monkeypatch.setenv("JIRA_BASE_URL", "https://jira.example.invalid/")
    monkeypatch.setenv("JIRA_EMAIL", "person@example.invalid")
    monkeypatch.setenv("JIRA_API_TOKEN", "token")

    assert jira_worklogs._resolve_auth_config() == (
        "https://jira.example.invalid",
        "person@example.invalid",
        "token",
    )


def test_worklogs_preserve_partial_results_on_read_failure_or_premature_end(
    monkeypatch,
):
    worklogs = load_jira_worklogs()

    for failure in (
        TimeoutError("synthetic read timeout"),
        {"total": 2, "worklogs": []},
    ):

        def fake_page(_server, _key, start_at, _auth):
            if start_at == 0:
                return {"total": 2, "worklogs": [{"id": "1"}]}
            if isinstance(failure, TimeoutError):  # noqa: B023
                raise failure  # noqa: B023
            return failure  # noqa: B023

        monkeypatch.setattr(worklogs, "_fetch_page", fake_page)
        result = worklogs.fetch_all_worklogs(
            "https://jira.example.invalid", "DEMO-1", "auth"
        )
        assert "error" in result
        assert [row["id"] for row in result["worklogs"]] == ["1"]


def test_jira_metadata_follows_page_token_and_flags_short_embedded_history(monkeypatch):
    jira = load_topic_jira()
    tokens = []

    def fake_get(_server, _path, _auth, params):
        token = params.get("nextPageToken")
        tokens.append(token)
        if token is None:
            return {"issues": [{"key": "DEMO-1"}], "nextPageToken": "more"}
        return {
            "issues": [
                {"key": "DEMO-2", "fields": {"worklog": {"total": 2, "worklogs": [{}]}}}
            ],
            "isLast": True,
        }

    monkeypatch.setattr(jira, "_jira_get", fake_get)
    result = jira.fetch_jira_metadata(["DEMO-1", "DEMO-2"], "unused", "auth")
    assert tokens == [None, "more"]
    assert set(result) == {"DEMO-1", "DEMO-2"}
    assert result["DEMO-2"]["worklog_truncated"] is True


def test_jira_expansion_survives_missing_executable_interpreter(monkeypatch, capsys):
    jira = load_topic_jira()
    monkeypatch.setattr(jira.shutil, "which", lambda name: "/synthetic/jira")

    def fail(*args, **kwargs):
        raise FileNotFoundError("missing interpreter")

    monkeypatch.setattr(jira.subprocess, "run", fail)
    assert jira.expand_jira_parents(["DEMO-1"]) == ["DEMO-1"]
    assert "could not run" in capsys.readouterr().err


def test_topic_time_worklogs_rejects_impossible_calendar_date(monkeypatch):
    clean_jira_env(monkeypatch)
    result = subprocess.run(
        [str(TOPIC_TIME), "worklogs", "--day", "2026-02-30"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 2
    assert "--day must be YYYY-MM-DD" in result.stderr
