"""Connections made to SSH hosts, counted against a local fake."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import shlex
import sys
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
ARCHIVE_PY = ROOT / "session-archive" / "archive.py"
FILES = 5


def load_archive():
    sys.path.insert(0, str(ARCHIVE_PY.parent))
    loader = importlib.machinery.SourceFileLoader(
        "session_archive_counts", str(ARCHIVE_PY)
    )
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    loader.exec_module(module)
    return module


class Archive:
    """A mirror of FILES sessions."""

    def __init__(self, tmp_path, monkeypatch):
        self.module = load_archive()
        self.module.set_archive_root(str(tmp_path / "mirror"))
        self.host = self.module.Host("example-host", "example-host", None, True)
        self.root = tmp_path / "sessions"
        self.root.mkdir()
        self.harnesses = {
            name: self.module.HarnessConfig(definition, enabled=name == "claude-code")
            for name, definition in self.module.HARNESS_DEFINITIONS.items()
        }
        monkeypatch.setattr(self.module, "_harness_local_path", lambda *_: self.root)
        for index in range(FILES):
            self.write(index, b'{"n":1}\n')

    def write(self, index, data):
        (self.root / f"s{index}.jsonl").write_bytes(data)

    def sync(self):
        self.stats = self.module.process_host(self.host, self.harnesses)


@pytest.fixture
def archive(tmp_path, monkeypatch):
    return Archive(tmp_path, monkeypatch)


def test_damaged_copy_with_a_tmp_segment_survives_cleanup(archive):
    root = archive.module.MIRROR_ROOT / "hosts" / "example-host" / "projects"
    root.mkdir(parents=True)
    kept = root / "a.tmp.b.jsonl.gz.0123456789abcdef.damaged"
    kept.touch()
    archive.module.cleanup_tmp_files()
    assert kept.exists()


def test_name_that_is_not_utf8_stops_no_other_file(archive, raw_name):
    name = raw_name(b"a-bad-\xff.jsonl")
    if name is None:
        pytest.skip("this filesystem only stores UTF-8 names")
    (archive.root / name).write_bytes(b"{}\n")
    archive.sync()
    assert not archive.stats.errors
    assert archive.stats.files_downloaded == FILES + 1
    assert archive.module.mirror_path("example-host", name).is_file()


# Stands in for OpenSSH: "connect" is a new connection, "reuse" a shared one.
FAKE_SSH = r"""#!/bin/sh
socket= auto= log="$(dirname "$0")/log"
for arg do
  case "$arg" in
    -G) cat "$(dirname "$0")/resolved"; exit 0 ;;
    ControlPath=*) socket=${arg#*=} ;;
    ControlMaster=auto) auto=1 ;;
    exit) rm -f "$socket"; echo close >> "$log"; exit 0 ;;
  esac
  last=$arg
done
if [ -n "$socket" ] && [ -e "$socket" ]; then
  echo reuse >> "$log"
else
  echo connect >> "$log"
  [ -z "$auto" ] || [ -e "$(dirname "$0")/refuse" ] || : > "$socket"
fi
exec sh -c "$last"
"""


@pytest.fixture
def fake_ssh(archive, tmp_path, monkeypatch):
    folder = tmp_path / "bin"
    folder.mkdir()
    (folder / "ssh").write_text(FAKE_SSH)
    (folder / "ssh").chmod(0o755)
    (folder / "resolved").write_text("controlmaster false\nport 22\n")
    monkeypatch.setenv("PATH", str(folder), prepend=":")
    monkeypatch.setattr(archive.module.tempfile, "gettempdir", lambda: "/tmp")
    monkeypatch.setattr(archive.module, "_harness_remote_path", lambda _: archive.root)
    yield folder
    for control_socket in filter(None, archive.module._SSH_SOCKETS.values()):
        archive.module._close_ssh(control_socket)
        assert not Path(control_socket).parent.exists()


def remote_sync(archive, folder, command="ssh example-host"):
    archive.root = str(archive.root)
    archive.host = archive.module.Host("example-host", "example-host", command, False)
    archive.sync()
    assert archive.stats.files_downloaded == FILES
    assert not archive.stats.errors
    return Counter((folder / "log").read_text().split())


def test_ssh_commands_share_one_connection(archive, fake_ssh):
    requests = remote_sync(archive, fake_ssh)
    assert requests["connect"] == 1
    assert requests["reuse"] >= FILES
    (control_socket,) = archive.module._SSH_SOCKETS.values()
    assert Path(control_socket).parent.stat().st_mode & 0o777 == 0o700
    assert len(control_socket) <= archive.module.SSH_SOCKET_MAX


@pytest.mark.parametrize(
    "command",
    [
        "ssh -S none example-host",
        "ssh -o ControlMaster=no example-host",
        "ssh -oControlPath=/synthetic/socket example-host",
    ],
)
def test_ssh_control_options_in_the_command_win(archive, fake_ssh, command):
    assert archive.module.ssh_argv(command) == shlex.split(command)


@pytest.mark.parametrize("line", ["controlpath /synthetic/%C", "controlmaster auto"])
def test_ssh_config_that_shares_connections_wins(archive, fake_ssh, line):
    (fake_ssh / "resolved").write_text(f"port 22\n{line}\n")
    assert archive.module.ssh_argv("ssh example-host") == ["ssh", "example-host"]


def test_ssh_works_without_a_socket_folder(archive, fake_ssh, monkeypatch):
    def refuse(*_args, **_kwargs):
        raise PermissionError("synthetic")

    monkeypatch.setattr(archive.module.tempfile, "mkdtemp", refuse)
    assert archive.module.ssh_argv("ssh example-host") == ["ssh", "example-host"]


def test_ssh_works_when_no_socket_appears(archive, fake_ssh):
    (fake_ssh / "refuse").touch()
    assert remote_sync(archive, fake_ssh)["reuse"] == 0


def test_long_temporary_folder_is_not_used_for_sockets(archive, fake_ssh, monkeypatch):
    monkeypatch.setattr(archive.module.tempfile, "gettempdir", lambda: "/x" * 40)
    archive.module.ssh_argv("ssh example-host")
    (control_socket,) = archive.module._SSH_SOCKETS.values()
    assert control_socket.startswith("/tmp/")
