from __future__ import annotations

import argparse
import contextlib
import gzip
import io
import hashlib
import http.client
import importlib.machinery
import importlib.util
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.request
import urllib.response
from email.message import Message
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
ARCHIVE_PY = ROOT / "session-archive" / "archive.py"


def load_archive():
    sys.path.insert(0, str(ARCHIVE_PY.parent))
    loader = importlib.machinery.SourceFileLoader(
        "session_archive_mod", str(ARCHIVE_PY)
    )
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    loader.exec_module(module)
    return module


def write_jsonl(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload) + "\n", encoding="utf-8")


def make_sqlite(path: Path, value: str = "aaaa", sessions=("s1",)) -> None:
    conn = sqlite3.connect(path)
    for table in ("session", "message"):
        conn.execute(f"CREATE TABLE IF NOT EXISTS {table} (id TEXT PRIMARY KEY)")
        conn.execute(f"DELETE FROM {table}")
        conn.executemany(f"INSERT INTO {table} VALUES (?)", [(s,) for s in sessions])
    conn.execute("CREATE TABLE IF NOT EXISTS samples (value TEXT)")
    conn.execute("DELETE FROM samples")
    conn.execute("INSERT INTO samples(value) VALUES (?)", (value,))
    conn.commit()
    conn.close()


def default_harnesses(archive, disabled: set[str] | None = None):
    disabled = disabled or set()
    return {
        harness_id: archive.HarnessConfig(
            archive.HARNESS_DEFINITIONS[harness_id], enabled=harness_id not in disabled
        )
        for harness_id in archive.HARNESS_ORDER
    }


def config_for(tmp_path: Path, payload: dict[str, object]) -> Path:
    path = tmp_path / "config.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_harness_config_defaults_overrides_and_validation(tmp_path):
    archive = load_archive()
    fixture_root = tmp_path / "fixture-claude"
    fixture_root.mkdir()
    cfg_path = config_for(
        tmp_path,
        {
            "sources": [
                {"type": "fixture", "name": "example-host", "path": str(fixture_root)}
            ],
            "harnesses": {
                "pi": {"enabled": False},
                "codex": {"root": "synthetic-codex"},
                "opencode": {"db_path": "synthetic-opencode.db"},
            },
        },
    )

    cfg = archive.load_config(cfg_path)

    assert list(cfg.harnesses) == archive.HARNESS_ORDER
    assert cfg.harnesses["claude-code"].enabled is True
    assert cfg.harnesses["pi"].enabled is False
    assert cfg.harnesses["codex"].local_path == tmp_path / "synthetic-codex"
    assert cfg.harnesses["opencode"].local_path == tmp_path / "synthetic-opencode.db"

    bad_enabled = config_for(
        tmp_path,
        {
            "sources": [
                {"type": "fixture", "name": "example-host", "path": str(fixture_root)}
            ],
            "harnesses": {"pi": {"enabled": "no"}},
        },
    )
    try:
        archive.load_config(bad_enabled)
    except archive.ConfigError as exc:
        assert "harnesses.pi.enabled" in str(exc)
    else:  # pragma: no cover - defensive
        raise AssertionError("expected malformed harness config to fail")

    bad_path_key = config_for(
        tmp_path,
        {
            "sources": [
                {"type": "fixture", "name": "example-host", "path": str(fixture_root)}
            ],
            "harnesses": {"opencode": {"root": "not-a-db-root"}},
        },
    )
    try:
        archive.load_config(bad_path_key)
    except archive.ConfigError as exc:
        assert "use db_path" in str(exc)
    else:  # pragma: no cover - defensive
        raise AssertionError("expected malformed OpenCode config to fail")


def test_sync_treats_optional_host_errors_as_warnings(monkeypatch, capsys, tmp_path):
    archive = load_archive()
    host = archive.Host("example-host", "example-host", "ssh-example", False)
    cfg = archive.Config(hosts=[host], harnesses=default_harnesses(archive))

    def fake_load_config(_path):
        return cfg

    def fake_process_host(*_args, **_kwargs):
        stats = archive.HostStats(started="2026-02-03T10:00:00Z")
        stats.add_error("enumerate", "synthetic remote unavailable", harness="pi")
        return stats

    archive.load_config = fake_load_config
    archive.process_host = fake_process_host
    archive.set_archive_root(str(tmp_path / "archive"))
    args = argparse.Namespace(
        config=None,
        archive_root=str(tmp_path / "archive"),
        require_s3=False,
        limit=None,
        debug=False,
    )

    assert archive.cmd_sync(args) == 0
    captured = capsys.readouterr()
    assert "WARNING: sync completed with 1 per-file/provider warning" in captured.err


def test_sync_fails_for_remote_local_write_errors(monkeypatch, capsys, tmp_path):
    archive = load_archive()
    host = archive.Host("example-host", "example-host", "ssh-example", False)
    cfg = archive.Config(hosts=[host], harnesses=default_harnesses(archive))

    def fake_load_config(_path):
        return cfg

    def fake_process_host(*_args, **_kwargs):
        stats = archive.HostStats(started="2026-02-03T10:00:00Z")
        stats.add_error("local_io", "synthetic disk full", harness="pi")
        return stats

    archive.load_config = fake_load_config
    archive.process_host = fake_process_host
    archive.set_archive_root(str(tmp_path / "archive"))
    args = argparse.Namespace(
        config=None,
        archive_root=str(tmp_path / "archive"),
        require_s3=False,
        limit=None,
        debug=False,
    )

    assert archive.cmd_sync(args) == 1
    captured = capsys.readouterr()
    assert "WARNING: sync completed with 1 per-file/provider warning" in captured.err


EXAMPLE_S3_ENV = {
    "endpoint_url": "EXAMPLE_S3_ENDPOINT",
    "bucket": "EXAMPLE_S3_BUCKET",
    "access_key": "EXAMPLE_S3_ACCESS_KEY",
    "secret_key": "EXAMPLE_S3_SECRET_KEY",
    "region": "EXAMPLE_S3_REGION",
}


def sync_args(tmp_path: Path, **overrides):
    values = {
        "config": None,
        "archive_root": str(tmp_path / "archive"),
        "require_s3": False,
        "limit": None,
        "debug": False,
        "quiet": False,
    }
    values.update(overrides)
    return argparse.Namespace(**values)


def patch_sync(monkeypatch, archive, tmp_path, cfg):
    """Stub config loading and host processing; return the process_host calls."""
    calls: list[tuple] = []

    def fake_process_host(*args, **_kwargs):
        calls.append(args)
        return archive.HostStats(started="2026-02-03T10:00:00Z")

    monkeypatch.setattr(archive, "load_config", lambda _path: cfg)
    monkeypatch.setattr(archive, "process_host", fake_process_host)
    archive.set_archive_root(str(tmp_path / "archive"))
    return calls


def test_sync_require_s3_fails_without_sink_or_env(monkeypatch, capsys, tmp_path):
    archive = load_archive()
    host = archive.Host("example-host", "example-host", None, True)
    cfg = archive.Config(hosts=[host], harnesses=default_harnesses(archive))
    calls = patch_sync(monkeypatch, archive, tmp_path, cfg)
    args = sync_args(tmp_path, require_s3=True)

    assert archive.cmd_sync(args) == 2
    assert "missing enabled S3 sink" in capsys.readouterr().err
    assert calls, "the local mirror leg must still run"

    cfg_missing_env = archive.Config(
        hosts=[host], harnesses=default_harnesses(archive), s3_env=EXAMPLE_S3_ENV
    )
    calls = patch_sync(monkeypatch, archive, tmp_path, cfg_missing_env)
    monkeypatch.setattr(
        archive.s3, "client_from_env", lambda _env: archive.s3.MissingEnvError(["EX"])
    )

    assert archive.cmd_sync(args) == 2
    assert calls, "the local mirror leg must still run"
    assert "missing S3 env vars: EX" in capsys.readouterr().err


def test_sync_warns_about_a_skipped_s3_sink_even_when_quiet(
    monkeypatch, capsys, tmp_path
):
    archive = load_archive()
    host = archive.Host("example-host", "example-host", None, True)
    cfg = archive.Config(
        hosts=[host], harnesses=default_harnesses(archive), s3_env=EXAMPLE_S3_ENV
    )
    calls = patch_sync(monkeypatch, archive, tmp_path, cfg)
    monkeypatch.setattr(
        archive.s3, "client_from_env", lambda _env: archive.s3.MissingEnvError(["EX"])
    )

    assert archive.cmd_sync(sync_args(tmp_path, quiet=True)) == 0
    err = capsys.readouterr().err
    assert "S3 push and S3→local backstop skipped: missing S3 env vars: EX" in err
    assert calls[0][-1] == "skipped: missing S3 env vars: EX"


@pytest.mark.parametrize(
    "endpoint", ["http://example.invalid", "ftp://example.invalid", "https://"]
)
def test_sync_bad_s3_endpoint_skips_s3_and_keeps_local_mirror(
    monkeypatch, capsys, tmp_path, endpoint
):
    archive = load_archive()
    host = archive.Host("example-host", "example-host", None, True)
    cfg = archive.Config(
        hosts=[host], harnesses=default_harnesses(archive), s3_env=EXAMPLE_S3_ENV
    )
    calls = patch_sync(monkeypatch, archive, tmp_path, cfg)
    for name in EXAMPLE_S3_ENV.values():
        monkeypatch.setenv(name, "example-value")
    monkeypatch.setenv("EXAMPLE_S3_ENDPOINT", endpoint)

    assert archive.cmd_sync(sync_args(tmp_path)) == 0
    assert len(calls) == 1
    assert calls[0][2] is None  # no S3 client
    err = capsys.readouterr().err
    assert err.count("S3 push and S3→local backstop skipped") == 1
    assert "EXAMPLE_S3_ENDPOINT" in err
    assert "example.invalid" not in err

    calls.clear()
    assert archive.cmd_sync(sync_args(tmp_path, require_s3=True)) == 2
    assert len(calls) == 1, "--require-s3 fails only after the local mirror"
    assert "--require-s3" in capsys.readouterr().err


def test_sync_rejects_require_s3_with_limit(monkeypatch, capsys, tmp_path):
    archive = load_archive()
    host = archive.Host("example-host", "example-host", None, True)
    cfg = archive.Config(
        hosts=[host], harnesses=default_harnesses(archive), s3_env=EXAMPLE_S3_ENV
    )
    calls = patch_sync(monkeypatch, archive, tmp_path, cfg)
    monkeypatch.setattr(archive.s3, "client_from_env", lambda _env: object())

    assert archive.cmd_sync(sync_args(tmp_path, require_s3=True, limit=1)) == 2
    assert not calls
    assert "--require-s3 cannot be combined with --limit" in capsys.readouterr().err


def test_sync_without_s3_sink_is_silent(monkeypatch, capsys, tmp_path):
    archive = load_archive()
    host = archive.Host("example-host", "example-host", None, True)
    cfg = archive.Config(hosts=[host], harnesses=default_harnesses(archive))
    calls = patch_sync(monkeypatch, archive, tmp_path, cfg)

    def fail_if_called(_env):  # pragma: no cover - asserted not called
        raise AssertionError("no S3 sink: no S3 env lookup")

    monkeypatch.setattr(archive.s3, "client_from_env", fail_if_called)

    assert archive.cmd_sync(sync_args(tmp_path)) == 0
    assert capsys.readouterr().err == ""
    assert calls[0][-1] == "disabled"


def test_s3_state_lands_in_last_sync_and_internal_log(monkeypatch, tmp_path):
    archive = load_archive()
    archive.set_archive_root(str(tmp_path / "archive"))
    host = archive.Host("example-host", "example-host", None, True)
    none_enabled = default_harnesses(archive, disabled=set(archive.HARNESS_ORDER))

    def last_sync_s3():
        meta = tmp_path / "archive" / "hosts" / "example-host" / ".meta"
        return json.loads((meta / "last-sync.json").read_text())["s3"]

    (tmp_path / "archive" / "hosts" / "example-host" / ".meta").mkdir(parents=True)
    archive.process_host(host, none_enabled, None, s3_state="skipped: why")
    assert last_sync_s3() == "skipped: why"
    archive.process_host(host, none_enabled, None)
    assert last_sync_s3() == "disabled"
    archive.process_host(host, none_enabled, object(), limit=1)
    assert last_sync_s3() == "skipped: --limit"

    log_dir = tmp_path / "logs"
    cfg = archive.Config(
        hosts=[host],
        harnesses=none_enabled,
        logging_enabled=True,
        log_dir=log_dir,
        s3_env=EXAMPLE_S3_ENV,
    )
    patch_sync(monkeypatch, archive, tmp_path, cfg)
    monkeypatch.setattr(
        archive.s3, "client_from_env", lambda _env: archive.s3.MissingEnvError(["EX"])
    )
    archive.cmd_sync(sync_args(tmp_path, quiet=True))
    log = (log_dir / "session-archive.log").read_text()
    assert "s3 skipped: missing S3 env vars: EX" in log


def test_doctor_s3_lines_only_for_an_enabled_sink(monkeypatch, capsys, tmp_path):
    archive = load_archive()
    archive.set_archive_root(str(tmp_path / "archive"))
    fixture_root = tmp_path / "fixture-claude"
    fixture_root.mkdir()
    source = {"type": "fixture", "name": "example-host", "path": str(fixture_root)}
    sink = {
        "type": "s3",
        "enabled": False,
        "endpoint_env": "EXAMPLE_S3_ENDPOINT",
        "bucket_env": "EXAMPLE_S3_BUCKET",
        "access_key_env": "EXAMPLE_S3_ACCESS_KEY",
        "secret_key_env": "EXAMPLE_S3_SECRET_KEY",
    }
    disabled = config_for(tmp_path, {"sources": [source], "sinks": [sink]})
    assert archive.cmd_doctor(argparse.Namespace(config=str(disabled))) == 0
    assert "S3" not in capsys.readouterr().out

    sink["enabled"] = True
    enabled = config_for(tmp_path, {"sources": [source], "sinks": [sink]})
    for name in EXAMPLE_S3_ENV.values():
        monkeypatch.setenv(name, "example-value")
    monkeypatch.setenv("EXAMPLE_S3_ENDPOINT", "http://example.invalid")
    assert archive.cmd_doctor(argparse.Namespace(config=str(enabled))) == 0
    out = capsys.readouterr().out
    assert "invalid S3 env var EXAMPLE_S3_ENDPOINT" in out
    assert "example.invalid" not in out


