"""config.py and versions.py: what a backup takes and refuses, and which saved version is which."""

import importlib.util
import json
import sqlite3
import stat
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[2] / "drive-backup"


def load(name):
    spec = importlib.util.spec_from_file_location(
        f"drive_backup_{name}", PLUGIN / f"{name}.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


config = load("config")
versions = load("versions")
growth = load("growth")


def test_growth_ranges():
    day = growth.DAY
    samples = [(0, 100), (day, 110), (day * 3, 150)]
    result = growth.report(samples, 250)
    assert "+50 bytes in 3.0 days (+16.7 bytes/day)" in result
    assert "5.0 to 10.0" in result
    flat = [*samples, (4 * day, 150)]
    assert "5.0 to unknown" in growth.report(flat, 250)
    assert "4.0 to unknown" in growth.report(flat, 250, 170)
    assert "No measured growth" in growth.report([(0, 99), (day, 98)], 110)
    assert "No measured growth" in growth.report([(0, 99), (day, 99)], 110)
    assert "Measure again" in growth.report([(0, 99)], None)


@pytest.mark.parametrize(
    "before,after,last", [(b"busy", b"", b""), (b"", b"busy", b""), (b"", b"", b"new")]
)
def test_growth_rejects_an_overlapping_backup(
    tmp_path, monkeypatch, before, after, last
):
    identity = "a" * 64
    state = tmp_path / identity
    state.write_text("[[0, 100]]")
    replies = iter(
        [
            json.dumps({"id": identity}),
            b"",
            before,
            b'{"bytes":200,"count":2,"sizeless":0}',
            after,
            last,
        ]
    )
    monkeypatch.setattr(
        growth.subprocess, "check_output", lambda command: next(replies)
    )
    with pytest.raises(ValueError, match="Retry between backups"):
        growth.measure(tmp_path, "remote:repo", None, ["restic"])
    assert state.read_text() == "[[0, 100]]"


def test_growth_holds_only_complete_daily_samples(tmp_path, monkeypatch):
    state = tmp_path / ("a" * 64)
    config = {"id": state.name}
    data = {"count": 2, "bytes": 100, "sizeless": 0}

    def read(command):
        if command == ["restic", "--no-lock", "cat", "config"]:
            return json.dumps(config)
        if command in (
            ["restic", "--no-lock", "list", "locks"],
            ["restic", "--no-lock", "list", "snapshots"],
        ):
            return b""
        assert command == ["rclone", "size", "--json", "--", "remote:repo"]
        return json.dumps(data)

    monkeypatch.setattr(growth.subprocess, "check_output", read)
    now = 0
    monkeypatch.setattr(growth.time, "time", lambda: now)

    def measure():
        return growth.measure(tmp_path, "remote:repo", 1000, ["restic"])

    for tick in range(32):
        now = tick * growth.DAY
        data["bytes"] += 1
        measure()
    saved = state.read_bytes()
    assert len(json.loads(saved)) == 31
    assert json.loads(saved)[0] == [growth.DAY, 102]
    now += 10
    data["bytes"] += 10
    result = measure()
    assert "+30 bytes" in result and "Repository: 142 bytes" in result
    assert saved == state.read_bytes()
    for field, invalid in (
        ("sizeless", 1),
        ("count", 0),
        ("bytes", -1),
        ("bytes", True),
    ):
        previous = data[field]
        data[field] = invalid
        with pytest.raises(ValueError):
            measure()
        data[field] = previous
    del data["sizeless"]
    with pytest.raises(KeyError):
        measure()
    data["sizeless"] = 0
    now = 0
    with pytest.raises(ValueError, match="Clock"):
        measure()
    assert state.read_bytes() == saved
    for content in ("{}", "[]", "[[1,2],[0,3]]", "broken"):
        state.write_text(content)
        with pytest.raises(ValueError):
            measure()
        assert state.read_text() == content
    config["id"] = "../invalid"
    with pytest.raises(ValueError, match="identity"):
        measure()


def test_recovery_architectures(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    tool = tmp_path / "restic"
    assert config.tool_architecture("restic") == "unknown"
    for machine, label in ((62, "x86_64"), (183, "aarch64"), (0, "unknown")):
        tool.write_bytes(b"\x7fELF\x02\x01" + bytes(12) + machine.to_bytes(2, "little"))
        tool.chmod(0o755)
        assert config.tool_architecture("restic") == label
    tool.write_bytes(b"#!/bin/sh\nexit 1\n")
    assert config.tool_architecture("restic") == "unknown"
    monkeypatch.setattr(config.shutil, "which", lambda name: str(tmp_path / "gone"))
    assert config.tool_architecture("restic") == "unknown"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AI_DEV_TOOLS_DATA_HOME", str(tmp_path / "data"))
    return tmp_path / "home"


@pytest.fixture
def path(tmp_path):
    folder = tmp_path / "config/drive-backup"
    folder.mkdir(parents=True)
    return folder / "config.json"


def write(path, **values):
    path.write_text(json.dumps(values))
    return path


@pytest.mark.parametrize(
    "values, message",
    [
        ({"sources": "~/code"}, "sources must be a list"),
        ({"sources": ["~/code", 5]}, "sources must be a list"),
        ({"sources": ["~/code", ""]}, "sources must be a list"),
        # A line break would become two paths.
        ({"exclude": ["a\nb"]}, "exclude must be a list"),
        ({"private": ["~/.ssh"]}, "private must be an object"),
        ({"private": {"sources": None}}, "private.sources must be a list"),
        ({"recovery": {"crontab": 1}}, "recovery.crontab must be a bool"),
        ({"password_file": None}, "password_file must be a str"),
        ({"remote": ""}, "remote must be"),
        ({"remote": "--config=x"}, "remote must be"),
    ],
)
def test_a_wrong_value_stops_the_backup(path, values, message):
    with pytest.raises(config.ConfigError) as error:
        config.load(write(path, **values))
    assert message in str(error.value)


@pytest.mark.parametrize("text", ["[]", "{", '"x"'])
def test_a_file_that_is_no_config_is_refused(path, text):
    path.write_text(text)
    with pytest.raises(config.ConfigError):
        config.load(path)


def test_missing_keys_take_the_default_and_unknown_ones_are_named(path):
    write(path, private={"sources": ["~/.ssh"], "leave_out": ["x"]}, source=["~/code"])
    loaded, warnings = config.load(path)
    assert loaded == {
        **config.DEFAULTS,
        "private": {"sources": ["~/.ssh"], "exclude": [], "sqlite": []},
    }
    assert sorted(warnings) == [
        "unknown key ignored: private.leave_out",
        "unknown key ignored: source",
    ]
    # The next config starts from the defaults again.
    assert config.load(write(path))[0]["private"] == {
        "sources": [],
        "exclude": [],
        "sqlite": [],
    }


def exported(path, target):
    target.mkdir()
    loaded, _ = config.load(path)
    config.export(loaded, path, target)
    return {
        file.name: file.read_text()
        if file.suffix == ".md"
        else file.read_text().splitlines()
        for file in target.iterdir()
    }


def test_each_backup_gets_its_own_paths_and_rules(home, path, tmp_path):
    write(
        path,
        remote="gdrive:x",
        sources=["~/code", "/srv/notes"],
        exclude=["~/code/keys", "*.iso"],
        private={"sources": ["~/.ssh"], "exclude": ["~/.ssh/old"]},
        recovery={"settings": [".bashrc"], "crontab": True},
    )
    files = exported(path, tmp_path / "out")
    assert files["sources.repo"] == [f"{home}/code", "/srv/notes"]
    assert files["sources.private"] == [f"{home}/.ssh"]
    ordinary, private = files["exclude.repo"], files["exclude.private"]
    assert {f"{home}/code/keys", "*.iso"} <= set(ordinary) - set(private)
    assert f"{home}/.ssh/old" in set(private) - set(ordinary)
    assert "node_modules" in ordinary and "node_modules" in private
    assert files["settings"] == [".bashrc"]
    assert files["crontab"] == ["1"]
    assert files["recovery"] == [str(path.parent / "recovery")]
    # The page on Drive says which paths are encrypted.
    before, after = files["CONTENTS.md"].split("## private (encrypted)")
    assert "~/code" in before and "~/.ssh" not in before
    assert "~/.ssh" in after
    write(path)
    empty = exported(path, tmp_path / "empty")
    assert empty["crontab"] == [] and empty["settings"] == []
    assert "(nothing)" in empty["CONTENTS.md"]


def test_a_dollar_sign_in_an_exclude_rule_is_no_variable(home, path, tmp_path):
    # restic replaces $NAME in the file, and "$$" by "$".
    write(
        path,
        password_file="/x/st$x/password",
        exclude=["$RECYCLE.BIN", "$HOME/a", "${HOME}/b", "${NONE_SUCH}/c", "end$"],
        private={"exclude": ["$RECYCLE.BIN"]},
    )
    files = exported(path, tmp_path / "out")
    rules = {"$$RECYCLE.BIN", "$HOME/a", "${HOME}/b", "$${NONE_SUCH}/c", "end$$"}
    assert rules <= set(files["exclude.repo"])
    for name in ("exclude.repo", "exclude.private"):
        assert {"$$RECYCLE.BIN", "/x/st$$x/password"} <= set(files[name])


def test_every_place_of_the_password_is_left_out_of_both_backups(home, path, tmp_path):
    real = tmp_path / "real [1]"
    real.mkdir()
    (real / "key").write_text("x")
    (path.parent / "linked").symlink_to(real)
    # A relative path belongs to the folder of the config.
    write(path, password_file="linked/key")
    files = exported(path, tmp_path / "out")
    assert files["password_file"] == [str(real / "key")]
    for name in ("exclude.repo", "exclude.private"):
        for place in (
            f"{tmp_path}/real \\[1\\]/key",
            f"{tmp_path}/data/drive-backup/password",
        ):
            # While set-password works, the key is in a file that ends in .new.
            assert {place, f"{place}.new"} <= set(files[name])


def test_a_linked_data_folder_is_left_out_under_both_names(home, path, tmp_path):
    (tmp_path / "disk/drive-backup").mkdir(parents=True)
    (tmp_path / "data").symlink_to(tmp_path / "disk")
    files = exported(write(path), tmp_path / "out")
    assert files["password_file"] == [f"{tmp_path}/data/drive-backup/password"]
    for place in ("data", "disk"):
        assert f"{tmp_path}/{place}/drive-backup/password" in files["exclude.repo"]


def test_init_writes_a_private_folder_once(home, tmp_path):
    path = tmp_path / "new/ai-dev-tools/drive-backup/config.json"
    assert config.init(path, False) == 0
    assert config.load(path) == (config.DEFAULTS, [])
    for folder in (path.parent, tmp_path / "data/drive-backup"):
        assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    path.write_text('{"sources": ["~/mine"]}')
    with pytest.raises(config.ConfigError, match="already exists"):
        config.init(path, False)
    assert config.load(path)[0]["sources"] == ["~/mine"]
    config.init(path, True)
    assert config.load(path)[0]["sources"] == []


def test_init_refuses_the_repository(home, tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    (checkout / ".claude-plugin").mkdir(parents=True)
    (checkout / ".claude-plugin/marketplace.json").write_text("{}")
    (checkout / "drive-backup").mkdir()
    monkeypatch.setattr(config, "ROOT", checkout / "drive-backup")
    with pytest.raises(config.ConfigError, match="outside the repository"):
        config.init(checkout / "deep/config.json", False)
    assert not (checkout / "deep").exists()
    assert config.init(tmp_path / "elsewhere/config.json", False) == 0


class Doctor:
    """doctor with only the given programs installed."""

    def __init__(self, tmp_path, path, monkeypatch, capsys):
        self.commands = tmp_path / "commands"
        self.commands.mkdir()
        self.path, self.capsys = path, capsys
        self.password = tmp_path / "pass word"
        self.password.write_text("x\n")
        self.password.chmod(0o600)
        self.program("restic")
        self.program("rclone")
        monkeypatch.setenv("PATH", str(self.commands))

    def program(self, name, text="exit 0"):
        (self.commands / name).write_text(f"#!/bin/sh\n{text}\n")
        (self.commands / name).chmod(0o755)

    def needed(self, **values):
        write(self.path, **{"password_file": str(self.password), **values})
        status = config.doctor(self.path)
        lines = self.capsys.readouterr().out.splitlines()
        needed = [line for line in lines if line.startswith("needed: ")]
        assert (status, lines[-1]) == ((1, "not ready") if needed else (0, "ok"))
        return needed


@pytest.fixture
def doctor(home, tmp_path, path, monkeypatch, capsys):
    return Doctor(tmp_path, path, monkeypatch, capsys)


def test_doctor_names_a_missing_program(doctor):
    assert doctor.needed(remote="/x", sources=["/a"]) == []
    (doctor.commands / "restic").unlink()
    assert doctor.needed(remote="/x", sources=["/a"]) == ["needed: install restic"]
    doctor.program("restic")
    (doctor.commands / "rclone").unlink()
    assert doctor.needed(remote="gdrive:x", sources=["/a"]) == [
        "needed: install rclone"
    ]


def test_doctor_checks_paths_and_password(doctor):
    assert "add at least one path" in doctor.needed(remote="/x")[0]
    private = {"remote": "/x", "private": {"sources": ["/a"]}}
    assert doctor.needed(**private) == []
    for mode in (0o640, 0o604):
        doctor.password.chmod(mode)
        (line,) = doctor.needed(**private)
        assert "others can read the password" in line
        assert line.endswith(f"chmod 600 '{doctor.password}'")
    doctor.password.chmod(0o600)
    doctor.password.write_text("")
    assert "set-password" in doctor.needed(**private)[0]
    doctor.password.unlink()
    assert "set-password" in doctor.needed(**private)[0]
    assert doctor.needed(remote="/x", sources=["/a"]) == []


def test_doctor_needs_gitleaks_only_for_the_copied_settings(doctor):
    recovery = {"settings": [".bashrc"]}
    (line,) = doctor.needed(remote="/x", sources=["/a"], recovery=recovery)
    assert "install gitleaks" in line
    assert doctor.needed(remote="/x", sources=["/a"]) == []
    doctor.program("gitleaks")
    assert doctor.needed(remote="/x", sources=["/a"], recovery=recovery) == []


def test_doctor_asks_the_remote(doctor):
    doctor.program("rclone", 'case "$*" in "lsf "*" gdrive:") exit 0 ;; esac\nexit 3')
    assert doctor.needed(remote="gdrive:deep/x", sources=["/a"]) == []
    (line,) = doctor.needed(remote="other:deep/x", sources=["/a"])
    assert "rclone lsf other:" in line


def test_doctor_does_not_wait_for_ever_for_the_remote(doctor, monkeypatch):
    def slow(command, **options):
        raise subprocess.TimeoutExpired(command, options["timeout"])

    monkeypatch.setattr(config.subprocess, "run", slow)
    (line,) = doctor.needed(remote="gdrive:x", sources=["/a"])
    assert "rclone lsf gdrive:" in line


def run_config(*args):
    return subprocess.run(
        [sys.executable, str(PLUGIN / "config.py"), *map(str, args)],
        capture_output=True,
        text=True,
        check=False,
    )


def test_command_line_exit_codes(home, path, tmp_path):
    result = run_config("--config", path, "export", tmp_path)
    assert result.returncode == 2 and "drive-backup init" in result.stderr
    # The alert after a failed backup needs the data folder even then.
    result = run_config("--config", path, "data")
    assert (result.returncode, result.stdout) == (0, f"{tmp_path}/data/drive-backup\n")
    write(path, colour="blue")
    result = run_config("--config", path, "export", tmp_path)
    assert result.returncode == 0
    assert "unknown key ignored: colour" in result.stderr
    assert (tmp_path / "remote").read_text() == "gdrive:drive-backup"


@pytest.mark.parametrize(
    "earlier, later",
    [
        ("2026-03-29T01:59:59+01:00", "2026-03-29T01:00:00Z"),
        ("2026-01-01T10:00:00+02:00", "2026-01-01T09:00:00+00:00"),
        ("2026-01-01T10:00:00Z", "2026-01-01T10:00:00.000000001Z"),
        ("2026-01-01T10:00:00.09Z", "2026-01-01T10:00:00.1Z"),
        ("2026-01-01T00:30:00+01:00", "2025-12-31T18:45:00-05:00"),
    ],
)
def test_times_sort_by_the_moment(earlier, later):
    assert versions.instant(earlier) < versions.instant(later)


def test_the_same_moment_is_equal_however_it_is_written():
    assert versions.instant("2026-01-01T10:00:00.5Z") == versions.instant(
        "2026-01-01T12:00:00.500+02:00"
    )
    with pytest.raises(ValueError, match="RFC 3339"):
        versions.instant("2026-01-01 10:00")


def snap(number):
    return {"id": snap_id(number), "time": f"2026-01-0{number}T10:00:00Z"}


def snap_id(number):
    """Ids are random in restic, so here they sort against the time."""
    return f"{10 - number}" * 12


def hit(number, size=1, path="/a", **times):
    old = "2025-12-01T00:00:00Z"
    match = {"path": path, "type": "file", "size": size, "mtime": old, "ctime": old}
    return {"snapshot": snap_id(number), "matches": [{**match, **times}]}


def rows(result, path="/a"):
    return [10 - int(row["snapshot"][0]) for row in result[path]["rows"]]


def test_versions_are_ordered_by_snapshot_time_and_equal_neighbours_are_one():
    # restic gives no order. The content went from 1 byte to 2 and back.
    snapshots = [snap(4), snap(1), snap(3), snap(2)]
    found = [hit(3, size=2), hit(1), hit(4), hit(2)]
    result = versions.distinct_versions(found, snapshots)
    # The first content was in snapshots 1 and 2, of which the newer one is named.
    assert rows(result) == [4, 3, 2]
    assert result["/a"]["in_latest"]
    assert result["/a"]["last_seen"] == snap(4)["time"]


def test_an_edit_that_keeps_size_and_modification_time_is_a_version():
    found = [hit(1), hit(2, ctime="2025-12-02T00:00:00Z")]
    assert rows(versions.distinct_versions(found, [snap(1), snap(2)])) == [2, 1]
    found = [hit(1), hit(2, mtime="2025-12-02T00:00:00Z")]
    assert rows(versions.distinct_versions(found, [snap(1), snap(2)])) == [2, 1]
    # A file that became a folder.
    found = [hit(1), hit(2, type="dir")]
    assert rows(versions.distinct_versions(found, [snap(1), snap(2)])) == [2, 1]


def test_a_deleted_and_a_renamed_file_say_where_they_were_last():
    snapshots = [snap(1), snap(2), snap(3)]
    found = [hit(1, path="/old"), hit(2, path="/old"), hit(3, path="/new")]
    result = versions.distinct_versions(found, snapshots)
    assert not result["/old"]["in_latest"]
    assert result["/old"]["last_seen"] == snap(2)["time"]
    assert rows(result, "/old") == [2]
    assert result["/new"]["in_latest"]


def test_a_snapshot_that_is_gone_is_ignored():
    found = [hit(1), hit(9, size=5), {"snapshot": snap_id(2), "matches": None}]
    assert rows(versions.distinct_versions(found, [snap(1), snap(2)])) == [1]


def test_the_listing_names_the_snapshot_to_get(tmp_path, monkeypatch, capsys):
    found, snapshots = tmp_path / "found", tmp_path / "snapshots"
    monkeypatch.setattr(sys, "argv", ["versions.py", str(found), str(snapshots)])
    snapshots.write_text(json.dumps([snap(1), snap(2), snap(3)]))
    found.write_text(json.dumps([hit(1, size=1234), hit(2, type="dir")]))
    assert versions.main() == 0
    heading, newest, oldest = capsys.readouterr().out.splitlines()
    assert heading == "/a  [not in the latest backup; last seen 2026-01-02T10:00]"
    assert newest.split() == [
        snap_id(2)[:8],
        "modified",
        "2025-12-01",
        "00:00:00",
        "dir",
    ]
    assert oldest.split()[0] == snap_id(1)[:8]
    assert oldest.endswith("1,234 bytes")
    # restic prints null when it finds nothing.
    for nothing in ("null", "[]"):
        found.write_text(nothing)
        assert versions.main() == 1
        assert "Not found" in capsys.readouterr().err


@pytest.mark.parametrize(
    "names", [["relative.db"], ["/one/app.db", "/two/app.db"], ["/tmp/app.db-wal"]]
)
def test_reject_ambiguous_sqlite_sources(path, tmp_path, names):
    write(path, private={"sqlite": names})
    with pytest.raises(config.ConfigError, match="private.sqlite"):
        exported(path, tmp_path / "out")


def test_sqlite_paths_private_and_literal(home, path, tmp_path):
    base = home / "folder" / "reading[1].db"
    write(path, private={"sqlite": ["~/folder/reading[1].db"]})
    files = exported(path, tmp_path / "out")
    assert files["sqlite"] == [str(base)]
    for target in ("repo", "private"):
        for suffix in ("", "-wal", "-shm", "-journal"):
            assert config.literal(base) + suffix in files["exclude." + target]
    assert "reading" not in files["CONTENTS.md"]
    write(path, private={"sqlite": [str(base)]}, recovery={"settings": ["folder"]})
    with pytest.raises(config.ConfigError, match="private.sqlite"):
        exported(path, tmp_path / "overlap")


def test_sqlite_snapshot_rejects_bad_evidence(tmp_path):
    module = load("sqlite_export")
    with pytest.raises(ValueError):
        module.snapshot_id([{"message_type": "summary", "snapshot_id": "latest"}])
    (tmp_path / "test.db").write_bytes(b"not empty")
    with pytest.raises(ValueError, match="missing"):
        module.verify(tmp_path, ["/state/test.db"], [])
    with pytest.raises(ValueError, match="missing"):
        module.verify(tmp_path, ["/state/gone.db"], [])
    module.verify(
        tmp_path,
        ["/state/test.db"],
        [{"path": str(tmp_path / "test.db"), "type": "file", "size": 9}],
    )


def test_sqlite_backup_rejects_journalled_apps_and_interruptions(tmp_path, monkeypatch):
    module = load("sqlite_export")
    source = tmp_path / "input.db"
    stage = tmp_path / "export.db"
    with pytest.raises(ValueError, match="invalid"):
        module.copy(source, stage)
    with closing(sqlite3.connect(source)) as live:
        live.execute("CREATE TABLE knowledge_decisions(n)")
        with pytest.raises(ValueError, match="checkpoint"):
            module.copy(source, stage)
        live.execute("DROP TABLE knowledge_decisions")
        live.execute("CREATE TABLE edits(n)")
        live.execute("INSERT INTO edits VALUES(7)")
        live.commit()
        ticks = iter([0, 301])
        with monkeypatch.context() as context:
            context.setattr(module.time, "monotonic", lambda: next(ticks))
            with pytest.raises(TimeoutError):
                module.copy(source, stage)
        assert live.execute("SELECT n FROM edits").fetchone() == (7,)


def test_sqlite_rollback_protections_must_follow_reinclusions(home, path, tmp_path):
    db = home / "state" / "app.db"
    stage = tmp_path / "data/drive-backup/sqlite-exports"
    rules = [str(stage)] + [str(db) + end for end in ("", "-wal", "-shm", "-journal")]
    options = dict(sources=[str(home)], private={"sqlite": [str(db)]})
    for i, negate in enumerate(("!*.db", "  !*-wal", "!**/sqlite-exports", "$RULE")):
        write(path, **options, exclude=[*rules, negate])
        with pytest.raises(config.ConfigError, match="protect private.sqlite"):
            exported(path, tmp_path / f"bad{i}")
        write(path, **options, exclude=[negate, *rules])
        assert exported(path, tmp_path / f"good{i}")["sqlite"] == [str(db)]
