from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def no_host_of_the_developer(monkeypatch):
    """GH_HOST changes where reports and caches are kept."""
    monkeypatch.delenv("GH_HOST", raising=False)