def test_sync_require_s3_fails_for_backstop_errors(monkeypatch, capsys, tmp_path):
    archive = load_archive()
    host = archive.Host("example-host", "example-host", None, True)
    cfg = archive.Config(
        hosts=[host], harnesses=default_harnesses(archive), s3_env=EXAMPLE_S3_ENV
    )

    def fake_process_host(*_args, **_kwargs):
        stats = archive.HostStats(started="2026-02-03T10:00:00Z")
        stats.add_error("s3_backstop_get", "synthetic S3 GET failed", harness="pi")
        return stats

    monkeypatch.setattr(archive, "load_config", lambda _path: cfg)
    monkeypatch.setattr(archive, "process_host", fake_process_host)
    monkeypatch.setattr(archive.s3, "client_from_env", lambda _env: object())
    archive.set_archive_root(str(tmp_path / "archive"))

    assert archive.cmd_sync(sync_args(tmp_path, require_s3=True)) == 1
    captured = capsys.readouterr()
    assert "WARNING: sync completed with 1 per-file/provider warning" in captured.err


def test_sync_fails_for_local_enumeration_errors(monkeypatch, capsys, tmp_path):
    archive = load_archive()
    host = archive.Host("example-host", "example-host", None, True)
    cfg = archive.Config(hosts=[host], harnesses=default_harnesses(archive))

    def fake_load_config(_path):
        return cfg

    def fake_process_host(*_args, **_kwargs):
        stats = archive.HostStats(started="2026-02-03T10:00:00Z")
        stats.add_error("enumerate", "synthetic local unreadable", harness="pi")
        return stats

    archive.load_config = fake_load_config
    archive.process_host = fake_process_host
    archive.set_archive_root(str(tmp_path / "archive"))
    args = argparse.Namespace(
        config=None,
        archive_root=str(tmp_path / "archive"),
        require_s3=False,
        limit=None,
        debug=False,
    )

    assert archive.cmd_sync(args) == 1
    captured = capsys.readouterr()
    assert "WARNING: sync completed with 1 per-file/provider warning" in captured.err


def test_jsonl_harness_mirroring_and_missing_roots(tmp_path):
    archive = load_archive()
    archive_root = tmp_path / "archive"
    archive.set_archive_root(str(archive_root))
    claude_root = tmp_path / "claude"
    pi_root = tmp_path / "pi"
    codex_root = tmp_path / "codex"
    missing_root = tmp_path / "missing-pi"
    write_jsonl(claude_root / "project-alpha" / "session-001.jsonl", {"tool": "claude"})
    write_jsonl(pi_root / "pi-session-dir" / "session-002.jsonl", {"tool": "pi"})
    write_jsonl(codex_root / "2026" / "05" / "session-003.jsonl", {"tool": "codex"})
    cfg_path = config_for(
        tmp_path,
        {
            "sources": [
                {"type": "fixture", "name": "fixture-host", "path": str(claude_root)}
            ],
            "harnesses": {
                "claude-code": {"root": str(claude_root)},
                "pi": {"root": str(pi_root)},
                "codex": {"root": str(codex_root)},
                # Never read the real ~/.copilot store from tests.
                "copilot": {"enabled": False},
                "opencode": {"enabled": False},
            },
        },
    )
    cfg = archive.load_config(cfg_path)

    stats = archive.process_host(
        archive.Host("example-host", "example-host", None, True), cfg.harnesses, None
    )

    assert stats.errors in (None, [])
    assert stats.harnesses["claude-code"].status == "ok"
    assert stats.harnesses["pi"].status == "ok"
    assert stats.harnesses["codex"].status == "ok"
    claude_archive = (
        archive_root / "hosts/example-host/projects/project-alpha/session-001.jsonl.gz"
    )
    assert claude_archive.is_file()
    assert claude_archive.stat().st_mode & 0o777 == 0o600
    assert (
        archive_root
        / "hosts/example-host/harnesses/pi/sessions/pi-session-dir/session-002.jsonl.gz"
    ).is_file()
    assert (
        archive_root
        / "hosts/example-host/harnesses/codex/sessions/2026/05/session-003.jsonl.gz"
    ).is_file()

    cfg_path = config_for(
        tmp_path,
        {
            "sources": [
                {"type": "fixture", "name": "fixture-host", "path": str(claude_root)}
            ],
            "harnesses": {
                "claude-code": {"enabled": False},
                "pi": {"root": str(missing_root)},
                "codex": {"enabled": False},
                # Never read the real ~/.copilot store from tests.
                "copilot": {"enabled": False},
                "opencode": {"enabled": False},
            },
        },
    )
    cfg = archive.load_config(cfg_path)
    stats = archive.process_host(
        archive.Host("missing-host", "missing-host", None, True), cfg.harnesses, None
    )

    assert stats.errors in (None, [])
    assert stats.harnesses["pi"].status == "absent"


def test_opencode_snapshot_hash_detects_same_size_changes(tmp_path):
    archive = load_archive()
    archive_root = tmp_path / "archive"
    archive.set_archive_root(str(archive_root))
    db_path = tmp_path / "opencode.db"
    make_sqlite(db_path, "aaaa")
    original_db_size = db_path.stat().st_size
    cfg_path = config_for(
        tmp_path,
        {
            "sources": [
                {"type": "fixture", "name": "fixture-host", "path": str(tmp_path)}
            ],
            "harnesses": {
                "claude-code": {"enabled": False},
                "pi": {"enabled": False},
                "codex": {"enabled": False},
                # Never read the real ~/.copilot store from tests.
                "copilot": {"enabled": False},
                "opencode": {"db_path": str(db_path)},
            },
        },
    )
    cfg = archive.load_config(cfg_path)
    host = archive.Host("example-host", "example-host", None, True)

    stats = archive.process_host(host, cfg.harnesses, None)
    final_path = (
        archive_root / "hosts/example-host/harnesses/opencode/latest/opencode.db.gz"
    )
    first_hash = archive.read_hash_sidecar(final_path)
    assert stats.harnesses["opencode"].files_downloaded == 1
    assert final_path.is_file()
    assert gzip.open(final_path, "rb").read(16) == b"SQLite format 3\x00"
    assert final_path.stat().st_mode & 0o777 == 0o600

    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE samples SET value = ?", ("bbbb",))
    conn.commit()
    conn.close()
    assert db_path.stat().st_size == original_db_size

    stats = archive.process_host(host, cfg.harnesses, None)
    second_hash = archive.read_hash_sidecar(final_path)

    assert stats.harnesses["opencode"].files_downloaded == 1
    assert second_hash != first_hash


