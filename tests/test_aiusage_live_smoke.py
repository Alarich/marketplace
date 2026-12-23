from pathlib import Path
import shutil
import subprocess

import pytest

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def smoke_item(tmp_path):
    for directory in ("devtools/smoke.d", "devtools/lib", "aiusage/bin"):
        (tmp_path / directory).mkdir(parents=True)
    for path in ("devtools/smoke.d/10-aiusage", "devtools/lib/smoke-live.sh"):
        shutil.copy2(REPO / path, tmp_path / path)
    tool = tmp_path / "aiusage/bin/aiusage"
    tool.write_text(
        """#!/usr/bin/env bash
printf '%s\n' "$*" >>"$CALLS"
case "$1" in
  doctor) exit 0 ;;
  sync)
    if [[ "$SYNC_STATUS" -ne 0 ]]; then
      echo "synthetic collection diagnostic" >&2
    fi
    exit "$SYNC_STATUS"
    ;;
  report)
    if [[ "$REPORT_STATUS" -ne 0 ]]; then
      echo "synthetic report failed" >&2
      exit "$REPORT_STATUS"
    fi
    printf '%s\n' "$REPORT_TEXT"
    exit 0
    ;;
esac
exit 2
""",
        encoding="utf-8",
    )
    tool.chmod(0o755)
    return tmp_path


def run_smoke(smoke_item, monkeypatch, sync_status, report_status=0, report_text=None):
    calls = smoke_item / "calls"
    monkeypatch.setenv("CALLS", str(calls))
    monkeypatch.setenv("SYNC_STATUS", str(sync_status))
    monkeypatch.setenv("REPORT_STATUS", str(report_status))
    monkeypatch.setenv(
        "REPORT_TEXT",
        "Window total  2.00\n=== aiusage 7-day report: example window ==="
        if report_text is None
        else report_text,
    )
    result = subprocess.run(
        ["bash", str(smoke_item / "devtools/smoke.d/10-aiusage")],
        text=True,
        capture_output=True,
        check=False,
    )
    return result, calls.read_text(encoding="utf-8").splitlines()


@pytest.mark.parametrize("sync_status", [0, 3])
def test_aiusage_live_smoke_reports_after_successful_collection(
    smoke_item, monkeypatch, sync_status
):
    result, calls = run_smoke(smoke_item, monkeypatch, sync_status)
    assert result.returncode == 0
    assert calls == ["doctor", "sync", "report --no-sync"]
    assert ("warning:" in result.stderr) == (sync_status == 3)
    assert "synthetic collection diagnostic" not in result.stderr
    assert ("NUL-only lines" in result.stderr) == (sync_status == 3)


@pytest.mark.parametrize("sync_status", [1, 2, 4])
def test_aiusage_live_smoke_stops_on_other_sync_failures(
    smoke_item, monkeypatch, sync_status
):
    result, calls = run_smoke(smoke_item, monkeypatch, sync_status)
    assert result.returncode == 1
    assert calls == ["doctor", "sync"]
    assert f"FAILED: sync (exit {sync_status})" in result.stdout
    assert "synthetic collection diagnostic" in result.stderr


def test_aiusage_live_smoke_fails_on_report_error(smoke_item, monkeypatch):
    result, calls = run_smoke(smoke_item, monkeypatch, 3, report_status=1)
    assert result.returncode == 1
    assert calls == ["doctor", "sync", "report --no-sync"]
    assert "synthetic report failed" in result.stderr


@pytest.mark.parametrize(
    ("sync_status", "report_text", "expected_status"),
    [
        (0, "", 1),
        (0, "unexpected text", 1),
        (3, "=== aiusage 7-day report: header only ===", 1),
        (0, "no data yet — run `aiusage sync` first", 0),
        (3, "no data yet — run `aiusage sync` first", 1),
    ],
)
def test_aiusage_live_smoke_validates_report_contents(
    smoke_item, monkeypatch, sync_status, report_text, expected_status
):
    result, _ = run_smoke(smoke_item, monkeypatch, sync_status, report_text=report_text)
    assert result.returncode == expected_status
