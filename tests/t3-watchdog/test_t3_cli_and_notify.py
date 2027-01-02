"""Tests for t3_watchdog.t3_cli and t3_watchdog.notify."""

from __future__ import annotations

import json
import subprocess

import pytest
import watchdog_test_helpers  # noqa: F401
from t3_watchdog import notify, t3_cli


def test_notify_payload_and_delivery(tmp_path, monkeypatch):
    assert notify.send_notice("hi", command=None) == (False, "no_notifier")
    payload = notify.build_payload("x" * 2000, thread_id="env:t-1")
    assert len(payload["text"]) <= notify.MAX_TEXT_CHARS
    assert payload["thread"] == "env:t-1"
    assert notify.build_payload("")["text"] == "t3-watchdog notification"
    assert "thread" not in notify.build_payload("hi", thread_id="bad id!")

    ok_bin = tmp_path / "ok.py"
    ok_bin.write_text(
        '#!/usr/bin/env python3\nprint(\'{"status":"ok"}\')\n', encoding="utf-8"
    )
    ok_bin.chmod(0o755)
    assert notify.send_notice("alert", command=[str(ok_bin)]) == (True, "ok")

    bad_bin = tmp_path / "bad.py"
    bad_bin.write_text(
        '#!/usr/bin/env python3\nprint(\'{"status":"err"}\')\n', encoding="utf-8"
    )
    bad_bin.chmod(0o755)
    assert notify.send_notice("alert", command=[str(bad_bin)]) == (False, "status:err")

    raw_bin = tmp_path / "raw.py"
    raw_bin.write_text("#!/usr/bin/env python3\nprint('not-json')\n", encoding="utf-8")
    raw_bin.chmod(0o755)
    assert notify.send_notice("alert", command=[str(raw_bin)]) == (
        False,
        "invalid_json",
    )

    fail_bin = tmp_path / "fail.py"
    fail_bin.write_text(
        "#!/usr/bin/env python3\nraise SystemExit(3)\n", encoding="utf-8"
    )
    fail_bin.chmod(0o755)
    assert notify.send_notice("alert", command=[str(fail_bin)]) == (False, "exit:3")

    def raise_timeout(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, 1)

    monkeypatch.setattr(notify.subprocess, "run", raise_timeout)
    assert notify.send_notice("alert", command=["cmd"]) == (False, "timeout")

    def raise_os(cmd, **kwargs):
        raise OSError(2, "missing")

    monkeypatch.setattr(notify.subprocess, "run", raise_os)
    assert notify.send_notice("alert", command=["cmd"]) == (False, "os_error:2")


