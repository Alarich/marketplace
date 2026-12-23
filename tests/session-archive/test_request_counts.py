"""Requests sent to S3 and SSH hosts, counted against local fakes."""

from __future__ import annotations

import contextlib
import gzip
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import shlex
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from xml.sax.saxutils import escape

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
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    loader.exec_module(module)
    return module


class Bucket:
    """An in-memory bucket behind S3Client._request, listing two keys per page.

    LIST and HEAD spell ETag and modification time as real S3 does.
    """

    def __init__(self, archive, monkeypatch):
        self.s3 = archive.s3
        self.objects = {}
        self.calls = Counter()
        self.fail = set()
        self.drop_etag = False
        self.clock = datetime(2026, 1, 2, 3, 4, 5, 678000, timezone.utc)
        self.before = lambda method, key: None
        monkeypatch.setattr(
            archive.s3.S3Client, "_request", lambda _client, *a, **kw: self(*a, **kw)
        )

    def store(self, key, body, headers):
        self.clock += timedelta(seconds=1)
        meta = {k.lower(): v for k, v in headers.items() if k.startswith("x-amz-meta-")}
        self.objects[key] = (body, meta, self.clock)

    def store_plain(self, key, plain):
        digest = hashlib.sha256(plain).hexdigest()
        self.store(
            key,
            gzip.compress(plain),
            {
                "x-amz-meta-uncompressed-size": str(len(plain)),
                "x-amz-meta-uncompressed-sha256": digest,
            },
        )

    def plain(self, key):
        return gzip.decompress(self.objects[key][0])

    def __call__(self, method, bucket, key, query=None, headers=None, body=None, **_kw):
        name = method if key else "LIST"
        self.calls[name] += 1
        self.before(name, key)
        if name in self.fail:
            raise self.s3.S3Error(f"{name}: synthetic failure", 500)
        if name == "LIST":
            return io.BytesIO(self.page(query)), {}
        if name == "PUT":
            self.store(key, body.read(), headers)
            return io.BytesIO(), {}
        if key not in self.objects:
            raise self.s3.S3Error(f"{name} {key}: HTTP 404", 404)
        data, meta, modified = self.objects[key]
        found = {
            **meta,
            "etag": f'"{hashlib.md5(data).hexdigest()}"',
            "content-length": str(len(data)),
            "last-modified": format_datetime(modified, usegmt=True),
        }
        return io.BytesIO(data if name == "GET" else b""), found

    def page(self, query):
        keys = sorted(k for k in self.objects if k.startswith(query["prefix"]))
        start = int(query.get("continuation-token", 0))
        if start and "LIST page 2" in self.fail:
            raise self.s3.S3Error("LIST: synthetic failure", 500)
        rows = ""
        for key in keys[start : start + 2]:
            data, _meta, modified = self.objects[key]
            etag = f"&quot;{hashlib.md5(data).hexdigest()}&quot;"
            rows += f"<Contents><Key>{escape(key)}</Key><Size>{len(data)}</Size>"
            rows += f"<LastModified>{modified:%Y-%m-%dT%H:%M:%S}.678Z</LastModified>"
            rows += "" if self.drop_etag else f"<ETag>{etag}</ETag>"
            rows += "</Contents>"
        more = start + 2 < len(keys)
        rows += f"<IsTruncated>{str(more).lower()}</IsTruncated>"
        if more:
            rows += f"<NextContinuationToken>{start + 2}</NextContinuationToken>"
        ns = "http://s3.amazonaws.com/doc/2006-03-01/"
        return f'<ListBucketResult xmlns="{ns}">{rows}</ListBucketResult>'.encode()


class Archive:
    """A mirror of FILES sessions with a fake bucket behind it."""

    def __init__(self, tmp_path, monkeypatch):
        self.module = load_archive()
        self.module.set_archive_root(str(tmp_path / "mirror"))
        self.bucket = Bucket(self.module, monkeypatch)
        self.client = self.module.s3.S3Client(
            "https://example.com", "example-bucket", "demo", "demo"
        )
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

    def key(self, index):
        return f"example-host/projects/s{index}.jsonl.gz"

    def mirrored(self, index):
        path = self.module.mirror_path("example-host", f"s{index}.jsonl")
        return gzip.decompress(path.read_bytes())

    def sync(self):
        """Run one sync; return its requests, counting each LIST page."""
        self.bucket.calls.clear()
        self.stats = self.module.process_host(self.host, self.harnesses, self.client)
        self.phases = [error["phase"] for error in self.stats.errors or []]
        return dict(self.bucket.calls)


