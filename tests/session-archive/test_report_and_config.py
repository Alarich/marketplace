"""The report, the commands about paths and setup, and how the config is read."""

from __future__ import annotations

import gzip
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from test_session_archive_flow import load_archive


@pytest.fixture
def archive(tmp_path, monkeypatch):
    """The program with its default config and data folders below tmp_path."""
    monkeypatch.setenv("AI_DEV_TOOLS_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("AI_DEV_TOOLS_DATA_HOME", str(tmp_path / "data"))
    module = load_archive()
    monkeypatch.setattr(module.socket, "gethostname", lambda: "box")
    return module


def store(
    archive, name: str, size: int, days_old: float, *, sized: bool = True
) -> None:
    """Put a file of `size` bytes, last changed `days_old` days ago, in the mirror."""
    path = archive.MIRROR_ROOT / "hosts" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(b"x" * size))
    stamp = time.time_ns() - int(days_old * 86400 * 10**9)
    archive.source_mtime_sidecar(path).write_text(f"{stamp}\n")
    if sized:
        archive.size_sidecar(path).write_text(f"{size}\n")


def last_sync(archive, host: str, content: object) -> None:
    path = archive.MIRROR_ROOT / "hosts" / host / ".meta" / "last-sync.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(content))


def table(out: str) -> list[str]:
    """The lines for hosts and the total, without their column widths."""
    body = out.split("-" * 100 + "\n")
    return [" ".join(line.split()) for part in body[1:] for line in part.splitlines()]


def write_config(archive, content: dict) -> None:
    archive.CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    archive.CONFIG_PATH.write_text(json.dumps(content))


# --- Report


def test_report_compares_two_windows_and_adds_up(archive, capsys):
    pi = "harnesses/pi/sessions/p"
    store(archive, "alpha/projects/p/a.jsonl.gz", 2048, 1)
    store(archive, f"alpha/{pi}/a.jsonl.gz", 1024, 6.9, sized=False)
    store(archive, f"alpha/{pi}/b.jsonl.gz", 512, 7.1)
    store(archive, f"alpha/{pi}/c.jsonl.gz", 5000, 14.1)
    store(archive, f"alpha/{pi}/clock-is-wrong.jsonl.gz", 5000, -1)
    # What belongs to a session or was kept beside it is no session.
    store(archive, "alpha/projects/p/a/subagents/b.jsonl.gz", 5000, 1)
    store(archive, "alpha/projects/p/a/tool-results/x.jsonl.gz", 5000, 1)
    database = "alpha/harnesses/opencode/latest/opencode"
    store(archive, f"{database}-kept-{'0' * 16}.db.gz", 5000, 1)
    store(archive, "beta/harnesses/codex/sessions/r.jsonl.gz", 100, 13.9)
    store(archive, "gamma/harnesses/copilot/sessions/s/events.jsonl.gz", 70, 1)
    store(archive, "gamma/harnesses/copilot/sessions/t/events.jsonl.gz", 70, 8)

    assert archive.main(["report"]) == 0
    out = capsys.readouterr().out
    assert table(out) == [
        "alpha 2 +1 3.0KB +2.5KB 4 claude-code:1,pi:1",
        "beta 0 -1 0B -100B 1 -",
        "gamma 1 0 70B 0 2 copilot:1",
        "total 3 0 3.1KB +2.4KB 7 -",
    ]
    today = datetime.now(timezone.utc).date()
    start, before = (today - timedelta(days=days) for days in (7, 14))
    assert out.startswith(
        f"=== session-archive 7-day report: {start} .. {today} (vs {before} .. {start}) ==="
    )

    assert archive.main(["report", "--days", "1"]) == 0
    assert table(capsys.readouterr().out)[-1] == "total 0 -2 0B -2.1KB 7 -"


