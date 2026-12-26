"""The archive that tests with synthetic sessions share."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from topic_sessions import PRICES, report


@pytest.fixture
def archive(tmp_path, monkeypatch) -> Path:
    """An empty archive that `report` reads, with PRICES and no analyzer data."""
    root = tmp_path / "archive"
    (root / "hosts").mkdir(parents=True)
    prices = tmp_path / "prices.json"
    prices.write_text(json.dumps({"models": PRICES}), encoding="utf-8")
    temporary = tmp_path / "temporary"
    temporary.mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(temporary))
    monkeypatch.setattr(report, "ARCHIVE_ROOT", root)
    monkeypatch.setattr(report, "DATA_DIR", tmp_path / "no-analyzer")
    monkeypatch.setattr(report, "PRICING_PATH", prices)
    monkeypatch.setattr(report, "_PRICING_CACHE", None)
    monkeypatch.setattr(report, "ENABLED_HARNESSES", None)
    monkeypatch.setattr(report, "DEBUG", False)
    return root


@pytest.fixture
def jira(monkeypatch):
    """Turn Jira on with this metadata and no request to anyone."""

    def install(metadata, subtasks=(), full=None):
        def expand(keywords, parents):
            for parent, child in subtasks:
                parents[child.lower()] = parent.lower()
            return [*keywords, *(child for _, child in subtasks)]

        asked = []

        def fetch_full(keys):
            asked.append(keys)
            return full

        monkeypatch.setattr(report, "expand_jira_parents", expand)
        monkeypatch.setattr(
            report, "_read_jira_config", lambda: ("https://jira.example.invalid", "me")
        )
        monkeypatch.setattr(report, "_read_jira_token", lambda: "token")
        monkeypatch.setattr(report, "fetch_jira_metadata", lambda *_: metadata)
        monkeypatch.setattr(report, "fetch_full_worklogs", fetch_full)
        return asked

    return install
