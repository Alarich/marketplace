from __future__ import annotations

import os
import sys
from pathlib import Path

HARNESS = Path(__file__).resolve().parent / "harness"
sys.path.insert(0, str(HARNESS))
import clients  # noqa: E402
import run  # noqa: E402


def test_a_client_over_its_limit_fails_alone(tmp_path, monkeypatch, capsys):
    """Its plugins install, but no session ends. The other client's results still show."""
    for name, script in {
        "claude": '[ "$1" = plugin ] || exec sleep 30',
        "copilot": "echo broken; exit 1",
    }.items():
        (tmp_path / name).write_text(f"#!/bin/sh\n{script}\n")
        (tmp_path / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setattr(clients, "LIMIT", 1)
    monkeypatch.setattr(sys, "argv", ["run.py", "claude", "copilot"])
    assert run.main() == 1
    printed = capsys.readouterr().out
    assert "ok: claude: installed" in printed
    for check in ("check_first_session", "check_reminder"):
        assert f"FAILED: claude: {check}: not done after 1 seconds" in printed
    assert "FAILED: copilot: install: " in printed