def test_report_shows_the_state_of_the_last_sync(archive, capsys):
    store(archive, "alpha/projects/p/a.jsonl.gz", 1, 1)
    store(archive, "alpha/harnesses/pi/sessions/p/a.jsonl.gz", 1, 1)
    store(archive, "alpha/harnesses/later-tool/sessions/a.jsonl.gz", 1, 1)
    states = {
        "claude-code": {"status": "error"},
        "pi": {"status": "ok"},
        "codex": {"status": "absent"},
        "copilot": {"status": 5},
        "opencode": "damaged",
        "antigravity": {"status": ""},
        "retired-tool": {"status": "disabled"},
    }
    last_sync(archive, "alpha", {"harnesses": states})
    last_sync(archive, "beta", ["damaged"])
    last_sync(archive, "gamma", {"harnesses": "damaged"})
    assert archive.main(["report"]) == 0
    assert table(capsys.readouterr().out)[:3] == [
        (
            "alpha 3 +3 3B +3B 3 claude-code:1/error,pi:1,codex:absent,"
            "later-tool:1,retired-tool:disabled"
        ),
        "beta 0 0 0B 0 0 -",
        "gamma 0 0 0B 0 0 -",
    ]


@pytest.mark.parametrize(
    ("size", "text"),
    [
        (1023, "1023B"),
        (1024, "1.0KB"),
        (1536 * 1024, "1.5MB"),
        (1024**3, "1.0GB"),
        (5 * 1024**4, "5.0TB"),
    ],
)
def test_sizes_use_the_largest_fitting_unit(archive, size, text):
    assert archive._fmt_bytes(size) == text


def test_report_is_saved_where_it_was_asked_for(archive, tmp_path, monkeypatch, capsys):
    store(archive, "alpha/projects/p/a.jsonl.gz", 1, 1)
    monkeypatch.chdir(tmp_path)
    assert archive.main([]) == 0  # the same as `report`
    out = capsys.readouterr().out
    assert "alpha" in out
    assert not archive.DEFAULT_REPORT_DIR.exists()

    assert archive.main(["report", "--output", "new/folder/r.txt"]) == 0
    assert capsys.readouterr().out == out
    assert (tmp_path / "new/folder/r.txt").read_text() == out

    for _ in range(2):  # the second one finds the folder
        assert archive.main(["report", "--output"]) == 0
    (saved,) = archive.DEFAULT_REPORT_DIR.iterdir()
    assert saved.name in {
        f"{(datetime.now() - timedelta(minutes=minutes)).date()}_report.txt"
        for minutes in (0, 5)  # the day can change during the test
    }
    assert saved.read_text() == out


def test_report_is_not_written_through_a_link(archive, tmp_path, capsys):
    store(archive, "alpha/projects/p/a.jsonl.gz", 1, 1)
    (tmp_path / "elsewhere").mkdir()
    archive.DEFAULT_REPORT_DIR.symlink_to(tmp_path / "elsewhere")
    assert archive.main(["report", "--output"]) == 1
    assert "must not traverse symlinks" in capsys.readouterr().err
    assert not list((tmp_path / "elsewhere").iterdir())


def test_report_without_an_archive_or_with_a_wrong_window(archive, capsys):
    assert archive.main(["report"]) == 0
    assert "run `session-archive sync` first" in capsys.readouterr().out
    assert archive.main(["report", "--days", "0"]) == 2
    assert "--days must be >= 1" in capsys.readouterr().err
    assert archive.main(["report", "--days", "999999"]) == 2
    assert "--days is too large" in capsys.readouterr().err


# --- init, paths, doctor and the internal log


def test_init_keeps_an_edited_config_unless_forced(archive, capsys):
    assert archive.main(["init"]) == 0
    out = capsys.readouterr().out
    assert f"created config: {archive.CONFIG_PATH}\n" in out
    assert f"created data dir: {archive.MIRROR_ROOT}\n" in out
    assert json.loads(archive.CONFIG_PATH.read_text()) == archive.DEFAULT_CONFIG

    write_config(archive, {"local_name": "edited"})
    assert archive.main(["init"]) == 0
    assert "use --force to overwrite" in capsys.readouterr().out
    assert json.loads(archive.CONFIG_PATH.read_text()) == {"local_name": "edited"}
    assert archive.main(["init", "--force"]) == 0
    assert json.loads(archive.CONFIG_PATH.read_text()) == archive.DEFAULT_CONFIG


