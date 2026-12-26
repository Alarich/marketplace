"""lib/zstd_stream.py: compressed logs come back whole, or reading them fails.

The frames are written by hand, so no test needs an encoder. session-archive's own tests cover
the way from a compressed log into the archive.
"""

from __future__ import annotations

import importlib.util
import io
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import zstd_stream as zstd

UNSIZED = b"\x00\x58"  # no size, a window of 2 MB
BLOCK = 128 * 1024


def frame(*blocks: tuple[int, bytes], header: bytes = UNSIZED) -> bytes:
    """Each block is a type, 0 for plain or 1 for one repeated byte, and its content."""
    out = zstd.MAGIC + header
    for index, (kind, content) in enumerate(blocks):
        last = index == len(blocks) - 1
        out += (len(content) << 3 | kind << 1 | last).to_bytes(3, "little")
        out += content if kind == 0 else content[:1]
    return out


def available() -> list[str]:
    names = []
    if importlib.util.find_spec("compression"):
        names.append("python")
    if zstd._library() is not None:
        names.append("library")
    if shutil.which("zstd"):
        names.append("command")
    return names


@pytest.fixture(params=["python", "library", "command"])
def read(request, monkeypatch, tmp_path):
    """Decode bytes with one of the three decoders."""
    if request.param not in available():
        pytest.skip(f"no {request.param} decoder on this machine")
    monkeypatch.setattr(zstd, "decoder", lambda: request.param)

    def decode(data: bytes) -> bytes:
        path = tmp_path / "log.zst"
        path.write_bytes(data)
        with path.open("rb") as raw, zstd.open_zstd(raw) as stream:
            return stream.read()

    return decode


def test_content_longer_than_every_buffer_is_whole(read):
    # 300 bytes of input become 9 MB, and plain blocks need more than one read.
    small = [(1, bytes([65 + number % 26]) * BLOCK) for number in range(72)]
    assert read(frame(*small)) == b"".join(content for _, content in small)
    plain = [(0, bytes([number]) * 100_000) for number in range(25)]
    assert read(frame(*plain)) == b"".join(content for _, content in plain)


def test_frames_after_each_other_are_one_log(read):
    # A writer that starts again appends a frame.
    assert read(frame((0, b"one\n")) + frame((0, b"two\n"))) == b"one\ntwo\n"


@pytest.mark.parametrize(
    "data",
    [
        frame((0, b"a" * 50), (0, b"b" * 50))[:-1],
        frame((0, b"a" * 50), (0, b"b" * 50))[:-53],  # ends between two blocks
        frame((0, b"one"))[:5],
        frame((0, b"one")) + frame((0, b"two"))[:-1],
        frame((0, b"one")) + b"garbage",
        b"plain text, no frame",
        zstd.MAGIC + UNSIZED + b"\xff\xff\xff",
    ],
    ids=["byte", "block", "header", "second", "garbage", "plain", "damaged"],
)
def test_a_cut_off_or_damaged_file_is_no_short_log(read, data):
    with pytest.raises(zstd.ZstdError):
        read(data)


def test_what_came_before_the_damage_can_be_used(read, tmp_path):
    lines = b"line\n" * 20_000
    path = tmp_path / "log.zst"
    path.write_bytes(frame((0, lines), (0, lines))[:-10])
    with path.open("rb") as raw, zstd.open_zstd(raw) as stream:
        assert stream.readline() == b"line\n"
        with pytest.raises(zstd.ZstdError):
            stream.read()


def test_a_reader_that_stops_early_leaves_no_process(monkeypatch, tmp_path):
    if "command" not in available():
        pytest.skip("no zstd command on this machine")
    monkeypatch.setattr(zstd, "decoder", lambda: "command")
    started = []
    start = zstd.subprocess.Popen

    def record(*args, **options):
        started.append(start(*args, **options))
        return started[-1]

    monkeypatch.setattr(zstd.subprocess, "Popen", record)
    path = tmp_path / "log.zst"
    path.write_bytes(frame(*[(1, b"a" * BLOCK)] * 200))
    with path.open("rb") as raw, zstd.open_zstd(raw) as stream:
        assert stream.read(3) == b"aaa"
    (process,) = started
    assert process.returncode is not None


def test_without_a_decoder_reading_fails(monkeypatch):
    monkeypatch.setitem(sys.modules, "compression", None)
    monkeypatch.setattr(zstd, "_library", lambda: None)
    monkeypatch.setattr(zstd.shutil, "which", lambda name: None)
    zstd.decoder.cache_clear()
    try:
        assert zstd.decoder() is None
        with pytest.raises(zstd.ZstdError, match="no zstd decoder"):
            zstd.open_zstd(io.BytesIO(frame((0, b"one"))))
        monkeypatch.setattr(zstd.shutil, "which", lambda name: f"/bin/{name}")
        zstd.decoder.cache_clear()
        assert zstd.decoder() == "command"
    finally:
        zstd.decoder.cache_clear()


@pytest.mark.parametrize(
    "header, size",
    [
        (b"\x20\x07", 7),  # one byte, without a window
        (b"\x60\x00\x01", 512),  # two bytes count from 256
        (b"\x40\x58\x01\x00", 257),
        (b"\x80\x58" + (70_000).to_bytes(4, "little"), 70_000),
        (b"\xa0" + (70_000).to_bytes(4, "little"), 70_000),
        (b"\xe0" + (2**33).to_bytes(8, "little"), 2**33),
        # The number of a dictionary comes before the size.
        (b"\x81\x58\x09" + (70_000).to_bytes(4, "little"), 70_000),
        (b"\x82\x58\x09\x09" + (70_000).to_bytes(4, "little"), 70_000),
        (b"\xc3\x58\x09\x09\x09\x09" + (70_000).to_bytes(8, "little"), 70_000),
        (UNSIZED, None),
    ],
)
def test_the_size_in_a_header(header, size):
    data = zstd.MAGIC + header
    assert len(data) <= zstd.HEADER_BYTES
    assert zstd.content_size(data + b"\x01\x00\x00") == size
    if size is not None:
        # A log that is still being written may not hold the whole size yet.
        assert zstd.content_size(data[:-1]) is None
    assert zstd.content_size(b"\x1f\x8b\x08\x00" + header) is None