def test_opencode_snapshot_failure_is_harness_scoped_and_reported(tmp_path):
    archive = load_archive()
    archive_root = tmp_path / "archive"
    archive.set_archive_root(str(archive_root))
    claude_root = tmp_path / "claude"
    write_jsonl(claude_root / "project-alpha" / "session-001.jsonl", {"tool": "claude"})
    bad_db = tmp_path / "opencode.db"
    bad_db.write_text("not sqlite", encoding="utf-8")
    cfg_path = config_for(
        tmp_path,
        {
            "sources": [
                {"type": "fixture", "name": "fixture-host", "path": str(claude_root)}
            ],
            "harnesses": {
                "claude-code": {"root": str(claude_root)},
                "pi": {"enabled": False},
                "codex": {"enabled": False},
                # Never read the real ~/.copilot store from tests.
                "copilot": {"enabled": False},
                "opencode": {"db_path": str(bad_db)},
            },
        },
    )
    cfg = archive.load_config(cfg_path)

    stats = archive.process_host(
        archive.Host("example-host", "example-host", None, True), cfg.harnesses, None
    )

    assert stats.harnesses["claude-code"].files_downloaded == 1
    assert stats.harnesses["opencode"].status == "error"
    assert any(err["phase"] == "opencode_snapshot" for err in stats.errors or [])
    report = subprocess.run(
        [
            str(ROOT / "session-archive/bin/session-archive"),
            "report",
            "--archive-root",
            str(archive_root),
            "--config",
            str(cfg_path),
            "--quiet",
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
    )
    assert "claude-code:1" in report.stdout
    assert "opencode:error" in report.stdout


def test_opencode_temp_permissions_and_remote_cleanup(tmp_path, monkeypatch):
    archive = load_archive()
    db_path = tmp_path / "opencode.db"
    make_sqlite(db_path)
    snapshot, _size, _digest = archive.create_sqlite_snapshot(db_path, tmp_path)
    try:
        assert snapshot.stat().st_mode & 0o777 == 0o600
    finally:
        snapshot.unlink(missing_ok=True)

    fake_ssh = tmp_path / "ssh"
    fake_ssh.write_text('#!/bin/sh\nshift\nexec sh -c "$1"\n', encoding="utf-8")
    fake_ssh.chmod(0o755)
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    archive.set_archive_root(str(tmp_path / "archive"))
    final_path = (
        tmp_path / "archive/hosts/example-host/harnesses/opencode/latest/opencode.db.gz"
    )

    updated, _size, _digest = archive.mirror_opencode_remote(
        f"{fake_ssh} example-host", str(db_path), final_path
    )

    assert updated is True
    assert final_path.is_file()
    assert list(tmp_path.glob(".session-archive-opencode*")) == []


def test_remote_opencode_timeout_runs_best_effort_cleanup(tmp_path, monkeypatch):
    archive = load_archive()
    fake_ssh = tmp_path / "ssh"
    fake_ssh.write_text(
        "#!/bin/sh\n"
        "shift\n"
        'cmd="$1"\n'
        'case "$cmd" in\n'
        '  python3*) touch "$TMPDIR/.session-archive-opencode.run-id.left.db"; exec sleep 10 ;;\n'
        '  *) exec sh -c "$cmd" ;;\n'
        "esac\n",
        encoding="utf-8",
    )
    fake_ssh.chmod(0o755)
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(archive.uuid, "uuid4", lambda: argparse.Namespace(hex="run-id"))
    unrelated = tmp_path / ".session-archive-opencode.other-run.left.db"
    unrelated.touch()
    archive.SSH_DOWNLOAD_TIMEOUT = 0.1
    archive.set_archive_root(str(tmp_path / "archive"))

    try:
        archive.mirror_opencode_remote(
            f"{fake_ssh} example-host",
            str(tmp_path / "opencode.db"),
            tmp_path
            / "archive/hosts/example-host/harnesses/opencode/latest/opencode.db.gz",
        )
    except archive.HostError as exc:
        assert "timed out" in str(exc)
    else:  # pragma: no cover - defensive
        raise AssertionError("expected remote OpenCode timeout")

    assert list(tmp_path.glob(".session-archive-opencode.*.db")) == [unrelated]


def test_s3_smoke_requires_enabled_s3_sink(monkeypatch, capsys, tmp_path):
    archive = load_archive()
    cfg_path = config_for(
        tmp_path,
        {
            "sources": [
                {"type": "fixture", "name": "example-host", "path": str(tmp_path)}
            ],
            "sinks": [
                {
                    "name": "local",
                    "type": "local",
                    "enabled": True,
                    "path": str(tmp_path / "archive"),
                },
                {"name": "s3-disabled", "type": "s3", "enabled": False},
            ],
        },
    )
    probe = tmp_path / "probe.jsonl"
    probe.write_text('{"probe": true}\n', encoding="utf-8")
    for key in (
        "AI_ARCHIVE_S3_ENDPOINT_URL",
        "AI_ARCHIVE_S3_BUCKET",
        "AI_ARCHIVE_S3_ACCESS_KEY_ID",
        "AI_ARCHIVE_S3_SECRET_ACCESS_KEY",
    ):
        monkeypatch.setenv(key, "ambient-value")

    def fail_if_called(_env_names=None):  # pragma: no cover - defensive
        raise AssertionError(
            "s3-smoke must not use ambient S3 env without enabled sink"
        )

    monkeypatch.setattr(archive.s3, "client_from_env", fail_if_called)

    rc = archive.cmd_s3_smoke(argparse.Namespace(config=str(cfg_path), path=str(probe)))

    captured = capsys.readouterr()
    assert rc == 2
    assert "no enabled S3 sink" in captured.err


def test_s3_key_shapes_hash_metadata_and_malformed_rejection(tmp_path):
    archive = load_archive()
    archive_root = tmp_path / "archive"
    archive.set_archive_root(str(archive_root))
    host = archive.Host("example-host", "example-host", None, True)
    write_jsonl(
        archive_root / "hosts/example-host/projects/project-alpha/session-001.jsonl",
        {"tool": "claude"},
    )
    claude_gz = (
        archive_root / "hosts/example-host/projects/project-alpha/session-001.jsonl.gz"
    )
    archive.copy_file_to_gzip(
        archive_root / "hosts/example-host/projects/project-alpha/session-001.jsonl",
        claude_gz,
    )
    pi_source = tmp_path / "pi-session.jsonl"
    write_jsonl(pi_source, {"tool": "pi"})
    pi_gz = (
        archive_root
        / "hosts/example-host/harnesses/pi/sessions/pi-dir/session-002.jsonl.gz"
    )
    archive.copy_file_to_gzip(pi_source, pi_gz)
    db_path = tmp_path / "opencode.db"
    make_sqlite(db_path)
    snapshot, size, digest = archive.create_sqlite_snapshot(db_path, tmp_path)
    opencode_gz = (
        archive_root / "hosts/example-host/harnesses/opencode/latest/opencode.db.gz"
    )
    try:
        archive.write_snapshot_to_archive(snapshot, opencode_gz, digest)
        archive.write_size_sidecar(opencode_gz, size)
    finally:
        snapshot.unlink(missing_ok=True)

    class FakeClient:
        bucket = "example-bucket"

        def __init__(self):
            self.puts: list[tuple[str, dict[str, str]]] = []

        def head_object(self, bucket, key):
            assert bucket == self.bucket
            return None

        def put_object(self, bucket, key, body_path, metadata):
            assert bucket == self.bucket
            assert Path(body_path).is_file()
            self.puts.append((key, metadata))

    client = FakeClient()
    stats = archive.HostStats(started=archive.utc_now())

    archive._run_s3_push(host, stats, default_harnesses(archive), client, verbose=False)

    keys = {key for key, _metadata in client.puts}
    assert "example-host/projects/project-alpha/session-001.jsonl.gz" in keys
    assert "example-host/harnesses/pi/sessions/pi-dir/session-002.jsonl.gz" in keys
    assert "example-host/harnesses/opencode/latest/opencode.db.gz" in keys
    opencode_meta = dict(client.puts)[
        "example-host/harnesses/opencode/latest/opencode.db.gz"
    ]
    assert opencode_meta["uncompressed-sha256"] == digest

    disabled_client = FakeClient()
    archive._run_s3_push(
        host,
        archive.HostStats(started=archive.utc_now()),
        default_harnesses(archive, disabled={"pi"}),
        disabled_client,
        verbose=False,
    )
    disabled_keys = {key for key, _metadata in disabled_client.puts}
    assert (
        "example-host/harnesses/pi/sessions/pi-dir/session-002.jsonl.gz"
        not in disabled_keys
    )

    bad_keys = [
        "/example-host/harnesses/pi/sessions/x.jsonl.gz",
        "example-host//harnesses/pi/sessions/x.jsonl.gz",
        "example-host/projects/./x.jsonl.gz",
        "other-host/harnesses/pi/sessions/x.jsonl.gz",
        "example-host/harnesses/pi/../x.jsonl.gz",
        "example-host/harnesses/pi/not-sessions/x.jsonl.gz",
        "example-host/harnesses/codex/not-sessions/x.jsonl.gz",
        "example-host/harnesses/unknown/sessions/x.jsonl.gz",
        "example-host/harnesses/opencode/latest/not-opencode.db.gz",
    ]
    for key in bad_keys:
        try:
            archive.mirror_path_from_s3_key("example-host", key)
        except archive.HostError:
            pass
        else:  # pragma: no cover - defensive
            raise AssertionError(f"expected bad key to fail: {key}")


def test_s3_backstop_restores_harness_and_legacy_artifacts(tmp_path):
    archive = load_archive()
    archive_root = tmp_path / "archive"
    archive.set_archive_root(str(archive_root))
    host = archive.Host("example-host", "example-host", None, True)
    pi_plain = b'{"tool":"pi"}\n'
    claude_plain = b'{"tool":"claude"}\n'
    opencode_plain = b"SQLite format 3\x00synthetic"
    opencode_hash = hashlib.sha256(opencode_plain).hexdigest()

    class FakeClient:
        bucket = "example-bucket"

        def __init__(self):
            self.objects = {
                "example-host/projects/project-alpha/session-001.jsonl.gz": (
                    gzip.compress(claude_plain),
                    {"x-amz-meta-uncompressed-size": str(len(claude_plain))},
                ),
                "example-host/harnesses/pi/sessions/pi-dir/session-002.jsonl.gz": (
                    gzip.compress(pi_plain),
                    {"x-amz-meta-uncompressed-size": str(len(pi_plain))},
                ),
                "example-host/harnesses/opencode/latest/opencode.db.gz": (
                    gzip.compress(opencode_plain),
                    {
                        "x-amz-meta-uncompressed-size": str(len(opencode_plain)),
                        "x-amz-meta-uncompressed-sha256": opencode_hash,
                    },
                ),
                "example-host/harnesses/pi/../escape.jsonl.gz": (
                    gzip.compress(pi_plain),
                    {"x-amz-meta-uncompressed-size": str(len(pi_plain))},
                ),
            }

        def list_objects_v2(self, bucket, prefix):
            assert bucket == self.bucket
            return [
                {"key": key, "size": str(len(body))}
                for key, (body, _headers) in self.objects.items()
                if key.startswith(prefix)
            ]

        def head_object(self, bucket, key):
            assert bucket == self.bucket
            return self.objects[key][1]

        def get_object(self, bucket, key, dest_path):
            assert bucket == self.bucket
            Path(dest_path).parent.mkdir(parents=True, exist_ok=True)
            Path(dest_path).write_bytes(self.objects[key][0])

    stats = archive.HostStats(started=archive.utc_now())

    archive._run_s3_backstop(
        host,
        stats,
        default_harnesses(archive),
        FakeClient(),
        verbose=False,
    )

    assert (
        archive_root / "hosts/example-host/projects/project-alpha/session-001.jsonl.gz"
    ).is_file()
    assert (
        archive_root
        / "hosts/example-host/harnesses/pi/sessions/pi-dir/session-002.jsonl.gz"
    ).is_file()
    opencode_path = (
        archive_root / "hosts/example-host/harnesses/opencode/latest/opencode.db.gz"
    )
    assert opencode_path.is_file()
    assert archive.read_hash_sidecar(opencode_path) == opencode_hash
    assert stats.files_s3_backstop_downloaded == 3
    assert any(err["phase"] == "s3_backstop_key" for err in stats.errors or [])

    disabled_root = tmp_path / "archive-disabled"
    archive.set_archive_root(str(disabled_root))
    disabled_stats = archive.HostStats(started=archive.utc_now())
    archive._run_s3_backstop(
        host,
        disabled_stats,
        default_harnesses(archive, disabled={"pi"}),
        FakeClient(),
        verbose=False,
    )
    assert not (
        disabled_root
        / "hosts/example-host/harnesses/pi/sessions/pi-dir/session-002.jsonl.gz"
    ).exists()
    assert disabled_stats.errors in (None, [])


def test_s3_backstop_large_plan_uses_object_size_and_still_pulls(tmp_path, capsys):
    archive = load_archive()
    archive_root = tmp_path / "archive"
    archive.set_archive_root(str(archive_root))
    host = archive.Host("example-host", "example-host", None, True)
    body = gzip.compress(b"x")

    class FakeClient:
        bucket = "example-bucket"

        def list_objects_v2(self, bucket, prefix):
            assert bucket == self.bucket
            assert prefix == "example-host/"
            return [
                {
                    "key": "example-host/harnesses/codex/sessions/huge.jsonl.gz",
                    "size": str(101 * 1024 * 1024),
                }
            ]

        def head_object(self, bucket, key):
            assert bucket == self.bucket
            assert key == "example-host/harnesses/codex/sessions/huge.jsonl.gz"
            return {"x-amz-meta-uncompressed-size": "1"}

        def get_object(self, bucket, key, dest_path):
            assert bucket == self.bucket
            assert key == "example-host/harnesses/codex/sessions/huge.jsonl.gz"
            Path(dest_path).parent.mkdir(parents=True, exist_ok=True)
            Path(dest_path).write_bytes(body)

    stats = archive.HostStats(started=archive.utc_now())

    archive._run_s3_backstop(
        host,
        stats,
        default_harnesses(archive),
        FakeClient(),
        verbose=False,
    )

    captured = capsys.readouterr()
    assert "S3→local: 1 files, 101.0 MB to pull" in captured.err
    dest = archive_root / "hosts/example-host/harnesses/codex/sessions/huge.jsonl.gz"
    assert dest.read_bytes() == body
    assert stats.files_s3_backstop_downloaded == 1
    assert stats.errors in (None, [])


def test_remote_jsonl_enumeration_quotes_roots_with_spaces(tmp_path):
    archive = load_archive()
    fake_ssh = tmp_path / "ssh"
    fake_ssh.write_text('#!/bin/sh\nshift\nexec sh -c "$1"\n', encoding="utf-8")
    fake_ssh.chmod(0o755)
    root = tmp_path / "root with spaces"
    write_jsonl(root / "project-alpha" / "session-001.jsonl", {"tool": "claude"})

    rows = archive.enumerate_remote(f"{fake_ssh} example-host", str(root))

    source = root / "project-alpha/session-001.jsonl"
    assert rows == [
        archive.SourceFile(
            "project-alpha/session-001.jsonl", 19, source.stat().st_mtime_ns
        )
    ]


def test_session_archive_rejects_public_scope_archive_root(tmp_path):
    archive = load_archive()
    public_root = ROOT / "session-archive-public-root"

    try:
        archive.set_archive_root(str(public_root))
    except archive.ConfigError as exc:
        assert "--archive-root inside this repo" in str(exc)
    else:  # pragma: no cover - defensive
        raise AssertionError("public archive root was accepted")

    assert not public_root.exists()


def test_session_archive_rejects_public_scope_output_path(tmp_path, monkeypatch):
    archive = load_archive()
    monkeypatch.setattr(archive, "CHECKOUT_ROOT", tmp_path)
    public_output = tmp_path / "session-archive-public-output.txt"
    public_output.write_text("existing output\n", encoding="utf-8")

    rc = archive._emit_report("synthetic report\n", str(public_output), "report")

    assert rc == 1
    assert public_output.read_text(encoding="utf-8") == "existing output\n"


def test_session_archive_cli_reports_harness_counts(tmp_path):
    archive_root = tmp_path / "archive"
    config = tmp_path / "session-archive.json"
    fixture_root = ROOT / "tests/fixtures/archive-source/hosts/example-host/projects"
    config.write_text(
        json.dumps(
            {
                "sources": [
                    {
                        "type": "fixture",
                        "name": "synthetic-fixture",
                        "path": str(fixture_root),
                    }
                ],
                "sinks": [
                    {"type": "local", "enabled": True, "path": str(archive_root)}
                ],
            }
        ),
        encoding="utf-8",
    )

    subprocess.run(
        [
            str(ROOT / "session-archive/bin/session-archive"),
            "sync",
            "--config",
            str(config),
            "--quiet",
            "--no-cache",
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
    )
    report = subprocess.run(
        [
            str(ROOT / "session-archive/bin/session-archive"),
            "report",
            "--archive-root",
            str(archive_root),
            "--quiet",
            "--days",
            "36500",
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
    )

    assert "synthetic-fixture" in report.stdout
    assert "claude-code:1" in report.stdout


def test_enumerate_local_respects_limit(tmp_path):
    archive = load_archive()
    root = tmp_path / "projects"
    for index in range(10):
        path = root / "project" / f"session-{index:02d}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}\n", encoding="utf-8")

    files = archive.enumerate_local(root, limit=3)

    assert len(files) == 3


def test_remote_shell_enumeration_propagates_find_failure(tmp_path):
    archive = load_archive()
    root = tmp_path / "source"
    root.mkdir()
    source = root / "session.jsonl"
    source.write_text("{}\n", encoding="utf-8")
    os.utime(source, (1, 1))
    find = tmp_path / "find"
    find.write_text('#!/bin/sh\nprintf "%s\\n" "$2/session.jsonl"\nexit 1\n')
    find.chmod(0o755)
    result = subprocess.run(
        ["sh", "-s", "--", str(root)],
        input=archive.REMOTE_ENUM_SH,
        env=dict(os.environ, PATH=f"{tmp_path}:{os.environ['PATH']}"),
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.stdout == "3\t1000000000\tsession.jsonl\0"
    assert result.returncode == archive.ENUM_PARTIAL


def test_remote_manifest_preserves_unicode_filename_separators():
    archive = load_archive()
    result = archive.parse_manifest("3\t\tsession\u0085name.jsonl\0")
    assert result == [archive.SourceFile("session\u0085name.jsonl", 3)]


def test_local_source_shrink_preserves_existing_archive(tmp_path):
    archive = load_archive()
    archive.set_archive_root(str(tmp_path / "mirror"))
    source = tmp_path / "source"
    source.mkdir()
    original = b'{"value":"original"}\n'
    (source / "session.jsonl").write_bytes(b"{}\n")
    target = archive.mirror_path("example-host", "session.jsonl")
    archive.atomic_gzip_from_stream(io.BytesIO(original), target)

    with pytest.raises(archive.HostError, match="local download truncated"):
        archive.download_local("session.jsonl", target, source, len(original))

    assert gzip.decompress(target.read_bytes()) == original
    assert archive.read_sidecar_size(target) == len(original)
    assert not list(target.parent.glob("*.tmp.*"))


def test_sync_keeps_longer_archive_when_source_shrinks(tmp_path, capsys):
    archive = load_archive()
    archive.set_archive_root(str(tmp_path / "mirror"))
    source_root = tmp_path / "source"
    source = source_root / "session.jsonl"
    write_jsonl(source, {"value": "complete history"})
    original = source.read_bytes()
    host = archive.Host(
        "example-host",
        "example-host",
        None,
        True,
        fixture=True,
        source_root=source_root,
    )
    harness = default_harnesses(archive)["claude-code"]
    stats = archive.HostStats(started=archive.utc_now())
    archive._mirror_jsonl_harness(host, harness, stats, None, False)
    assert "shorter at the source" not in capsys.readouterr().out

    # A valid shorter rewrite looks the same as a truncated source.
    write_jsonl(source, {})
    later = source.stat().st_mtime_ns + 1_000_000_000
    os.utime(source, ns=(later, later))
    archive._mirror_jsonl_harness(host, harness, stats, None, False)

    target = archive.mirror_path(host.slug, source.name)
    assert not stats.errors
    assert stats.files_downloaded == 1
    assert gzip.decompress(target.read_bytes()) == original
    assert "1 shorter at the source, kept the longer archive" in capsys.readouterr().out
    assert stats.to_json()["harnesses"]["claude-code"]["files_kept_longer"] == 1


def test_archive_rejects_fifo_sidecar_and_lock(tmp_path):
    archive = load_archive()
    target = tmp_path / "session.jsonl.gz"
    os.mkfifo(archive.size_sidecar(target))
    with pytest.raises(archive.HostError, match="not a regular file"):
        archive.read_sidecar_size(target)
    os.mkfifo(tmp_path / ".lock")
    with pytest.raises(archive.HostError, match="not a regular file"):
        with archive.sync_lock(tmp_path):
            pytest.fail("FIFO accepted as sync lock")


def test_failed_size_publication_does_not_leave_stale_sidecars(tmp_path, monkeypatch):
    archive = load_archive()
    archive.set_archive_root(str(tmp_path / "mirror"))
    target = archive.mirror_path("example-host", "session.jsonl")
    archive.atomic_gzip_from_stream(io.BytesIO(b"old\n"), target)
    archive.write_hash_sidecar(target, "a" * 64)
    replace = os.replace

    def fail_size_replace(source, dest):
        if dest == archive.size_sidecar(target):
            raise OSError("injected replace failure")
        replace(source, dest)

    monkeypatch.setattr(archive.os, "replace", fail_size_replace)
    with pytest.raises(OSError, match="injected replace failure"):
        archive.atomic_gzip_from_stream(io.BytesIO(b"new\n"), target)

    assert gzip.decompress(target.read_bytes()) == b"new\n"
    assert archive.read_sidecar_size(target) is None
    assert archive.read_hash_sidecar(target) is None
    assert archive.needs_download(4, target)
    assert not list(target.parent.glob("*.tmp.*"))


def test_s3_partial_response_preserves_destination(tmp_path, monkeypatch):
    archive = load_archive()
    target = tmp_path / "artifact.gz"
    target.write_bytes(b"existing")
    client = archive.s3.S3Client(
        "https://example.com", "example-bucket", "demo", "demo"
    )
    monkeypatch.setattr(
        archive.s3.S3Client,
        "_request",
        lambda *_: (io.BytesIO(b"partial"), {"content-length": "10"}),
    )

    with pytest.raises(archive.s3.S3Error, match="incomplete response body"):
        client.get_object("example-bucket", "artifact.gz", target)

    assert target.read_bytes() == b"existing"
    assert list(tmp_path.iterdir()) == [target]


def test_mirror_write_rejects_symlinked_intermediate_directory(tmp_path):
    archive = load_archive()
    archive_root = tmp_path / "archive"
    outside = tmp_path / "outside"
    outside.mkdir()
    archive.set_archive_root(str(archive_root))
    host_dir = archive_root / "hosts" / "example-host"
    host_dir.parent.mkdir(parents=True)
    host_dir.symlink_to(outside, target_is_directory=True)
    final_path = archive.mirror_path("example-host", "project/session.jsonl")

    try:
        archive.atomic_gzip_from_stream(io.BytesIO(b"{}\n"), final_path)
    except archive.HostError as exc:
        assert "unsafe symlinked mirror directory" in str(exc)
    else:
        raise AssertionError("expected HostError for symlinked mirror directory")
    assert not (outside / "projects").exists()


def test_cleanup_tmp_files_removes_opencode_snapshot_temps(tmp_path):
    archive = load_archive()
    root = tmp_path / "archive"
    snapshot = (
        root
        / "hosts"
        / "example-host"
        / "harnesses"
        / "opencode"
        / "latest"
        / ".opencode-snapshot.synthetic.db"
    )
    snapshot.parent.mkdir(parents=True)
    snapshot.write_text("raw private db placeholder\n", encoding="utf-8")

    archive.cleanup_tmp_files(root)

    assert not snapshot.exists()


def test_s3_push_rejects_symlinked_mirror_host(tmp_path):
    archive = load_archive()
    archive_root = tmp_path / "archive"
    outside = tmp_path / "outside"
    outside.mkdir()
    archive.set_archive_root(str(archive_root))
    hosts = archive_root / "hosts"
    hosts.mkdir(parents=True)
    (hosts / "example-host").symlink_to(outside, target_is_directory=True)
    stats = archive.HostStats(started=archive.utc_now())
    host = archive.Host("example-host", "example-host", None, True)

    class FakeClient:
        bucket = "example-bucket"

    archive._run_s3_push(host, stats, default_harnesses(archive), FakeClient(), False)

    assert any(err["phase"] == "local_io" for err in stats.errors or [])


def test_session_archive_report_fails_on_bad_config_and_symlinked_host(tmp_path):
    bin_path = ROOT / "session-archive" / "bin" / "session-archive"
    bad_config = tmp_path / "bad.json"
    bad_config.write_text("{not-json\n", encoding="utf-8")
    bad = subprocess.run(
        [str(bin_path), "report", "--config", str(bad_config)],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert bad.returncode == 2

    archive_root = tmp_path / "archive"
    outside = tmp_path / "outside"
    outside.mkdir()
    hosts = archive_root / "hosts"
    hosts.mkdir(parents=True)
    (hosts / "example-host").symlink_to(outside, target_is_directory=True)
    unsafe = subprocess.run(
        [str(bin_path), "report", "--archive-root", str(archive_root)],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert unsafe.returncode == 1
    assert "unsafe symlinked mirror host" in unsafe.stderr


def copilot_only_config(archive, tmp_path: Path, copilot_root: Path):
    return archive.load_config(
        config_for(
            tmp_path,
            {
                "sources": [
                    {
                        "type": "fixture",
                        "name": "fixture-host",
                        "path": str(tmp_path / "no-claude"),
                    }
                ],
                "harnesses": {
                    "claude-code": {"enabled": False},
                    "pi": {"enabled": False},
                    "codex": {"enabled": False},
                    "copilot": {"root": str(copilot_root)},
                    "opencode": {"enabled": False},
                },
            },
        )
    )


def mirrored_files(archive_root: Path) -> list[str]:
    return sorted(
        p.relative_to(archive_root).as_posix()
        for p in archive_root.rglob("*")
        if p.is_file()
        and ".meta" not in p.parts
        and p.suffix not in {".size", ".source-mtime"}
    )


def plant_copilot_decoys(copilot_root: Path, session: str) -> None:
    session_dir = copilot_root / session
    # Neighbouring Copilot state must never be archived.
    (session_dir / "workspace.yaml").write_text("cwd: /synthetic\n", encoding="utf-8")
    (session_dir / "session.db").write_bytes(b"synthetic")
    # Agent artifacts and file snapshots can be JSONL too; only the session's
    # own events log is archived.
    write_jsonl(session_dir / "other.jsonl", {"x": 1})
    write_jsonl(session_dir / "files" / "notes.jsonl", {"synthetic": True})
    write_jsonl(session_dir / "rewind-file-snapshots" / "snap" / "data.jsonl", {"x": 1})
    for name in ("stray-a", "stray-b", "stray-c"):
        write_jsonl(copilot_root / f"{name}.jsonl", {"x": 1})


COPILOT_MIRROR = "hosts/example-host/harnesses/copilot/sessions/{}/events.jsonl.gz"


def test_copilot_harness_mirrors_only_session_event_logs(tmp_path):
    archive = load_archive()
    archive_root = tmp_path / "archive"
    archive.set_archive_root(str(archive_root))
    copilot_root = tmp_path / "copilot" / "session-state"
    write_jsonl(copilot_root / "copilot-session-001" / "events.jsonl", {"t": 1})
    plant_copilot_decoys(copilot_root, "copilot-session-001")
    cfg = copilot_only_config(archive, tmp_path, copilot_root)

    stats = archive.process_host(
        archive.Host("example-host", "example-host", None, True), cfg.harnesses, None
    )

    assert stats.errors in (None, [])
    assert stats.harnesses["copilot"].status == "ok"
    assert mirrored_files(archive_root) == [
        COPILOT_MIRROR.format("copilot-session-001")
    ]


def test_copilot_root_override_above_session_state_archives_nothing(tmp_path):
    archive = load_archive()
    archive_root = tmp_path / "archive"
    archive.set_archive_root(str(archive_root))
    copilot_home = tmp_path / "copilot"
    # The auth file sits next to session-state; a root pointed at the parent
    # must still never reach it, and session logs are then too deep to match.
    (copilot_home / "config.json").parent.mkdir(parents=True)
    (copilot_home / "config.json").write_text('{"synthetic": 1}', encoding="utf-8")
    write_jsonl(copilot_home / "session-state" / "s1" / "events.jsonl", {"t": 1})
    cfg = copilot_only_config(archive, tmp_path, copilot_home)

    archive.process_host(
        archive.Host("example-host", "example-host", None, True), cfg.harnesses, None
    )

    assert mirrored_files(archive_root) == []


def test_copilot_download_limit_applies_after_the_events_filter(tmp_path):
    archive = load_archive()
    archive_root = tmp_path / "archive"
    archive.set_archive_root(str(archive_root))
    copilot_root = tmp_path / "copilot" / "session-state"
    write_jsonl(copilot_root / "copilot-session-001" / "events.jsonl", {"t": 1})
    # Root-level decoys are enumerated before any session directory, so a
    # limit applied during enumeration would be spent on them.
    plant_copilot_decoys(copilot_root, "copilot-session-001")
    cfg = copilot_only_config(archive, tmp_path, copilot_root)

    stats = archive.process_host(
        archive.Host("example-host", "example-host", None, True),
        cfg.harnesses,
        None,
        limit=1,
    )

    assert stats.harnesses["copilot"].files_seen == 1
    assert mirrored_files(archive_root) == [
        COPILOT_MIRROR.format("copilot-session-001")
    ]


def test_copilot_remote_host_mirrors_only_session_event_logs(tmp_path):
    archive = load_archive()
    archive_root = tmp_path / "archive"
    archive.set_archive_root(str(archive_root))
    copilot_root = tmp_path / "copilot" / "session-state"
    for session in ("session-a", "session-b"):
        write_jsonl(copilot_root / session / "events.jsonl", {"t": 1})
        plant_copilot_decoys(copilot_root, session)
    fake_ssh = tmp_path / "ssh"
    fake_ssh.write_text('#!/bin/sh\nshift\nexec sh -c "$1"\n', encoding="utf-8")
    fake_ssh.chmod(0o755)
    cfg = copilot_only_config(archive, tmp_path, copilot_root)

    stats = archive.process_host(
        archive.Host("example-host", "example-host", f"{fake_ssh} example-host", False),
        cfg.harnesses,
        None,
        limit=2,
    )

    assert stats.errors in (None, [])
    assert mirrored_files(archive_root) == [
        COPILOT_MIRROR.format("session-a"),
        COPILOT_MIRROR.format("session-b"),
    ]


def test_copilot_s3_push_uploads_only_session_event_logs(tmp_path):
    archive = load_archive()
    archive_root = tmp_path / "archive"
    archive.set_archive_root(str(archive_root))
    source = tmp_path / "events.jsonl"
    write_jsonl(source, {"t": 1})
    sessions = archive_root / "hosts/example-host/harnesses/copilot/sessions"
    archive.copy_file_to_gzip(source, sessions / "s1" / "events.jsonl.gz")
    archive.copy_file_to_gzip(source, sessions / "s1" / "files" / "x.jsonl.gz")

    class FakeClient:
        bucket = "example-bucket"

        def __init__(self):
            self.keys: list[str] = []

        def head_object(self, bucket, key):
            return None

        def put_object(self, bucket, key, body_path, metadata):
            self.keys.append(key)

    client = FakeClient()
    stats = archive.HostStats(started=archive.utc_now())

    archive._run_s3_push(
        archive.Host("example-host", "example-host", None, True),
        stats,
        default_harnesses(archive),
        client,
        verbose=False,
    )

    assert client.keys == ["example-host/harnesses/copilot/sessions/s1/events.jsonl.gz"]


def test_copilot_s3_keys_map_into_the_harness_namespace(tmp_path):
    archive = load_archive()
    archive.set_archive_root(str(tmp_path / "archive"))
    key = "example-host/harnesses/copilot/sessions/session-dir/events.jsonl.gz"

    path = archive.mirror_path_from_s3_key("example-host", key)

    assert path.as_posix().endswith(
        "hosts/example-host/harnesses/copilot/sessions/session-dir/events.jsonl.gz"
    )


def test_copilot_s3_keys_reject_non_event_objects(tmp_path):
    archive = load_archive()
    archive.set_archive_root(str(tmp_path / "archive"))
    for key in (
        "example-host/harnesses/copilot/sessions/session-dir/files/x.jsonl.gz",
        "example-host/harnesses/copilot/sessions/session-dir/other.jsonl.gz",
        "example-host/harnesses/copilot/sessions/events.jsonl.gz",
    ):
        try:
            archive.mirror_path_from_s3_key("example-host", key)
        except archive.HostError:
            continue
        raise AssertionError(f"accepted non-event Copilot key: {key}")


def test_enumerators_bound_copilot_depth_through_their_entry_points(tmp_path):
    archive = load_archive()
    root = tmp_path / "session-state"
    write_jsonl(root / "top.jsonl", {"x": 1})
    write_jsonl(root / "s1" / "events.jsonl", {"t": 1})
    write_jsonl(root / "s1" / "files" / "deep.jsonl", {"x": 1})
    expected = ["s1/events.jsonl", "top.jsonl"]

    local = archive.enumerate_local(root, None, archive.COPILOT_EVENTS_DEPTH)
    assert sorted(f.rel_path for f in local) == expected

    # python3 is present: REMOTE_ENUM_PY runs.
    fake_ssh = tmp_path / "ssh"
    fake_ssh.write_text('#!/bin/sh\nshift\nexec sh -c "$1"\n', encoding="utf-8")
    fake_ssh.chmod(0o755)
    remote = archive.enumerate_remote(
        f"{fake_ssh} example-host", str(root), None, archive.COPILOT_EVENTS_DEPTH
    )
    assert sorted(f.rel_path for f in remote) == expected

    # The python3 probe fails: the REMOTE_ENUM_SH fallback runs.
    no_python_ssh = tmp_path / "ssh-no-python"
    no_python_ssh.write_text(
        '#!/bin/sh\nshift\ncase "$1" in *"python3 -I -c"*) exit 1 ;; esac\n'
        'exec sh -c "$1"\n',
        encoding="utf-8",
    )
    no_python_ssh.chmod(0o755)
    fallback = archive.enumerate_remote(
        f"{no_python_ssh} example-host", str(root), None, archive.COPILOT_EVENTS_DEPTH
    )
    assert sorted(f.rel_path for f in fallback) == expected


def test_s3_sink_without_enabled_key_is_off():
    archive = load_archive()
    assert archive._load_s3_env_config({"sinks": [{"type": "s3"}]}) is None
    assert (
        archive._load_s3_env_config({"sinks": [{"type": "s3", "enabled": False}]})
        is None
    )
    on = archive._load_s3_env_config({"sinks": [{"type": "s3", "enabled": True}]})
    assert on is not None and on["bucket"] == "AI_ARCHIVE_S3_BUCKET"


def test_session_archive_config_contract_and_0700_dirs(tmp_path, capsys):
    import os
    import re

    archive = load_archive()

    empty_cfg = config_for(tmp_path, {})
    loaded_empty = archive.load_config(empty_cfg)
    assert loaded_empty.overrides == ()
    assert loaded_empty.s3_env is None
    assert capsys.readouterr().err == ""

    unknown_cfg = tmp_path / "unknown.json"
    unknown_cfg.write_text(
        json.dumps({"bogus": 1, "logging": {"extra": True}}), encoding="utf-8"
    )
    archive.load_config(unknown_cfg)
    err = capsys.readouterr().err
    assert "unknown config key 'bogus'" in err
    assert "unknown config key 'logging.extra'" in err

    ref = (
        ROOT
        / "session-archive"
        / "skills"
        / "session-archive"
        / "references"
        / "configuration.md"
    ).read_text(encoding="utf-8")
    blocks = re.findall(r"^```json[ \t]*\n(.*?)^```[ \t]*$", ref, re.M | re.S)
    assert blocks
    worked = tmp_path / "worked.json"
    worked.write_text(blocks[0], encoding="utf-8")
    loaded_worked = archive.load_config(worked)
    assert capsys.readouterr().err == ""
    assert loaded_worked.s3_env is None
    assert "hosts" in loaded_worked.overrides

    env = dict(
        os.environ,
        AI_DEV_TOOLS_CONFIG_HOME=str(tmp_path / "cfg"),
        AI_DEV_TOOLS_DATA_HOME=str(tmp_path / "data"),
    )
    bin_path = ROOT / "session-archive" / "bin" / "session-archive"
    subprocess.run(
        [str(bin_path), "init"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
        env=env,
    )
    cfg_path = tmp_path / "cfg" / "session-archive" / "config.json"
    data_dir = tmp_path / "data" / "session-archive"
    assert cfg_path.is_file()
    assert (data_dir.stat().st_mode & 0o777) == 0o700

    doctor = subprocess.run(
        [str(bin_path), "doctor"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
        env=env,
    )
    assert f"ok config: {cfg_path}" in doctor.stdout
    assert "ok keys changed from defaults: none (all defaults)" in doctor.stdout

    mirror_root = tmp_path / "mirror0700"
    archive.set_archive_root(str(mirror_root))
    target = mirror_root / "hosts" / "example-host" / "projects" / "a" / "s.jsonl.gz"
    archive._ensure_mirror_dir(target.parent, mirror_root)
    assert (mirror_root.stat().st_mode & 0o777) == 0o700
    assert (target.parent.stat().st_mode & 0o777) == 0o700


def test_fixture_host_slug_collision(tmp_path):
    archive = load_archive()
    config = config_for(
        tmp_path,
        {
            "sources": [
                {"type": "fixture", "name": "Example Host", "path": "one"},
                {"type": "fixture", "name": "example-host", "path": "two"},
            ],
        },
    )
    with pytest.raises(archive.ConfigError, match="host name collision"):
        archive.load_config(config)


@pytest.mark.parametrize("section", ["sources", "sinks"])
def test_nonstring_provider_type_is_config_error(tmp_path, section):
    archive = load_archive()
    config = config_for(tmp_path, {section: [{"type": [], "enabled": True}]})
    with pytest.raises(archive.ConfigError, match="unsupported enabled"):
        archive.load_config(config)


def test_init_refuses_checkout_config_before_creating_dirs(tmp_path, monkeypatch):
    archive = load_archive()
    target = tmp_path / "checkout" / "new-config" / "config.json"
    monkeypatch.setattr(archive, "CHECKOUT_ROOT", target.parents[1])
    monkeypatch.setattr(archive, "CONFIG_PATH", target)
    monkeypatch.setattr(archive, "MIRROR_ROOT", tmp_path / "mirror")
    with pytest.raises(archive.ConfigError, match="init path inside this repo"):
        archive.cmd_init(argparse.Namespace(force=True))
    assert not list(tmp_path.iterdir())


def test_pi_mirror_keeps_nested_paths(tmp_path):
    archive = load_archive()
    archive.set_archive_root(str(tmp_path))
    left = archive.mirror_path_for_harness(
        "example-host", "pi", "one/work/session.jsonl"
    )
    right = archive.mirror_path_for_harness(
        "example-host", "pi", "two/work/session.jsonl"
    )
    root_session = archive.mirror_path_for_harness(
        "example-host", "pi", "session.jsonl"
    )
    for path in (left, right, root_session):
        key = archive.s3_key_for_mirror("example-host", path)
        assert archive.mirror_path_from_s3_key("example-host", key) == path
    assert len({left, right, root_session}) == 3


def test_sync_updates_changed_equal_size_source_and_repairs_size(tmp_path):
    archive = load_archive()
    archive.set_archive_root(str(tmp_path / "mirror"))
    source_root = tmp_path / "source"
    source = source_root / "session.jsonl"
    write_jsonl(source, {"value": "a"})
    host = archive.Host(
        "example-host",
        "example-host",
        None,
        True,
        fixture=True,
        source_root=source_root,
    )
    harness = default_harnesses(archive)["claude-code"]
    target = archive.mirror_path(host.slug, source.name)

    def sync():
        stats = archive.HostStats(started=archive.utc_now())
        archive._mirror_jsonl_harness(host, harness, stats, None, False)
        assert not stats.errors
        return stats.files_downloaded

    assert sync() == 1
    assert sync() == 0
    before = source.stat().st_mtime_ns
    write_jsonl(source, {"value": "b"})
    os.utime(source, ns=(before + 1_000_000_000, before + 1_000_000_000))
    assert sync() == 1
    assert gzip.decompress(target.read_bytes()) == source.read_bytes()
    archive.size_sidecar(target).write_text("broken\n", encoding="ascii")
    assert sync() == 1
    assert archive.read_sidecar_size(target) == source.stat().st_size


def test_tmp_segment_in_transcript_name_survives_cleanup(tmp_path):
    archive = load_archive()
    archive.set_archive_root(str(tmp_path))
    target = archive.mirror_path("example-host", "session.tmp.notes.jsonl")
    archive.atomic_gzip_from_stream(io.BytesIO(b"{}\n"), target)
    stale = target.with_name(f"{target.name}.tmp.old")
    stale.write_bytes(b"interrupted")
    archive.cleanup_tmp_files()
    assert archive.list_local_mirror("example-host") == [target]
    assert archive.read_sidecar_size(target) == 3
    assert not stale.exists()


def test_remote_stream_drains_stderr_and_cleans_invalid_opencode_metadata(
    tmp_path, monkeypatch
):
    archive = load_archive()
    archive.set_archive_root(str(tmp_path / "mirror"))
    monkeypatch.setattr(archive, "SSH_DOWNLOAD_TIMEOUT", 2)
    argv = [
        sys.executable,
        "-c",
        "import sys; sys.stderr.buffer.write(b'x' * 262144); print('{}')",
    ]
    monkeypatch.setattr(archive, "remote_cat_argv", lambda *args: argv)
    target = archive.mirror_path("example-host", "session.jsonl")
    assert archive.download_remote("unused", "session.jsonl", target, 3) == 3
    monkeypatch.setattr(archive, "remote_opencode_argv", lambda *args: argv)
    monkeypatch.setattr(
        archive, "best_effort_remote_opencode_cleanup", lambda *args: None
    )
    with pytest.raises(archive.HostError, match="remote OpenCode metadata missing"):
        archive.mirror_opencode_remote("unused", "opencode.db", target)
    assert not list(target.parent.glob("*.tmp.*"))


def test_local_sqlite_snapshot_releases_persistent_lock(tmp_path, monkeypatch):
    archive = load_archive()
    source = tmp_path / "opencode.db"
    make_sqlite(source)
    monkeypatch.setattr(archive, "LOCAL_SNAPSHOT_TIMEOUT", 0.1)
    con = sqlite3.connect(source)
    try:
        con.execute("BEGIN EXCLUSIVE")
        with pytest.raises(archive.HostError, match="snapshot timed out"):
            archive.create_sqlite_snapshot(source, tmp_path)
    finally:
        con.close()
    assert not list(tmp_path.glob(".opencode-snapshot.*.db"))


def test_backstop_rejects_corrupt_download_before_promotion(tmp_path):
    archive = load_archive()
    archive.set_archive_root(str(tmp_path))
    target = archive.mirror_path("example-host", "session.jsonl")
    archive.atomic_gzip_from_stream(io.BytesIO(b"old\n"), target)

    class Client:
        bucket = "example-bucket"

        def get_object(self, _bucket, _key, dest):
            dest.write_bytes(b"invalid gzip")

    with pytest.raises(archive.s3.S3Error, match="invalid gzip"):
        archive._pull_archive(
            Client(), "example-host/projects/session.jsonl.gz", target, 5, None
        )
    assert gzip.decompress(target.read_bytes()) == b"old\n"
    assert archive.read_sidecar_size(target) == 4


def test_s3_listing_rejects_repeated_continuation_token(monkeypatch):
    archive = load_archive()
    s3 = archive.s3
    client = s3.S3Client("https://example.com", "example-bucket", "demo", "demo")
    calls = []

    def request(*_args, **kwargs):
        calls.append(kwargs["query"])
        return io.BytesIO(
            b"<ListBucketResult><IsTruncated>true</IsTruncated>"
            b"<NextContinuationToken>same</NextContinuationToken></ListBucketResult>"
        ), {}

    monkeypatch.setattr(s3.S3Client, "_request", request)
    with pytest.raises(s3.S3Error, match="repeated continuation token"):
        list(client.list_objects_v2(client.bucket, "example-host/"))
    assert len(calls) == 2


def test_unavailable_opencode_source_recovers_backup_without_overwriting_it(tmp_path):
    archive = load_archive()
    archive.set_archive_root(str(tmp_path))
    target = archive.opencode_mirror_path("example-host")
    archive.atomic_gzip_from_stream(io.BytesIO(b"old local"), target)
    archive.write_hash_sidecar(target, hashlib.sha256(b"old local").hexdigest())
    backup = b"new"
    key = archive.s3_key_for_mirror("example-host", target)

    class Client:
        bucket = "example-bucket"

        def head_object(self, _bucket, _key):
            return {
                "x-amz-meta-uncompressed-size": str(len(backup)),
                "x-amz-meta-uncompressed-sha256": hashlib.sha256(backup).hexdigest(),
            }

        def put_object(self, *_args):
            pytest.fail("stale local snapshot would replace S3")

        def list_objects_v2(self, _bucket, _prefix):
            return [{"key": key, "size": "30"}]

        def get_object(self, _bucket, _key, dest):
            dest.write_bytes(gzip.compress(backup))

    host = archive.Host("example-host", "example-host", None, True)
    stats = archive.HostStats(started=archive.utc_now())
    stats.harness("opencode").status = "absent"
    harnesses = default_harnesses(archive)
    client = Client()
    archive._run_s3_push(host, stats, harnesses, client, False)
    archive._run_s3_backstop(host, stats, harnesses, client, False)
    assert gzip.decompress(target.read_bytes()) == backup


def test_mirror_probes_actual_filesystem(tmp_path):
    archive = load_archive()
    archive.set_archive_root(str(tmp_path / "mirror"))
    (tmp_path / "Sample").touch()
    (tmp_path / "é").touch()
    assert archive._mirror_name_rules() == (
        (tmp_path / "sample").exists(),
        (tmp_path / "e\u0301").exists(),
    )
    assert not list(archive.MIRROR_ROOT.iterdir())


@pytest.mark.parametrize(
    ("names", "rules", "blocked"),
    [
        (["A.jsonl", "a.jsonl"], (True, False), True),
        (["A.jsonl", "a.jsonl"], (False, False), False),
        (["Dir/a.jsonl", "dir/b.jsonl"], (True, True), True),
        (["é.jsonl", "e\u0301.jsonl"], (False, True), True),
        (["A.jsonl", "a.jsonl"], (False, True), False),
    ],
)
def test_mirror_detects_aliases_before_writing(
    tmp_path, monkeypatch, names, rules, blocked
):
    archive = load_archive()
    archive.set_archive_root(str(tmp_path / "mirror"))
    monkeypatch.setattr(archive, "_mirror_name_rules", lambda: rules)
    paths = {n: archive.mirror_path("example", n) for n in names + ["other.jsonl"]}
    assert archive._mirror_conflicts(paths) == (set(names) if blocked else set())


def test_remote_collisions_fail_sync_without_losing_existing_file(
    tmp_path, monkeypatch
):
    archive = load_archive()
    host = archive.Host("example", "example", "fake", False)
    active = default_harnesses(archive, set(archive.HARNESS_ORDER) - {"claude-code"})
    cfg = archive.Config(hosts=[host], harnesses=active)
    monkeypatch.setattr(archive, "load_config", lambda _: cfg)
    archive.set_archive_root(str(tmp_path / "mirror"))
    target = archive.mirror_path(host.slug, "preserved.jsonl")
    target.parent.mkdir(parents=True)
    target.write_bytes(gzip.compress(b"original"))
    names = ["PRESERVED.jsonl", "Pair.jsonl", "pair.jsonl", "healthy.jsonl"]
    monkeypatch.setattr(archive, "_mirror_name_rules", lambda: (True, True))
    monkeypatch.setattr(archive, "remote_path_exists", lambda *args: True)
    monkeypatch.setattr(
        archive,
        "enumerate_remote",
        lambda *args: [archive.SourceFile(n, 30) for n in names],
    )
    copied = []
    monkeypatch.setattr(
        archive, "download_remote", lambda ssh, name, *args: copied.append(name)
    )
    args = argparse.Namespace(
        config=None,
        archive_root=str(archive.MIRROR_ROOT),
        require_s3=False,
        limit=None,
        debug=False,
    )
    assert archive.cmd_sync(args) == 1
    assert copied == ["healthy.jsonl"]
    assert gzip.decompress(target.read_bytes()) == b"original"


def test_backstop_rejects_case_collision_before_parallel_download(
    tmp_path, monkeypatch
):
    archive = load_archive()
    archive.set_archive_root(str(tmp_path / "mirror"))
    monkeypatch.setattr(archive, "_mirror_name_rules", lambda: (True, True))
    host = archive.Host("example", "example", None, True)
    stats = archive.HostStats(started=archive.utc_now())

    class Client:
        bucket = "example"

        def list_objects_v2(self, bucket, prefix):
            return [
                {"key": f"{prefix}projects/session/{name}.jsonl.gz"}
                for name in ("One", "one")
            ]

        def head_object(self, bucket, key):
            pytest.fail("conflicting keys must be rejected before scheduling transfers")

    archive._run_s3_backstop(host, stats, default_harnesses(archive), Client(), False)
    assert [e["phase"] for e in stats.errors] == ["s3_backstop_key"] * 2
    assert not list(archive.MIRROR_ROOT.rglob("*.gz"))


def test_sync_refuses_data_home_inside_checkout(tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    monkeypatch.setenv("AI_DEV_TOOLS_DATA_HOME", str(checkout))
    archive = load_archive()
    monkeypatch.setattr(archive, "CHECKOUT_ROOT", checkout)
    config = config_for(tmp_path, {"local": True, "logging": {"enabled": True}})
    assert archive.main(["sync", "--config", str(config)]) == 2
    assert not checkout.exists()


def test_mirror_repairs_corrupt_gzip_with_current_sidecars(tmp_path):
    archive = load_archive()
    archive.set_archive_root(str(tmp_path / "mirror"))
    source_path = tmp_path / "session.jsonl"
    source_path.write_bytes(b"{}\n")
    target = archive.mirror_path("example-host", "session.jsonl")
    source = archive.SourceFile("session.jsonl", 3, source_path.stat().st_mtime_ns)
    archive.download_local(source.rel_path, target, tmp_path, source.size)
    archive.source_mtime_sidecar(target).write_text(str(source.mtime_ns))
    assert not archive.needs_download(source.size, target, source)
    target.write_bytes(target.read_bytes()[:-2])
    assert archive.needs_download(source.size, target, source)


def test_unavailable_optional_providers_do_not_shadow_available_entries(tmp_path):
    archive = load_archive()
    unavailable = {"optional": True, "available": False}
    config = config_for(
        tmp_path,
        {
            "sources": [
                {"type": "fixture", **unavailable},
                {"type": "claude-code", "local": True, **unavailable},
                {"type": "fixture", "name": "example-host", "path": "./sessions"},
            ],
            "sinks": [
                {"type": "local", "path": "./unused", **unavailable},
                {"type": "local", "path": "./archive"},
                {
                    "type": "s3",
                    "enabled": True,
                    "endpoint_env": "DISABLED_ENDPOINT",
                    **unavailable,
                },
                {"type": "s3", "enabled": True, "endpoint_env": "ENABLED_ENDPOINT"},
            ],
        },
    )
    cfg = archive.load_config(config)
    assert [host.slug for host in cfg.hosts] == ["example-host"]
    assert archive.MIRROR_ROOT == tmp_path / "archive"
    assert cfg.s3_env["endpoint_url"] == "ENABLED_ENDPOINT"


def test_report_size_recovers_per_artifact(tmp_path):
    archive = load_archive()
    healthy = tmp_path / "healthy.gz"
    healthy.write_bytes(gzip.compress(b"{}\n"))
    archive.size_sidecar(healthy).write_text("invalid")
    damaged = tmp_path / "damaged.gz"
    damaged.write_bytes(bytes.fromhex("1f8b080000000000000003ff") + b"\0" * 10)
    assert archive.gzip_uncompressed_size(damaged) is None
    assert archive._file_uncompressed_size(damaged) == 0
    assert archive._file_uncompressed_size(healthy) == 3


def test_doctor_preserves_existing_probe(tmp_path):
    archive = load_archive()
    archive.set_archive_root(str(tmp_path))
    existing = tmp_path / ".doctor-write-test"
    existing.write_text("keep")
    config = config_for(tmp_path, {"local": True})
    assert archive.cmd_doctor(argparse.Namespace(config=str(config))) == 0
    assert existing.read_text() == "keep"


@pytest.mark.parametrize("days", ["0", "1000000"])
def test_failed_report_preserves_output(tmp_path, days):
    archive = load_archive()
    output = tmp_path / "existing.txt"
    output.write_text("keep")
    assert archive.main(["report", "--days", days, "--output", str(output)]) == 2
    assert output.read_text() == "keep"


@pytest.mark.parametrize(
    ("limited", "errors", "fresh"),
    [
        (True, False, False),
        (False, True, False),
        (False, False, True),
    ],
)
def test_sync_freshness_requires_full_success(
    tmp_path, monkeypatch, limited, errors, fresh
):
    archive = load_archive()
    host = archive.Host("example-host", "example-host", "ssh example-host", False)
    cfg = archive.Config(hosts=[host], harnesses=default_harnesses(archive))
    monkeypatch.setattr(archive, "load_config", lambda _path: cfg)
    archive.set_archive_root(str(tmp_path / "archive"))
    monkeypatch.setattr(archive, "DEFAULT_MIRROR_ROOT", archive.MIRROR_ROOT)
    marker = archive.MIRROR_ROOT / ".lastsync"
    monkeypatch.setattr(archive, "LASTSYNC_PATH", marker)
    monkeypatch.setattr(
        archive, "_active_harnesses_for_host", lambda *_: [cfg.harnesses["claude-code"]]
    )

    def mirror(_host, _harness, stats, limit, _verbose):
        if errors:
            stats.add_error("enumerate", "unreachable")
        return limit

    monkeypatch.setattr(archive, "_mirror_jsonl_harness", mirror)

    assert archive.cmd_sync(sync_args(tmp_path, limit=1 if limited else None)) == 0
    assert marker.exists() == fresh
    metadata = archive._load_last_sync(host.slug)
    assert (metadata["completed"] is not None) == fresh


def test_parallel_mirror_directory_creation_tolerates_peer(tmp_path, monkeypatch):
    archive = load_archive()
    root = tmp_path / "mirror"
    directory = root / "hosts"
    mkdir = Path.mkdir

    def concurrent_mkdir(path, *args, **kwargs):
        if path == directory:
            mkdir(path, exist_ok=True)
        return mkdir(path, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", concurrent_mkdir)
    archive._ensure_mirror_dir(directory, root)
    assert directory.is_dir()


def test_shell_manifest_with_symlink_and_trailing_slash(tmp_path):
    archive = load_archive()
    source = tmp_path / "source"
    source.mkdir()
    (source / "session.jsonl").write_text("{}\n")
    os.utime(source / "session.jsonl", (1, 1))
    alias = tmp_path / "alias"
    alias.symlink_to(source, target_is_directory=True)
    for root in (str(source) + "///", str(alias), str(alias) + "/"):
        result = subprocess.run(
            ["sh", "-s", "--", root],
            input=archive.REMOTE_ENUM_SH,
            text=True,
            capture_output=True,
            check=True,
        )
        assert result.stdout == "3\t1000000000\tsession.jsonl\0"


def test_opencode_replaces_invalid_hash_sidecars(tmp_path, monkeypatch):
    archive = load_archive()
    archive.set_archive_root(str(tmp_path / "mirror"))
    source = tmp_path / "opencode.db"
    make_sqlite(source)
    target = archive.opencode_mirror_path("example-host")
    archive.mirror_opencode_local(source, target)
    archive.hash_sidecar(target).write_text("invalid")
    assert archive.mirror_opencode_local(source, target)[0]
    archive.hash_sidecar(target).write_bytes(b"\xff")
    fake_ssh = tmp_path / "ssh"
    fake_ssh.write_text('#!/bin/sh\nshift\nexec sh -c "$1"\n')
    fake_ssh.chmod(0o755)
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    assert archive.mirror_opencode_remote(
        f"{fake_ssh} example-host", str(source), target
    )[0]
    assert archive.read_hash_sidecar(target)


def test_unavailable_internal_log_preserves_sync(tmp_path, monkeypatch, capsys):
    archive = load_archive()
    host = archive.Host("example-host", "example-host", None, True)
    log = tmp_path / "not-a-directory"
    log.touch()
    cfg = archive.Config(
        hosts=[host],
        harnesses=default_harnesses(archive),
        logging_enabled=True,
        log_dir=log,
    )
    calls = patch_sync(monkeypatch, archive, tmp_path, cfg)
    assert archive.cmd_sync(sync_args(tmp_path)) == 0
    assert calls
    assert "internal log unavailable" in capsys.readouterr().err


def test_s3_partial_body_and_missing_size_do_not_block_other_restores(
    tmp_path, monkeypatch
):
    archive = load_archive()
    s3 = archive.s3
    archive.set_archive_root(str(tmp_path / "mirror"))
    client = s3.S3Client("https://example.com", "example-bucket", "demo", "demo")
    host = archive.Host("example-host", "example-host", None, True)
    complete = "example-host/projects/complete.jsonl.gz"
    interrupted = "example-host/projects/interrupted.jsonl.gz"
    payload = gzip.compress(b"{}\n")

    class BrokenBody(io.BytesIO):
        def read(self, size=-1):
            raise http.client.IncompleteRead(b"partial")

    def request(_client, method, _bucket, key, **_kwargs):
        if method == "HEAD":
            return io.BytesIO(), {}
        if key == interrupted:
            return BrokenBody(), {}
        if key == complete:
            return io.BytesIO(payload), {}
        return io.BytesIO(
            f"<ListBucketResult><Contents><Key>{interrupted}</Key></Contents>"
            f"<Contents><Key>{complete}</Key></Contents></ListBucketResult>".encode()
        ), {}

    monkeypatch.setattr(s3.S3Client, "_request", request)
    stats = archive.HostStats(started=archive.utc_now())
    archive._run_s3_backstop(host, stats, default_harnesses(archive), client, False)
    assert stats.files_s3_backstop_downloaded == 1
    assert [error["phase"] for error in stats.errors] == ["s3_backstop"]
    target = archive.mirror_path_from_s3_key(host.slug, complete)
    assert archive.read_sidecar_size(target) == 3
    assert gzip.decompress(target.read_bytes()) == b"{}\n"
    assert not archive.mirror_path_from_s3_key(host.slug, interrupted).exists()


def test_s3_reports_bad_port_and_unexpected_listing(monkeypatch):
    archive = load_archive()
    s3 = archive.s3
    for name in s3.DEFAULT_ENV_NAMES.values():
        monkeypatch.setenv(name, "demo")
    monkeypatch.setenv(
        s3.DEFAULT_ENV_NAMES["endpoint_url"], "https://example.com:invalid"
    )
    assert isinstance(s3.client_from_env(), s3.InvalidEnvError)
    client = s3.S3Client("https://example.com", "example-bucket", "demo", "demo")
    monkeypatch.setattr(
        s3.S3Client, "_request", lambda *_a, **_kw: (io.BytesIO(b"<Error/>"), {})
    )
    with pytest.raises(s3.S3Error, match="did not contain a bucket listing"):
        list(client.list_objects_v2(client.bucket, ""))


def test_s3_redirect_handler_refuses_followup_request(monkeypatch):
    s3 = load_archive().s3
    client = s3.S3Client("https://example.com", "example-bucket", "demo", "demo")
    urls = []

    class StubHTTPS(urllib.request.HTTPSHandler):
        def https_open(self, request):
            urls.append(request.full_url)
            headers = Message()
            headers["Location"] = "https://example.org/redirect"
            response = urllib.response.addinfourl(
                io.BytesIO(), headers, request.full_url, 302
            )
            response.msg = "Found"
            return response

    build_opener = urllib.request.build_opener
    monkeypatch.setattr(
        urllib.request,
        "build_opener",
        lambda *handlers: build_opener(StubHTTPS(), *handlers),
    )
    with pytest.raises(s3.S3Error, match="HTTP 302"):
        client.head_object(client.bucket, "session.gz")
    assert urls == ["https://example.com/example-bucket/session.gz"]


def test_remote_archive_preserves_literal_dollar_directories(tmp_path, monkeypatch):
    archive = load_archive()
    ssh = tmp_path / "ssh"
    ssh.write_text('#!/bin/sh\nshift\nexec sh -c "$1"\n')
    ssh.chmod(0o755)
    monkeypatch.setenv("SYNTHETIC_ROOT", "wrong-path")
    monkeypatch.setenv("HOME", str(tmp_path))
    root = tmp_path / "$SYNTHETIC_ROOT"
    write_jsonl(root / "session.jsonl", {"actual": True})
    make_sqlite(root / "opencode.db")
    archive.set_archive_root(str(tmp_path / "mirror"))
    remote = f"{ssh} example-host"
    for path in (str(root), "$HOME/$SYNTHETIC_ROOT", "~/$SYNTHETIC_ROOT"):
        assert archive.remote_path_exists(remote, path, "dir")
        (source,) = archive.enumerate_remote(remote, path)
        target = archive.mirror_path("example-host", source.rel_path)
        archive.download_remote(remote, source.rel_path, target, source.size, path)
        assert json.loads(gzip.decompress(target.read_bytes())) == {"actual": True}
        assert archive.remote_path_exists(remote, f"{path}/opencode.db", "file")
        archive.mirror_opencode_remote(
            remote, f"{path}/opencode.db", archive.opencode_mirror_path("example-host")
        )


@pytest.mark.parametrize("remote", [False, True])
def test_opencode_repairs_damaged_snapshot_and_size_metadata(
    tmp_path, monkeypatch, remote
):
    archive = load_archive()
    archive.set_archive_root(str(tmp_path / "mirror"))
    source = tmp_path / "opencode.db"
    make_sqlite(source)
    target = archive.opencode_mirror_path("example-host")
    if remote:
        ssh = tmp_path / "ssh"
        ssh.write_text('#!/bin/sh\nshift\nexec sh -c "$1"\n')
        ssh.chmod(0o755)
        monkeypatch.setenv("TMPDIR", str(tmp_path))

        def sync():
            return archive.mirror_opencode_remote(
                f"{ssh} example-host", str(source), target
            )
    else:

        def sync():
            return archive.mirror_opencode_local(source, target)

    updated, size, digest = sync()
    assert updated
    archive.size_sidecar(target).write_text("bad size")
    assert sync() == (False, size, digest)
    assert archive.read_sidecar_size(target) == size
    target.write_bytes(target.read_bytes()[:-2])
    assert sync() == (True, size, digest)
    assert hashlib.sha256(gzip.decompress(target.read_bytes())).hexdigest() == digest


def test_missing_ssh_executable_does_not_mark_opencode_absent(tmp_path):
    archive = load_archive()
    archive.set_archive_root(str(tmp_path / "mirror"))
    host = archive.Host(
        "example-host", "example-host", str(tmp_path / "missing-ssh"), False
    )
    harnesses = default_harnesses(archive, set(archive.HARNESS_ORDER) - {"opencode"})
    stats = archive.process_host(host, harnesses, None)
    assert stats.completed is None
    assert stats.harness("opencode").status == "error"
    assert "could not start remote file probe" in stats.errors[0]["msg"]


def test_s3_backs_up_same_size_edits_and_repairs_corrupt_local_copy(tmp_path):
    archive = load_archive()
    archive.set_archive_root(str(tmp_path / "mirror"))
    host = archive.Host("example-host", "example-host", None, True)
    target = archive.mirror_path("example-host", "session.jsonl")
    key = archive.s3_key_for_mirror(host.slug, target)
    edited = b'{"value":2}\n'

    class Client:
        bucket = "example-bucket"
        payload = gzip.compress(b'{"value":1}\n')
        puts = 0

        def head_object(self, _bucket, _key):
            plain = gzip.decompress(self.payload)
            return {
                "x-amz-meta-uncompressed-size": str(len(plain)),
                "x-amz-meta-uncompressed-sha256": hashlib.sha256(plain).hexdigest(),
            }

        def put_object(self, _bucket, _key, source, metadata):
            assert metadata["uncompressed-sha256"] == hashlib.sha256(edited).hexdigest()
            self.payload = source.read_bytes()
            self.puts += 1

        def list_objects_v2(self, _bucket, _prefix):
            return [{"key": key, "size": str(len(self.payload))}]

        def get_object(self, _bucket, _key, dest):
            dest.write_bytes(self.payload)

    archive.atomic_gzip_from_stream(io.BytesIO(edited), target)
    harnesses = default_harnesses(archive)
    client = Client()
    stats = archive.HostStats(started=archive.utc_now())
    archive._run_s3_push(host, stats, harnesses, client, False)
    archive._run_s3_push(host, stats, harnesses, client, False)
    assert client.puts == 1
    assert gzip.decompress(client.payload) == edited
    target.write_bytes(target.read_bytes()[:-2])
    archive._run_s3_push(host, stats, harnesses, client, False)
    archive._run_s3_backstop(host, stats, harnesses, client, False)
    assert client.puts == 1
    assert gzip.decompress(target.read_bytes()) == edited


def test_failed_s3_put_keeps_verified_opencode_snapshot(tmp_path, monkeypatch):
    archive = load_archive()
    archive.set_archive_root(str(tmp_path / "mirror"))
    source = tmp_path / "opencode.db"
    make_sqlite(source)
    old = source.read_bytes()
    make_sqlite(source, "fresh")
    host = archive.Host("example-host", "example-host", None, True)
    target = archive.opencode_mirror_path(host.slug)
    key = archive.s3_key_for_mirror(host.slug, target)
    monkeypatch.setattr(archive, "_harness_local_path", lambda *_: source)

    class Client:
        bucket = "example-bucket"

        def head_object(self, _bucket, _key):
            return {
                "x-amz-meta-uncompressed-size": str(len(old)),
                "x-amz-meta-uncompressed-sha256": hashlib.sha256(old).hexdigest(),
            }

        def put_object(self, *_):
            raise archive.s3.S3Error("synthetic PUT failure")

        def list_objects_v2(self, _bucket, _prefix):
            return [{"key": key, "size": "30"}]

        def get_object(self, _bucket, _key, dest):
            dest.write_bytes(gzip.compress(old))

    harnesses = default_harnesses(archive, set(archive.HARNESS_ORDER) - {"opencode"})
    stats = archive.process_host(host, harnesses, Client())
    assert [error["phase"] for error in stats.errors] == ["s3_put"]
    assert gzip.decompress(target.read_bytes()) != old
    assert stats.files_s3_backstop_downloaded == 0


def test_offline_report_accepts_no_enabled_sources(tmp_path):
    archive = load_archive()
    mirror = tmp_path / "mirror"
    archive.set_archive_root(str(mirror))
    target = archive.mirror_path("example-host", "session.jsonl")
    archive.atomic_gzip_from_stream(io.BytesIO(b"{}\n"), target)
    config = config_for(tmp_path, {"local": False})
    output = tmp_path / "output.txt"
    assert (
        archive.main(
            [
                "report",
                "--config",
                str(config),
                "--archive-root",
                str(mirror),
                "--output",
                str(output),
            ]
        )
        == 0
    )
    assert "example-host" in output.read_text()
    assert archive.main(["sync", "--config", str(config)]) == 2


def test_s3_listing_rejects_alternating_fallback_markers(monkeypatch):
    s3 = load_archive().s3
    client = s3.S3Client("https://example.com", "example-bucket", "demo", "demo")
    markers = iter(["first", "second", "first"])

    def request(*_args, **_kwargs):
        return io.BytesIO(
            f"<ListBucketResult><IsTruncated>true</IsTruncated>"
            f"<NextMarker>{next(markers)}</NextMarker></ListBucketResult>".encode()
        ), {}

    monkeypatch.setattr(s3.S3Client, "_request", request)
    with pytest.raises(s3.S3Error, match="pagination stalled"):
        list(client.list_objects_v2(client.bucket, ""))


def test_s3_request_preserves_endpoint_route_parameters(monkeypatch):
    s3 = load_archive().s3
    client = s3.S3Client(
        "https://example.com/proxy;route=archive", "example-bucket", "demo", "demo"
    )
    urls = []

    class StubHTTPS(urllib.request.HTTPSHandler):
        def https_open(self, request):
            urls.append(request.full_url)
            response = urllib.response.addinfourl(
                io.BytesIO(), Message(), request.full_url, 200
            )
            response.msg = "OK"
            return response

    build_opener = urllib.request.build_opener
    monkeypatch.setattr(
        urllib.request,
        "build_opener",
        lambda *handlers: build_opener(StubHTTPS(), *handlers),
    )
    client.head_object(client.bucket, "session.gz")
    assert urls == ["https://example.com/proxy;route=archive/example-bucket/session.gz"]


def test_doctor_checks_mirror_after_unusable_log_path(tmp_path, capsys):
    archive = load_archive()
    archive.set_archive_root(str(tmp_path / "mirror"))
    log_dir = tmp_path / "not-a-directory"
    log_dir.touch()
    config = config_for(tmp_path, {"logging": {"enabled": True, "path": str(log_dir)}})
    assert archive.main(["doctor", "--config", str(config)]) == 1
    output = capsys.readouterr().out
    assert "error logs:" in output
    assert "ok writable data:" in output


def test_first_run_uses_local_defaults_without_writing_config(
    tmp_path, monkeypatch, capsys
):
    archive = load_archive()
    config = tmp_path / "config" / "config.json"
    source = tmp_path / "claude"
    write_jsonl(source / "session.jsonl", {"synthetic": True})
    monkeypatch.setattr(archive, "CONFIG_PATH", config)
    monkeypatch.setattr(
        archive,
        "_harness_local_path",
        lambda _host, harness: (
            source if harness.id == "claude-code" else tmp_path / "absent"
        ),
    )

    def unexpected_remote(*_args, **_kwargs):
        pytest.fail("first run must stay local")

    monkeypatch.setattr(archive, "remote_path_exists", unexpected_remote)
    monkeypatch.setattr(archive.s3, "client_from_env", unexpected_remote)
    assert archive.main(["doctor"]) == 0
    assert "ok config: built-in defaults (local only)" in capsys.readouterr().out
    assert archive.main(["sync"]) == 0
    mirrors = list(archive.MIRROR_ROOT.glob("hosts/*/projects/session.jsonl.gz"))
    assert [json.loads(gzip.decompress(path.read_bytes())) for path in mirrors] == [
        {"synthetic": True}
    ]
    assert not config.parent.exists()


@pytest.mark.parametrize("command", ["doctor", "sync"])
def test_first_run_rejects_missing_explicit_and_invalid_default_config(
    tmp_path, monkeypatch, capsys, command
):
    archive = load_archive()
    config = tmp_path / "config.json"
    monkeypatch.setattr(archive, "CONFIG_PATH", config)
    assert archive.main([command, "--config", str(config)]) == 2 - (command == "doctor")
    assert "missing config" in "".join(capsys.readouterr())

    config.write_text("[invalid")
    assert archive.main([command]) == 2 - (command == "doctor")
    assert "invalid JSON" in "".join(capsys.readouterr())


def test_host_with_different_punctuation_is_a_collision(tmp_path, monkeypatch):
    archive = load_archive()
    monkeypatch.setattr(archive.socket, "gethostname", lambda: "build-a")

    def load(name):
        hosts = [{"name": name, "ssh": "ssh example-host"}]
        return archive.load_config(config_for(tmp_path, {"hosts": hosts}))

    assert [host.local for host in load("Build-A").hosts] == [True]
    with pytest.raises(archive.ConfigError, match="host name collision"):
        load("build.a")


def shell_only_ssh(tmp_path: Path) -> str:
    ssh = tmp_path / "ssh"
    ssh.write_text(
        "#!/bin/sh\nshift\n"
        'case "$1" in *"python3 -I -c"*) exit 1 ;; esac\nexec sh -c "$1"\n'
    )
    ssh.chmod(0o755)
    return f"{ssh} example-host"


def set_mtime(path: Path, seconds: int) -> None:
    os.utime(path, (seconds, seconds))


@pytest.mark.parametrize("shell_only", [False, True])
def test_unusual_remote_names_fail_alone(tmp_path, monkeypatch, shell_only):
    archive = load_archive()
    archive.set_archive_root(str(tmp_path / "mirror"))
    source = tmp_path / "source"
    names = [
        "healthy/a.jsonl",
        "tab\tdir/b.jsonl",
        "line\ndir/c.jsonl",
        "end\n/d.jsonl",
    ]
    for name in names:
        write_jsonl(source / name, {"name": name})
    ssh = shell_only_ssh(tmp_path)
    if not shell_only:
        Path(ssh.split()[0]).write_text('#!/bin/sh\nshift\nexec sh -c "$1"\n')
    monkeypatch.setattr(archive, "_harness_remote_path", lambda _: str(source))
    stats = archive.HostStats(started=archive.utc_now())
    archive._mirror_jsonl_harness(
        archive.Host("example-host", "example-host", ssh, False),
        default_harnesses(archive)["claude-code"],
        stats,
        None,
        False,
    )
    assert stats.files_downloaded == 1
    assert archive.mirror_path("example-host", names[0]).is_file()
    assert sorted(e["path"] for e in stats.errors) == sorted(names[1:])


@pytest.mark.parametrize("shell", [["sh"], ["dash"], ["busybox", "sh"]])
def test_shell_manifest_frames_names_and_change_times(tmp_path, shell):
    if shutil.which(shell[0]) is None:
        pytest.skip(f"{shell[0]} is not installed")
    archive = load_archive()
    source = tmp_path / "source"
    names = ["a b.jsonl", "two\n\nlines.jsonl", " \\lead\t.jsonl", "future.jsonl"]
    for name in names:
        write_jsonl(source / name, {})
        set_mtime(source / name, 1_700_000_000)
    set_mtime(source / "future.jsonl", int(time.time()) + 3600)

    def run(*limits):
        output = subprocess.run(
            [*shell, "-s", "--", str(source), *limits],
            input=archive.REMOTE_ENUM_SH,
            text=True,
            capture_output=True,
            check=True,
        ).stdout
        return archive.parse_manifest(output)

    # A change time that is not safely in the past cannot prove a later match.
    assert {f.rel_path: (f.size, f.mtime_ns) for f in run()} == {
        name: (3, None if name == "future.jsonl" else 1_700_000_000 * 10**9)
        for name in names
    }
    assert len(run("2")) == 2


def test_truncated_remote_manifest_is_rejected():
    archive = load_archive()
    with pytest.raises(archive.HostError, match="invalid manifest"):
        archive.parse_manifest("3\t\tone.jsonl\0003\t\ttwo.js")


def test_remote_expand_script_parses_in_old_command_substitutions():
    # Bash 3.2, the macOS sh, ends $(...) at the first unbalanced parenthesis.
    script = load_archive().REMOTE_EXPAND_SH
    assert script.count("(") == script.count(")") > 0


def test_shell_only_sync_skips_unchanged_sessions(tmp_path, monkeypatch):
    archive = load_archive()
    archive.set_archive_root(str(tmp_path / "mirror"))
    source = tmp_path / "source" / "session.jsonl"
    write_jsonl(source, {"value": "a"})
    set_mtime(source, 1_700_000_000)
    host = archive.Host("example-host", "example-host", shell_only_ssh(tmp_path), False)
    harness = default_harnesses(archive)["claude-code"]
    monkeypatch.setattr(archive, "_harness_remote_path", lambda _: str(source.parent))

    def sync():
        stats = archive.HostStats(started=archive.utc_now())
        archive._mirror_jsonl_harness(host, harness, stats, None, False)
        assert not stats.errors
        return stats.files_downloaded

    assert [sync(), sync()] == [1, 0]
    write_jsonl(source, {"value": "b"})
    set_mtime(source, 1_700_000_001)
    assert [sync(), sync()] == [1, 0]
    target = archive.mirror_path(host.slug, source.name)
    assert gzip.decompress(target.read_bytes()) == source.read_bytes()
    set_mtime(source, int(time.time()) + 3600)
    assert [sync(), sync()] == [1, 1]


@pytest.mark.parametrize("sidecar", [None, "broken\n", "999\n"])
def test_shorter_source_never_replaces_archive_with_bad_size(tmp_path, sidecar):
    archive = load_archive()
    archive.set_archive_root(str(tmp_path / "mirror"))
    target = archive.mirror_path("example-host", "session.jsonl")
    archive.atomic_gzip_from_stream(io.BytesIO(b"complete history"), target)
    if sidecar is None:
        archive.size_sidecar(target).unlink()
    else:
        archive.size_sidecar(target).write_text(sidecar)
    assert not archive.needs_download(3, target, archive.SourceFile("x.jsonl", 3, 1))
    assert archive.needs_download(16, target, archive.SourceFile("x.jsonl", 16, 1))
    target.write_bytes(target.read_bytes()[:-2])
    assert archive.needs_download(3, target, archive.SourceFile("x.jsonl", 3, 1))


@pytest.mark.parametrize("rewrites", [False, True])
def test_mirror_accepts_its_own_name_on_a_volume_that_rewrites_names(
    tmp_path, monkeypatch, rewrites
):
    archive = load_archive()
    archive.set_archive_root(str(tmp_path / "mirror"))
    monkeypatch.setattr(archive, "_mirror_name_rules", lambda: (False, True))
    monkeypatch.setattr(archive, "_mirror_rewrites_names", lambda: rewrites)
    stored = archive.mirror_path("example", "e\u0301.jsonl")
    stored.parent.mkdir(parents=True)
    stored.touch()
    paths = {"é.jsonl": archive.mirror_path("example", "é.jsonl")}
    assert archive._mirror_conflicts(paths) == (set() if rewrites else set(paths))
    # Two source names that differ only by spelling still collide.
    paths["e\u0301.jsonl"] = stored
    assert archive._mirror_conflicts(paths) == set(paths)


def test_name_rewrite_probe_matches_this_volume_and_cleans_up(tmp_path):
    archive = load_archive()
    archive.set_archive_root(str(tmp_path / "mirror"))
    archive.MIRROR_ROOT.mkdir()
    (tmp_path / "é").touch()
    assert archive._mirror_rewrites_names() == ("é" not in os.listdir(tmp_path))
    assert not list(archive.MIRROR_ROOT.iterdir())


def test_default_report_folder_inside_checkout_is_refused(
    tmp_path, monkeypatch, capsys
):
    checkout = tmp_path / "checkout"
    monkeypatch.setenv("AI_DEV_TOOLS_DATA_HOME", str(checkout))
    archive = load_archive()
    monkeypatch.setattr(archive, "CHECKOUT_ROOT", checkout)
    monkeypatch.setattr(archive, "CONFIG_PATH", tmp_path / "missing.json")
    mirror = tmp_path / "mirror"
    mirror.mkdir()
    assert archive.main(["report", "--archive-root", str(mirror), "--output"]) == 1
    assert "inside this repo" in capsys.readouterr().err
    assert not checkout.exists()


def test_s3_smoke_keys_depend_on_the_probe_content(tmp_path, monkeypatch):
    archive = load_archive()
    config = config_for(tmp_path, {"sinks": [{"type": "s3", "enabled": True}]})
    probe = tmp_path / "probe.jsonl"

    class Client:
        bucket = "example-bucket"

        def __init__(self):
            self.objects = {}

        def put_object(self, _bucket, key, source, metadata):
            self.objects[key] = (source.read_bytes(), metadata)

        def head_object(self, _bucket, key):
            metadata = self.objects[key][1]
            return {f"x-amz-meta-{name}": value for name, value in metadata.items()}

        def get_object(self, _bucket, key, dest):
            dest.write_bytes(self.objects[key][0])

    def keys(content):
        client = Client()
        monkeypatch.setattr(archive.s3, "client_from_env", lambda _names: client)
        probe.write_text(content)
        args = argparse.Namespace(config=str(config), path=str(probe))
        assert archive.cmd_s3_smoke(args) == 0
        return set(client.objects)

    assert keys("one") == keys("one")
    assert len(keys("one")) == 2
    assert not keys("one") & keys("two")


class OpenCodeBackup:
    """An OpenCode source, its mirror and an S3 bucket that can fail per call."""

    def __init__(self, archive, tmp_path, monkeypatch):
        self.archive = archive
        self.failing = set()
        self.payload = None
        self.hashed = True
        self.source = tmp_path / "opencode.db"
        self.host = archive.Host("example-host", "example-host", None, True)
        self.target = archive.opencode_mirror_path(self.host.slug)
        self.harnesses = default_harnesses(
            archive, set(archive.HARNESS_ORDER) - {"opencode"}
        )
        monkeypatch.setattr(archive, "_harness_local_path", lambda *_: self.source)

    bucket = "example-bucket"

    def _call(self, name):
        if name in self.failing:
            raise self.archive.s3.S3Error(f"synthetic {name} failure")

    def head_object(self, _bucket, _key):
        self._call("HEAD")
        if self.payload is None:
            return None
        plain = gzip.decompress(self.payload)
        headers = {"x-amz-meta-uncompressed-size": str(len(plain))}
        if self.hashed:
            digest = hashlib.sha256(plain).hexdigest()
            headers["x-amz-meta-uncompressed-sha256"] = digest
        return headers

    def put_object(self, _bucket, _key, source, _metadata):
        self._call("PUT")
        self.payload = source.read_bytes()

    def list_objects_v2(self, _bucket, _prefix):
        if self.payload is None:
            return []
        key = self.archive.s3_key_for_mirror(self.host.slug, self.target)
        return [{"key": key, "size": str(len(self.payload))}]

    def get_object(self, _bucket, _key, dest):
        dest.write_bytes(self.payload)

    def store(self, value):
        """Replace the S3 copy with a snapshot written by another machine."""
        other = self.source.with_name("other.db")
        make_sqlite(other, value)
        self.payload = gzip.compress(other.read_bytes())

    def sync(self, *failing):
        self.failing = set(failing)
        stats = self.archive.process_host(self.host, self.harnesses, self)
        return [error["phase"] for error in stats.errors or []]

    def values(self):
        def read(payload):
            copy = self.source.with_name("read.db")
            copy.write_bytes(gzip.decompress(payload))
            with contextlib.closing(sqlite3.connect(copy)) as conn:
                return conn.execute("SELECT value FROM samples").fetchone()[0]

        return read(self.target.read_bytes()), read(self.payload)


@pytest.fixture
def opencode_backup(tmp_path, monkeypatch):
    archive = load_archive()
    archive.set_archive_root(str(tmp_path / "mirror"))
    backup = OpenCodeBackup(archive, tmp_path, monkeypatch)
    make_sqlite(backup.source, "older")
    assert backup.sync() == []
    make_sqlite(backup.source, "newer")
    assert backup.sync("PUT") == ["s3_put"]
    backup.source.unlink()
    assert backup.values() == ("newer", "older")
    return backup


def test_unuploaded_opencode_snapshot_reaches_s3_without_its_source(opencode_backup):
    assert opencode_backup.sync("PUT") == ["s3_put"]
    assert opencode_backup.values() == ("newer", "older")
    assert opencode_backup.sync() == []
    assert opencode_backup.values() == ("newer", "newer")


def test_unuploaded_opencode_snapshot_survives_a_failed_push_check(
    opencode_backup, monkeypatch
):
    archive = opencode_backup.archive
    push = archive._run_s3_push

    def push_without_head(*args):
        opencode_backup.failing = {"HEAD"}
        push(*args)
        opencode_backup.failing = set()

    monkeypatch.setattr(archive, "_run_s3_push", push_without_head)
    assert opencode_backup.sync() == ["s3_put"]
    assert opencode_backup.values() == ("newer", "older")


@pytest.mark.parametrize("state", ["recorded", "unreadable", "unhashed"])
def test_diverged_opencode_copies_are_both_kept(opencode_backup, state):
    if state == "unreadable":
        sidecar = opencode_backup.archive.s3_base_sidecar(opencode_backup.target)
        sidecar.write_bytes(b"\xff")
    elif state == "unhashed":
        opencode_backup.hashed = False
    else:
        opencode_backup.store("elsewhere, and a larger value" * 1000)
    before = opencode_backup.values()
    for _ in range(2):
        assert opencode_backup.sync() == ["s3_conflict"]
        assert opencode_backup.values() == before

    # The source settles it.
    make_sqlite(opencode_backup.source, "latest")
    assert opencode_backup.sync() == []
    assert opencode_backup.values() == ("latest", "latest")


def test_uploaded_opencode_snapshot_still_follows_a_newer_backup(opencode_backup):
    assert opencode_backup.sync() == []
    for value in ("from elsewhere", "from elsewhere again"):
        opencode_backup.store(value)
        assert opencode_backup.sync() == []
        assert opencode_backup.values() == (value, value)


def test_opencode_snapshot_from_before_s3_was_enabled_is_kept(tmp_path, monkeypatch):
    archive = load_archive()
    archive.set_archive_root(str(tmp_path / "mirror"))
    backup = OpenCodeBackup(archive, tmp_path, monkeypatch)
    make_sqlite(backup.source, "mirror only")
    assert not archive.process_host(backup.host, backup.harnesses, None).errors
    backup.source.unlink()
    backup.store("elsewhere")
    assert backup.sync() == ["s3_conflict"]
    assert backup.values() == ("mirror only", "elsewhere")


def snapshot_sessions(path: Path) -> set[str]:
    copy = path.with_name("read.db")
    copy.write_bytes(gzip.decompress(path.read_bytes()))
    try:
        with contextlib.closing(sqlite3.connect(copy)) as conn:
            return {row[0] for row in conn.execute("SELECT id FROM session")}
    finally:
        copy.unlink()


def fake_remote(tmp_path: Path) -> str:
    ssh = tmp_path / "ssh"
    ssh.write_text('#!/bin/sh\nshift\nexec sh -c "$1"\n')
    ssh.chmod(0o755)
    return f"{ssh} example-host"


@pytest.mark.parametrize("remote", [False, True])
def test_deleted_opencode_sessions_stay_archived(tmp_path, monkeypatch, remote):
    archive = load_archive()
    archive.set_archive_root(str(tmp_path / "mirror"))
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    source = tmp_path / "opencode.db"
    target = archive.opencode_mirror_path("example-host")

    def sync(value, sessions):
        make_sqlite(source, value, sessions)
        if remote:
            archive.mirror_opencode_remote(fake_remote(tmp_path), str(source), target)
        else:
            archive.mirror_opencode_local(source, target)
        return sorted(target.parent.glob("opencode-kept-*.gz"))

    assert sync("one", ["s1"]) == []
    # Growth replaces the snapshot without leaving a copy.
    assert sync("two", ["s1", "s2"]) == []
    (kept,) = sync("three", ["s2"])
    assert snapshot_sessions(kept) == {"s1", "s2"}
    # Snapshots can hold OpenCode's login tokens.
    assert {p.stat().st_mode & 0o777 for p in target.parent.iterdir()} == {0o600}
    assert snapshot_sessions(target) == {"s2"}
    assert sync("four", ["s2", "s3"]) == [kept]
    assert not list(target.parent.glob(".opencode-snapshot.*"))
    # Reports count the OpenCode archive once.
    assert archive._walk_mirror_artifacts("example-host") == [target]


def test_opencode_snapshots_that_cannot_be_compared_are_kept(tmp_path):
    archive = load_archive()
    archive.set_archive_root(str(tmp_path / "mirror"))
    source = tmp_path / "opencode.db"
    target = archive.opencode_mirror_path("example-host")
    make_sqlite(source)
    archive.atomic_gzip_from_stream(io.BytesIO(b"not a database"), target)
    archive.mirror_opencode_local(source, target)
    (kept,) = target.parent.glob("opencode-kept-*.db.gz")
    assert gzip.decompress(kept.read_bytes()) == b"not a database"
    damaged = target.read_bytes()[:-9]
    target.write_bytes(damaged)
    make_sqlite(source, "bbbb")
    archive.mirror_opencode_local(source, target)
    (kept,) = target.parent.glob("opencode-kept-*.damaged")
    assert kept.read_bytes() == damaged


def test_opencode_db_follows_xdg_data_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    standard = home / ".local/share/opencode/opencode.db"
    moved = tmp_path / "data/opencode/opencode.db"
    for path in (standard, moved):
        path.parent.mkdir(parents=True)
        make_sqlite(path, path.parts[-3])  # share or data
    ssh = fake_remote(tmp_path)
    for value, expected in (
        (str(tmp_path / "data"), moved),
        ("relative", standard),
        (None, standard),
    ):
        if value is None:
            monkeypatch.delenv("XDG_DATA_HOME")
        else:
            monkeypatch.setenv("XDG_DATA_HOME", value)
        archive = load_archive()
        archive.set_archive_root(str(tmp_path / f"mirror-{value is None}"))
        harness = default_harnesses(archive)["opencode"]
        local = archive.Host("example-host", "example-host", None, True)
        assert archive._harness_local_path(local, harness) == expected
        remote = archive._harness_remote_path(harness)
        assert archive.remote_path_exists(ssh, remote, "file")
        target = archive.opencode_mirror_path("example-host")
        archive.mirror_opencode_remote(ssh, remote, target)
        wanted = expected.parts[-3].encode()
        assert wanted in gzip.decompress(target.read_bytes())


@pytest.mark.parametrize("side", ["local", "python", "shell"])
def test_unreadable_folder_does_not_stop_other_sessions(tmp_path, monkeypatch, side):
    if os.geteuid() == 0:
        pytest.skip("root reads every folder")
    archive = load_archive()
    archive.set_archive_root(str(tmp_path / "mirror"))
    source = tmp_path / "source"
    write_jsonl(source / "good" / "a.jsonl", {})
    write_jsonl(source / "locked" / "b.jsonl", {})
    ssh = shell_only_ssh(tmp_path) if side == "shell" else fake_remote(tmp_path)
    host = archive.Host("example-host", "example-host", ssh, side == "local")
    monkeypatch.setattr(archive, "_harness_remote_path", lambda _: str(source))
    monkeypatch.setattr(archive, "_harness_local_path", lambda *_: source)
    stats = archive.HostStats(started=archive.utc_now())
    (source / "locked").chmod(0)
    try:
        archive._mirror_jsonl_harness(
            host, default_harnesses(archive)["claude-code"], stats, None, False
        )
    finally:
        (source / "locked").chmod(0o700)
    assert archive.mirror_path("example-host", "good/a.jsonl").is_file()
    assert [error["phase"] for error in stats.errors] == ["enumerate"]
    assert stats.harness("claude-code").status == "error"


def test_folder_deleted_during_the_scan_is_skipped(tmp_path, monkeypatch):
    archive = load_archive()
    write_jsonl(tmp_path / "kept" / "a.jsonl", {})
    (tmp_path / "gone").mkdir()
    scandir = os.scandir

    def racing(path):
        if Path(path).name == "gone":
            raise FileNotFoundError(path)
        return scandir(path)

    monkeypatch.setattr(archive.os, "scandir", racing)
    assert [f.rel_path for f in archive.enumerate_local(tmp_path)] == ["kept/a.jsonl"]


def test_ssh_probes_leave_the_callers_stdin_alone(tmp_path):
    ssh = tmp_path / "ssh"
    ssh.write_text("#!/bin/sh\ncat >/dev/null\nexit 1\n")
    ssh.chmod(0o755)
    code = (
        f"import sys; sys.path.insert(0, {str(ARCHIVE_PY.parent)!r}); import archive\n"
        f"ssh = {str(ssh)!r} + ' example-host'\n"
        "archive.remote_path_exists(ssh, '/synthetic', 'dir')\n"
        "archive.best_effort_remote_opencode_cleanup(ssh, 'run')\n"
        "try: archive.enumerate_remote(ssh, '/synthetic')\n"
        "except archive.HostError: pass\n"
        "print(sys.stdin.read())"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        input="still here",
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == "still here"


def test_report_window_uses_the_session_time(tmp_path, capsys):
    archive = load_archive()
    archive.set_archive_root(str(tmp_path / "mirror"))
    for name, seconds in (("old", 1_700_000_000), ("new", int(time.time()) - 60)):
        path = archive.mirror_path("example-host", f"{name}.jsonl")
        archive.atomic_gzip_from_stream(io.BytesIO(b"{}\n"), path)
        archive.source_mtime_sidecar(path).write_text(f"{seconds * 10**9}\n")
    assert archive.cmd_report(argparse.Namespace(days=7)) == 0
    assert "claude-code:1" in capsys.readouterr().out


def test_init_keeps_a_dangling_config_link(monkeypatch, capsys):
    archive = load_archive()
    archive.CONFIG_PATH.parent.mkdir(parents=True)
    archive.CONFIG_PATH.symlink_to("missing-target")
    assert archive.main(["init"]) == 0
    assert archive.CONFIG_PATH.is_symlink()
    assert "config exists" in capsys.readouterr().out


def test_empty_s3_region_uses_the_default(monkeypatch):
    s3 = load_archive().s3
    for name in s3.DEFAULT_ENV_NAMES.values():
        monkeypatch.setenv(name, "https://example.com")
    monkeypatch.setenv(s3.DEFAULT_ENV_NAMES["region"], "")
    assert s3.client_from_env().region == "us-east-1"


def test_remote_listing_keeps_names_that_are_not_utf8(tmp_path, monkeypatch, raw_name):
    name = raw_name(b"bad-\xff.jsonl")
    if name is None:
        pytest.skip("this filesystem only stores UTF-8 names")
    archive = load_archive()
    source = tmp_path / "source"
    write_jsonl(source / "good.jsonl", {})
    write_jsonl(source / name, {})
    # -I ignores PYTHON* variables; a UTF-8 locale makes text output strict.
    monkeypatch.setenv("LC_ALL", "C.UTF-8")
    ssh = tmp_path / "ssh"
    ssh.write_text('#!/bin/sh\nshift\nLC_ALL=en_US.UTF-8 exec sh -c "$1"\n')
    ssh.chmod(0o755)
    files = archive.enumerate_remote(f"{ssh} example-host", str(source))
    assert {f.rel_path for f in files} == {"good.jsonl", name}


def test_ssh_defaults_yield_to_options_in_the_command():
    augment = load_archive().augment_ssh_command
    assert augment("ssh example-host") == (
        "ssh -o StrictHostKeyChecking=accept-new -o ConnectTimeout=5 example-host"
    )
    own = "ssh -o StrictHostKeyChecking=yes -oconnecttimeout=20 example-host"
    assert augment(own) == own
    assert augment("ssh -o 'StrictHostKeyChecking yes' example-host") == (
        "ssh -o ConnectTimeout=5 -o 'StrictHostKeyChecking yes' example-host"
    )


def test_disabled_local_sink_is_refused_before_anything_is_written(tmp_path, capsys):
    archive = load_archive()
    off = {"type": "local", "enabled": False, "path": str(tmp_path / "elsewhere")}
    config = config_for(tmp_path, {"sinks": [off]})
    before = archive.MIRROR_ROOT
    assert archive.main(["sync", "--config", str(config)]) == 2
    assert "local sink cannot be disabled" in capsys.readouterr().err
    assert not (before / "hosts").exists()
    assert not (tmp_path / "elsewhere").exists()

    config = config_for(
        tmp_path, {"sinks": [off, {"type": "local", "path": "./archive"}]}
    )
    archive.load_config(config)
    assert archive.MIRROR_ROOT == tmp_path / "archive"


def test_remote_python_that_cannot_run_uses_the_shell_listing(tmp_path):
    archive = load_archive()
    write_jsonl(tmp_path / "source" / "a.jsonl", {})
    stubs = tmp_path / "bin"
    stubs.mkdir()
    python = stubs / "python3"
    python.write_text("#!/bin/sh\necho 'xcode-select: note' >&2\nexit 1\n")
    python.chmod(0o755)
    ssh = tmp_path / "ssh"
    ssh.write_text(f'#!/bin/sh\nshift\nPATH="{stubs}:$PATH" exec sh -c "$1"\n')
    ssh.chmod(0o755)
    files = archive.enumerate_remote(f"{ssh} example-host", str(tmp_path / "source"))
    assert [f.rel_path for f in files] == ["a.jsonl"]


def test_s3_env_values_with_stray_characters(monkeypatch):
    s3 = load_archive().s3
    for name in s3.DEFAULT_ENV_NAMES.values():
        monkeypatch.setenv(name, "demo\r\n")
    client = s3.client_from_env()
    assert client == s3.S3Client("demo", "demo", "demo", "demo", "demo")
    access_key = s3.DEFAULT_ENV_NAMES["access_key"]
    monkeypatch.setenv(access_key, "private\nvalue")
    error = s3.client_from_env()
    assert isinstance(error, s3.InvalidEnvError)
    assert access_key in error.message()
    assert "private" not in error.message()


def test_opencode_accepts_path_like_the_other_harnesses(tmp_path):
    archive = load_archive()
    entry = {"path": "synthetic.db"}
    cfg = archive.load_config(config_for(tmp_path, {"harnesses": {"opencode": entry}}))
    assert cfg.harnesses["opencode"].local_path == tmp_path / "synthetic.db"