def test_t3_cli_wrappers_and_errors(tmp_path, monkeypatch):
    def fake_run(cmd, **kwargs):
        if "list" in cmd:
            return subprocess.CompletedProcess(
                cmd, 0, stdout=json.dumps([{"threadId": "t1"}]), stderr=""
            )
        if "show" in cmd:
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout=json.dumps({"thread": {"status": "running"}, "messages": []}),
                stderr="",
            )
        if "configure" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="{}", stderr="")
        if "start" in cmd:
            return subprocess.CompletedProcess(
                cmd, 0, stdout=json.dumps({"threadId": "d1"}), stderr=""
            )
        if "send" in cmd:
            return subprocess.CompletedProcess(
                cmd, 0, stdout=json.dumps({"ok": True}), stderr=""
            )
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="unknown")

    fake_bin = tmp_path / "t3"
    fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    fake_bin.chmod(0o755)
    monkeypatch.setattr(t3_cli.subprocess, "run", fake_run)

    assert t3_cli.list_threads("/p", t3_bin=str(fake_bin)) == [{"threadId": "t1"}]
    shown = t3_cli.show_thread("t1", t3_bin=str(fake_bin))
    assert t3_cli.is_busy(shown) is True
    assert t3_cli.is_busy({}) is False
    assert (
        t3_cli.configure_thread("t1", "p", "m", options=["k=v"], t3_bin=str(fake_bin))
        == {}
    )
    assert t3_cli.start_driver_thread(
        "/p",
        "Title",
        "Body",
        provider="p",
        model="m",
        options=["k=v"],
        t3_bin=str(fake_bin),
    ) == {"threadId": "d1"}
    assert t3_cli.send_message("d1", "msg", t3_bin=str(fake_bin)) == {"ok": True}

    def raise_timeout(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, 1)

    monkeypatch.setattr(t3_cli.subprocess, "run", raise_timeout)
    with pytest.raises(t3_cli.Unsure):
        t3_cli.send_message("d1", "msg", t3_bin=str(fake_bin))
    with pytest.raises(t3_cli.Unavailable):
        t3_cli.list_threads("/p", t3_bin=str(fake_bin))

    def fake_gone(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="Thread not found")

    monkeypatch.setattr(t3_cli.subprocess, "run", fake_gone)
    with pytest.raises(t3_cli.Gone):
        t3_cli.send_message("missing", "msg", t3_bin=str(fake_bin))
    with pytest.raises(t3_cli.Gone):
        t3_cli.show_thread("missing", t3_bin=str(fake_bin))

    # Relative t3_bin resolves to absolute path; t3_home sets T3CODE_HOME in env.
    monkeypatch.chdir(tmp_path)
    assert t3_cli.program("./t3") == str(fake_bin.resolve())
    seen_env: dict = {}

    def capture_env(cmd, **kwargs):
        seen_env.clear()
        seen_env.update(kwargs.get("env") or {})
        return subprocess.CompletedProcess(cmd, 0, stdout="[]", stderr="")

    monkeypatch.setattr(t3_cli.subprocess, "run", capture_env)
    t3_cli.list_threads("/p", t3_bin="./t3", t3_home=tmp_path / "custom-t3")
    assert seen_env.get("T3CODE_HOME") == str(tmp_path / "custom-t3")

    def fake_refused(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="bad request")

    monkeypatch.setattr(t3_cli.subprocess, "run", fake_refused)
    with pytest.raises(t3_cli.Unsure):
        t3_cli.send_message("d1", "msg", t3_bin=str(fake_bin))
    with pytest.raises(t3_cli.Refused):
        t3_cli.start_driver_thread(
            "/p", "t", "b", provider="p", model="m", t3_bin=str(fake_bin)
        )

    def fake_offline(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr=t3_cli.NO_SERVER)

    monkeypatch.setattr(t3_cli.subprocess, "run", fake_offline)
    with pytest.raises(t3_cli.Unavailable):
        t3_cli.list_threads("/p", t3_bin=str(fake_bin))

    def fake_no_proj(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr=t3_cli.NO_PROJECT)

    monkeypatch.setattr(t3_cli.subprocess, "run", fake_no_proj)
    with pytest.raises(t3_cli.Gone):
        t3_cli.list_threads("/missing", t3_bin=str(fake_bin))

    with pytest.raises(t3_cli.Unavailable):
        t3_cli.program(str(tmp_path / "missing-t3"))

    def fake_bad_json(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 0, stdout="not-json", stderr="")

    monkeypatch.setattr(t3_cli.subprocess, "run", fake_bad_json)
    with pytest.raises(t3_cli.Unavailable):
        t3_cli.list_threads("/p", t3_bin=str(fake_bin))
    with pytest.raises(t3_cli.Unavailable):
        t3_cli.show_thread("t1", t3_bin=str(fake_bin))
    assert t3_cli.configure_thread("t1", "p", "m", t3_bin=str(fake_bin)) == {"ok": True}
    with pytest.raises(t3_cli.Unsure):
        t3_cli.start_driver_thread(
            "/p", "t", "b", provider="p", model="m", t3_bin=str(fake_bin)
        )
    with pytest.raises(t3_cli.Unsure):
        t3_cli.send_message("t1", "b", t3_bin=str(fake_bin))

    def fake_bad_shape(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 0, stdout="[]", stderr="")

    monkeypatch.setattr(t3_cli.subprocess, "run", fake_bad_shape)
    with pytest.raises(t3_cli.Unavailable):
        t3_cli.show_thread("t1", t3_bin=str(fake_bin))
    with pytest.raises(t3_cli.Unsure):
        t3_cli.start_driver_thread(
            "/p", "t", "b", provider="p", model="m", t3_bin=str(fake_bin)
        )
    with pytest.raises(t3_cli.Unsure):
        t3_cli.send_message("t1", "b", t3_bin=str(fake_bin))

    def fake_sig(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, -9, stdout="", stderr="")

    monkeypatch.setattr(t3_cli.subprocess, "run", fake_sig)
    with pytest.raises(t3_cli.Unsure):
        t3_cli.send_message("t1", "b", t3_bin=str(fake_bin))
    with pytest.raises(t3_cli.Unavailable):
        t3_cli.list_threads("/p", t3_bin=str(fake_bin))

    def raise_os(cmd, **kwargs):
        raise OSError(2, "no file")

    monkeypatch.setattr(t3_cli.subprocess, "run", raise_os)
    with pytest.raises(t3_cli.Refused):
        t3_cli.start_driver_thread(
            "/p", "t", "b", provider="p", model="m", t3_bin=str(fake_bin)
        )
    with pytest.raises(t3_cli.Unavailable):
        t3_cli.list_threads("/p", t3_bin=str(fake_bin))
