"""Keep every test away from the user's real ai-dev-tools config and data."""

from __future__ import annotations

import atexit
import base64
import json
import os
import shutil
import sys
import tempfile

import pytest

_UNSET = (
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "CLAUDE_PLUGIN_DATA",
    "COPILOT_PLUGIN_DATA",
)

# Tools loaded in-process may compute default paths at import time, before any
# fixture runs; point those at a throwaway session home as well.
_SESSION_HOME = tempfile.mkdtemp(prefix="aidt-session-homes-")
atexit.register(shutil.rmtree, _SESSION_HOME, True)
os.environ["AI_DEV_TOOLS_CONFIG_HOME"] = os.path.join(_SESSION_HOME, "config")
os.environ["AI_DEV_TOOLS_DATA_HOME"] = os.path.join(_SESSION_HOME, "share")
for _name in _UNSET:
    os.environ.pop(_name, None)
# Tests that start devtools commands must not inherit the selection or the log
# folder of the devtools/validate run that started them.
for _name in ("DEVTOOLS_RUN", "DEVTOOLS_CHANGED", "DEVTOOLS_BASE", "DEVTOOLS_JOBS"):
    os.environ.pop(_name, None)
os.environ.pop("VALIDATE_PLUGIN_FOLDER", None)
os.environ["DEVTOOLS_STATE"] = os.path.join(_SESSION_HOME, "devtools")


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_runtest_protocol(item):
    """For devtools/mutate, note which test ran a line, in programs that it starts too."""
    settings = os.environ.get("COVERAGE_PROCESS_CONFIG")
    if settings and "DEVTOOLS_MUTATE" in os.environ and "coverage" in sys.modules:
        current = sys.modules["coverage"].Coverage.current()
        if current is not None:
            current.switch_context(item.nodeid)
        values = {**json.loads(base64.b64decode(settings)), "context": item.nodeid}
        packed = base64.b64encode(json.dumps(values).encode()).decode()
        os.environ["COVERAGE_PROCESS_CONFIG"] = packed
    yield


@pytest.fixture
def raw_name(tmp_path):
    """Turn bytes into a file name; None where names must be UTF-8, as on macOS."""
    probe = os.path.join(os.fsencode(str(tmp_path)), b"probe-\xff")
    try:
        os.mkdir(probe)
    except OSError:
        return lambda name: None
    os.rmdir(probe)
    return os.fsdecode


@pytest.fixture(autouse=True)
def isolated_storage_homes(tmp_path_factory, monkeypatch):
    base = tmp_path_factory.mktemp("aidt-homes")
    homes = {
        "AI_DEV_TOOLS_CONFIG_HOME": base / "config",
        "AI_DEV_TOOLS_DATA_HOME": base / "share",
    }
    for name, path in homes.items():
        monkeypatch.setenv(name, str(path))
    for name in _UNSET:
        monkeypatch.delenv(name, raising=False)
    return homes
