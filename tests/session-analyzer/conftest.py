"""Days are local dates, so every test here runs in UTC."""

import time

import pytest


@pytest.fixture(autouse=True)
def utc_days(monkeypatch):
    with monkeypatch.context() as patch:
        patch.setenv("TZ", "UTC")
        time.tzset()
        yield
    time.tzset()
