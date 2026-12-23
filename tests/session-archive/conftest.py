"""Keep the default harness roots away from the user's real home folder."""

import pytest


@pytest.fixture(autouse=True)
def synthetic_home(tmp_path_factory, monkeypatch):
    # archive.py resolves its default roots when a test loads it.
    monkeypatch.setenv("HOME", str(tmp_path_factory.mktemp("home")))