@pytest.fixture
def archive(tmp_path, monkeypatch):
    return Archive(tmp_path, monkeypatch)


def test_unchanged_sync_only_lists(archive):
    # The HEAD before a first upload is the only overwrite protection.
    assert archive.sync() == {"LIST": 1, "HEAD": 2 * FILES, "PUT": FILES}
    assert archive.sync() == {"LIST": 3}
    assert archive.sync() == {"LIST": 3}
    assert archive.phases == []


def test_changed_file_is_checked_uploaded_and_verified(archive):
    archive.sync()
    archive.write(0, b'{"n":1}\n{"n":2}\n')
    assert archive.sync() == {"LIST": 3, "HEAD": 2, "PUT": 1}
    assert archive.bucket.plain(archive.key(0)) == b'{"n":1}\n{"n":2}\n'
    assert archive.sync() == {"LIST": 3}


def test_object_changed_remotely_is_checked_and_pulled(archive):
    archive.sync()
    longer = b'{"n":1}\n{"n":3}\n'
    archive.bucket.store_plain(archive.key(0), longer)
    assert archive.sync() == {"LIST": 3, "HEAD": 2, "GET": 1}
    assert archive.mirrored(0) == longer
    assert archive.sync() == {"LIST": 3}


def test_object_deleted_remotely_is_uploaded_again(archive):
    archive.sync()
    del archive.bucket.objects[archive.key(0)]
    assert archive.sync() == {"LIST": 2, "HEAD": 2, "PUT": 1}
    assert archive.bucket.plain(archive.key(0)) == b'{"n":1}\n'


@pytest.mark.parametrize("damage", ["binary", "list", "entries", "missing", "folder"])
def test_unusable_ledger_falls_back_to_head(archive, damage):
    archive.sync()
    (ledger,) = archive.module.S3_LEDGER_DIR.iterdir()
    if damage in {"missing", "folder"}:
        ledger.unlink()
        if damage == "folder":
            ledger.mkdir()
    else:
        content = {
            "binary": b"\xff{",
            "list": b"[1]",
            "entries": json.dumps({archive.key(i): None for i in range(FILES)}),
        }[damage]
        ledger.write_bytes(content if isinstance(content, bytes) else content.encode())
    assert archive.sync() == {"LIST": 3, "HEAD": FILES}
    assert archive.phases == []
    if damage != "folder":
        assert archive.sync() == {"LIST": 3}


@pytest.mark.parametrize("failure", ["LIST", "LIST page 2"])
def test_failed_listing_checks_every_object(archive, failure):
    archive.sync()
    archive.bucket.fail = {failure}
    requests = archive.sync()
    assert requests["HEAD"] == FILES
    assert set(requests) == {"LIST", "HEAD"}
    assert archive.phases == ["s3_list"]
    archive.bucket.fail = set()
    assert archive.sync() == {"LIST": 3}


def test_listing_without_etag_keeps_checking(archive):
    archive.bucket.drop_etag = True
    archive.sync()
    for _ in range(2):
        assert archive.sync() == {"LIST": 3, "HEAD": 2 * FILES}


def test_object_replaced_between_listing_and_head_is_not_recorded(archive):
    archive.sync()
    (ledger,) = archive.module.S3_LEDGER_DIR.iterdir()
    ledger.unlink()

    def replace(method, key):
        if method == "HEAD":
            archive.bucket.before = lambda *_: None
            archive.bucket.store_plain(archive.key(0), b'{"n":1}\n')

    archive.bucket.before = replace
    archive.sync()
    assert archive.key(0) not in json.loads(ledger.read_text())
    assert archive.key(1) in json.loads(ledger.read_text())


def test_ledger_is_private_outside_the_mirror_and_per_bucket(archive):
    archive.sync()
    (ledger,) = archive.module.S3_LEDGER_DIR.iterdir()
    assert ledger.stat().st_mode & 0o777 == 0o600
    assert ledger.parent.stat().st_mode & 0o777 == 0o700
    assert "example-bucket" not in ledger.name + ledger.read_text()
    assert not list((archive.module.MIRROR_ROOT / "hosts").rglob("s3-ledger*"))
    archive.client = archive.module.s3.S3Client(
        "https://example.org", "example-bucket", "demo", "demo"
    )
    assert archive.sync() == {"LIST": 3, "HEAD": FILES}
    assert len(list(archive.module.S3_LEDGER_DIR.iterdir())) == 2


def test_ledger_inside_checkout_is_refused(archive, monkeypatch):
    checkout = archive.module.S3_LEDGER_DIR.parent.resolve()
    monkeypatch.setattr(archive.module, "CHECKOUT_ROOT", checkout)
    archive.sync()
    assert not archive.module.S3_LEDGER_DIR.exists()