def test_paths_follow_the_config(archive, tmp_path, capsys):
    data = tmp_path / "data" / "session-archive"
    expected = {
        "config": str(archive.CONFIG_PATH),
        "data": str(data),
        "mirror": str(data),
        "report": str(data / "report"),
        "lastsync": str(data / ".lastsync"),
        "logs": f"{data / 'logs'} (off)",
    }

    def paths(*options: str) -> dict[str, str]:
        assert archive.main(["paths", *options]) == 0
        lines = capsys.readouterr().out.splitlines()
        return {key: value.strip() for key, value in (li.split(":", 1) for li in lines)}

    assert paths() == expected
    write_config(archive, {"logging": "damaged"})  # doctor reports it
    assert paths() == expected

    config = tmp_path / "other.json"
    sink = {"type": "local", "path": "mirror"}
    logging = {"enabled": True, "path": "logs"}
    config.write_text(json.dumps({"sinks": [sink], "logging": logging}))
    changed = {
        "config": str(config),
        "data": str(tmp_path / "mirror"),
        "mirror": str(tmp_path / "mirror"),
        "logs": f"{tmp_path / 'logs'} (enabled)",
    }
    assert paths("--config", str(config)) == {**expected, **changed}


def test_doctor_lists_what_the_config_changes(archive, tmp_path, capsys):
    fixture = tmp_path / "fixture"
    write_config(
        archive,
        {
            "local": False,
            "local_name": "unused",
            "hosts": [{"name": "far", "ssh": "ssh far"}],
            "sources": [{"type": "fixture", "name": "sample", "path": str(fixture)}],
            "harnesses": {"pi": {"enabled": False}, "codex": {"root": "codex"}},
            "sinks": [{"type": "local", "path": str(tmp_path / "mirror")}],
            "logging": {"enabled": True, "path": str(tmp_path / "logs")},
            "prune": {"days": 1},
        },
    )
    assert archive.main(["doctor"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[:5] == [
        f"ok config: {archive.CONFIG_PATH}",
        (
            "ok keys changed from defaults: local, local_name, hosts, sources, "
            "harnesses.pi, harnesses.codex, sinks.local.path, logging.enabled, "
            "logging.path, prune.days"
        ),
        "ok hosts: 2 enabled",
        f"ok logs: {tmp_path / 'logs'}",
        f"ok writable data: {tmp_path / 'mirror'}",
    ]
    write_config(archive, {})
    archive.set_archive_root(str(archive.DEFAULT_MIRROR_ROOT))
    assert archive.main(["doctor"]) == 0
    assert (
        f"ok logs: disabled (default {archive.DEFAULT_LOG_DIR})\n"
        in capsys.readouterr().out
    )


def test_doctor_fails_when_the_archive_cannot_be_written(archive, tmp_path, capsys):
    blocked = tmp_path / "file"
    blocked.write_text("keep")
    write_config(archive, {"sinks": [{"type": "local", "path": str(blocked)}]})
    assert archive.main(["doctor"]) == 1
    out = capsys.readouterr().out
    assert "error writable data:" in out and "ok writable data" not in out
    assert blocked.read_text() == "keep"


def test_internal_log_names_each_command(archive, tmp_path):
    write_config(
        archive, {"logging": {"enabled": True, "path": str(tmp_path / "new/logs")}}
    )
    for command in ("sync", "report", "prune"):
        assert archive.main([command]) == 0
    text = (tmp_path / "new/logs/session-archive.log").read_text()
    assert [line.split(" ", 1)[1] for line in text.splitlines()] == [
        "start command=sync",
        "start command=report",
        "start command=prune",
    ]


# --- Config


@pytest.mark.parametrize(
    ("config", "message"),
    [
        ({"hosts": [{"name": 1, "ssh": "ssh x"}]}, "hosts[0].name must be"),
        ({"hosts": [{"name": " ", "ssh": "ssh x"}]}, "hosts[0].name must be"),
        ({"hosts": [{"name": "x", "ssh": " "}]}, "hosts[0].ssh must be"),
        ({"sources": [{"type": "fixture", "name": 1, "path": "x"}]}, "[0].name must"),
        ({"sources": [{"type": "fixture", "name": "", "path": "x"}]}, "[0].name must"),
        ({"sources": [{"type": "fixture", "name": "x", "path": 1}]}, "[0].path must"),
        ({"sources": [{"type": "fixture", "name": "x", "path": ""}]}, "[0].path must"),
        ({"harnesses": {"pi": {"root": 1}}}, "harnesses.pi.root must be"),
        ({"harnesses": {"pi": {"root": " "}}}, "harnesses.pi.root must be"),
        ({"harnesses": {"pi": {"root": "a\nb"}}}, "harnesses.pi.root must be"),
        ({"logging": {"path": 1}}, "'logging.path' must be"),
        ({"logging": {"path": " "}}, "'logging.path' must be"),
        ({"local": False}, "no enabled hosts"),
    ],
)
def test_wrong_config_stops_sync_before_it_writes(archive, capsys, config, message):
    write_config(archive, config)
    assert archive.main(["sync"]) == 2
    err = capsys.readouterr().err
    assert err.startswith("config error: ") and message in err
    assert not archive.MIRROR_ROOT.exists()


@pytest.mark.parametrize(
    ("config", "key"),
    [
        ({"hosts": [{"name": "x", "ssh": "ssh x", "extra": 1}]}, "hosts[0].extra"),
        ({"sources": [{"type": "claude-code", "extra": 1}]}, "sources[0].extra"),
        ({"harnesses": {"pi": {"extra": 1}}}, "harnesses.pi.extra"),
        ({"prune": {"extra": 1}}, "prune.extra"),
    ],
)
def test_unknown_config_keys_are_named(archive, capsys, config, key):
    write_config(archive, {**config, "local": True})
    archive.load_config()
    assert capsys.readouterr().err == f"warning: unknown config key '{key}' ignored\n"


def test_config_root_may_contain_spaces(archive, tmp_path):
    root = tmp_path / "my sessions"
    write_config(archive, {"harnesses": {"pi": {"root": str(root)}}})
    assert archive.load_config().harnesses["pi"].local_path == root


def test_own_name_under_hosts_is_skipped_with_a_note(archive, capsys):
    write_config(archive, {"hosts": [{"name": "BOX", "ssh": "ssh box"}]})
    assert [host.local for host in archive.load_config().hosts] == [True]
    assert "hosts[0].name matches local hostname" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("source", "local"),
    [
        ({"type": "claude-code", "local": True}, True),
        ({"type": "claude-code", "local": True, "enabled": False}, False),
        ({"type": "claude-code"}, False),
        ({"type": "claude-code", "local": True, "available": False}, True),
        (
            {
                "type": "claude-code",
                "local": True,
                "optional": True,
                "available": False,
            },
            False,
        ),
        ({"type": "fixture", "name": "x", "path": "x", "local": True}, False),
    ],
)
def test_older_sources_list_says_whether_this_machine_is_archived(
    archive, source, local
):
    write_config(archive, {"sources": [source]})
    hosts = archive.load_config(require_hosts=False).hosts
    assert any(host.name == "box" for host in hosts) is local


def test_relative_archive_root_is_below_the_current_folder(
    archive, tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    assert archive.main(["sync", "--archive-root", "here"]) == 0
    assert (Path("here") / "hosts/box/.meta/last-sync.json").is_file()
    assert archive.MIRROR_ROOT == tmp_path / "here"
    assert not archive.DEFAULT_MIRROR_ROOT.exists()