def test_opencode_snapshot_is_always_checked(archive, tmp_path, monkeypatch):
    archive.root = tmp_path / "opencode.db"
    with contextlib.closing(sqlite3.connect(archive.root)) as conn:
        conn.execute("CREATE TABLE samples (value TEXT)")
        conn.commit()
    definitions = archive.module.HARNESS_DEFINITIONS
    archive.harnesses = {
        name: archive.module.HarnessConfig(definition, enabled=name == "opencode")
        for name, definition in definitions.items()
    }
    assert archive.sync() == {"LIST": 1, "HEAD": 2, "PUT": 1}
    for _ in range(2):
        assert archive.sync() == {"LIST": 1, "HEAD": 2}


class Throttled:
    """Answers with the given statuses, then succeeds."""

    def __init__(self, s3, monkeypatch, *statuses, retry_after=None):
        self.s3 = s3
        self.statuses = list(statuses)
        self.retry_after = retry_after
        self.methods = []
        self.waits = []
        monkeypatch.setattr(
            s3.S3Client, "_send", lambda _client, *a, **kw: self.send(*a, **kw)
        )
        monkeypatch.setattr(s3.time, "sleep", self.waits.append)

    def send(self, method, _bucket, key, **_kwargs):
        self.methods.append(method)
        if self.statuses:
            status = self.statuses.pop(0)
            raise self.s3.S3Error(f"HTTP {status}", status, self.retry_after)
        return io.BytesIO(), {"etag": '"a"'}


@pytest.fixture
def client():
    s3 = load_archive().s3
    return s3, s3.S3Client("https://example.com", "example-bucket", "demo", "demo")


def test_throttled_request_backs_off_with_jitter(client, monkeypatch):
    s3, client = client
    server = Throttled(s3, monkeypatch, 503, 429, 503)
    assert client.head_object(client.bucket, "a.gz") == {"etag": '"a"'}
    assert len(server.methods) == 4
    for attempt, wait in enumerate(server.waits):
        assert 0.5 * 2**attempt <= wait <= 2**attempt


def test_retry_after_is_honoured_or_ends_the_retries(client, monkeypatch):
    s3, client = client
    server = Throttled(s3, monkeypatch, 503, retry_after=20)
    client.head_object(client.bucket, "a.gz")
    assert server.waits == [20]
    server = Throttled(s3, monkeypatch, 503, retry_after=3600)
    with pytest.raises(s3.S3Error):
        client.head_object(client.bucket, "a.gz")
    assert server.waits == []


def test_lasting_outage_waits_only_once(client, monkeypatch):
    s3, client = client
    server = Throttled(s3, monkeypatch, *[503] * 7)
    for _ in range(3):
        with pytest.raises(s3.S3Error):
            client.head_object(client.bucket, "a.gz")
    assert len(server.methods) == 7
    assert len(server.waits) == s3.THROTTLE_RETRIES
    client.head_object(client.bucket, "a.gz")
    server.statuses = [503]
    client.head_object(client.bucket, "a.gz")
    assert len(server.waits) == s3.THROTTLE_RETRIES + 1


@pytest.mark.parametrize("status", [403, 404, 500])
def test_other_errors_are_not_retried(client, monkeypatch, status):
    s3, client = client
    server = Throttled(s3, monkeypatch, status)
    with pytest.raises(s3.S3Error):
        client.get_object(client.bucket, "a.gz", Path("unused"))
    assert len(server.methods) == 1


@pytest.mark.parametrize("raced", [False, True])
def test_throttled_upload_checks_again_before_retrying(archive, monkeypatch, raced):
    archive.sync()
    monkeypatch.setattr(archive.module.s3.time, "sleep", lambda _seconds: None)
    archive.write(0, b'{"n":1}\n{"n":2}\n')
    other = b'{"n":1}\n{"n":3}\n{"n":4}\n'

    def throttle(method, key):
        if method == "PUT":
            archive.bucket.before = lambda *_: None
            if raced:
                archive.bucket.store_plain(key, other)
            raise archive.module.s3.S3Error("PUT: HTTP 503", 503)

    archive.bucket.before = throttle
    archive.sync()
    if raced:
        assert archive.phases == ["s3_put"]
        assert archive.bucket.plain(archive.key(0)) == other
        assert archive.mirrored(0) == other
    else:
        assert archive.phases == []
        assert archive.bucket.plain(archive.key(0)) == b'{"n":1}\n{"n":2}\n'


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
    archive.client = None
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
