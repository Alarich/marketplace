"""Read zstd files with whatever decoder this machine has.

Python has its own only from 3.14 on, so older versions use the system's zstd
library or the zstd command.
"""

from __future__ import annotations

import contextlib
import ctypes
import ctypes.util
import functools
import io
import os
import shutil
import subprocess
from typing import IO, Generator

MAGIC = b"\x28\xb5\x2f\xfd"
HEADER_BYTES = 18  # the longest frame header
CHUNK = 1024 * 1024


class ZstdError(Exception):
    """A zstd file is damaged, or nothing here can read it."""


def content_size(header: bytes) -> int | None:
    """The uncompressed size a frame header states, if it states one."""
    if len(header) < 6 or header[:4] != MAGIC:
        return None
    flags = header[4]
    single_segment = flags >> 5 & 1
    width = (single_segment, 2, 4, 8)[flags >> 6]
    start = 5 + (1 - single_segment) + (0, 1, 2, 4)[flags & 3]
    field = header[start : start + width]
    if not width or len(field) < width:
        return None
    return int.from_bytes(field, "little") + (256 if width == 2 else 0)


class _Buffer(ctypes.Structure):
    """ZSTD_inBuffer and ZSTD_outBuffer, which share one layout."""

    _fields_ = [
        ("data", ctypes.c_void_p),
        ("size", ctypes.c_size_t),
        ("pos", ctypes.c_size_t),
    ]


@functools.lru_cache(maxsize=None)
def _library() -> ctypes.CDLL | None:
    names = [ctypes.util.find_library("zstd"), "libzstd.so.1"]
    # Homebrew's folders are not on the default search path.
    names += [f"{base}/lib/libzstd.1.dylib" for base in ("/opt/homebrew", "/usr/local")]
    for name in filter(None, names):
        try:
            library = ctypes.CDLL(name)
            library.ZSTD_createDStream.restype = ctypes.c_void_p
            library.ZSTD_freeDStream.argtypes = [ctypes.c_void_p]
            library.ZSTD_decompressStream.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(_Buffer),
                ctypes.POINTER(_Buffer),
            ]
            library.ZSTD_decompressStream.restype = ctypes.c_size_t
            library.ZSTD_isError.argtypes = [ctypes.c_size_t]
            return library
        except (OSError, AttributeError):
            continue
    return None


@functools.lru_cache(maxsize=None)
def decoder() -> str | None:
    """Which decoder to use: `python`, `library`, `command` or None."""
    with contextlib.suppress(ImportError):
        import compression.zstd  # noqa: F401

        return "python"
    if _library() is not None:
        return "library"
    return "command" if shutil.which("zstd") else None


def _library_chunks(raw: IO[bytes]) -> Generator[bytes, None, None]:
    library = _library()
    assert library is not None
    stream = library.ZSTD_createDStream()
    if not stream:
        raise ZstdError("the zstd library could not start")
    try:
        output = ctypes.create_string_buffer(CHUNK)
        unfinished = 1
        while True:
            data = raw.read(CHUNK)
            if not data:
                break
            source = _Buffer(
                ctypes.cast(ctypes.c_char_p(data), ctypes.c_void_p), len(data), 0
            )
            # A full output buffer may leave more behind than the input shows.
            full = False
            while source.pos < source.size or full:
                target = _Buffer(ctypes.cast(output, ctypes.c_void_p), CHUNK, 0)
                unfinished = library.ZSTD_decompressStream(
                    stream, ctypes.byref(target), ctypes.byref(source)
                )
                if library.ZSTD_isError(unfinished):
                    raise ZstdError("damaged zstd file")
                full = target.pos == target.size and unfinished != 0
                if target.pos:
                    yield ctypes.string_at(output, target.pos)
        if unfinished:
            raise ZstdError("truncated zstd file")
    finally:
        library.ZSTD_freeDStream(stream)


def _command_chunks(raw: IO[bytes]) -> Generator[bytes, None, None]:
    with contextlib.suppress(OSError):  # a pipe cannot seek
        os.lseek(raw.fileno(), 0, os.SEEK_SET)
    process = subprocess.Popen(
        ["zstd", "-dcq"],
        stdin=raw,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    output = process.stdout
    assert output is not None
    try:
        yield from iter(lambda: output.read(CHUNK), b"")
        if process.wait():
            raise ZstdError("damaged or truncated zstd file")
    finally:
        output.close()
        if process.poll() is None:
            process.kill()
            process.wait()


def _python_chunks(raw: IO[bytes]) -> Generator[bytes, None, None]:
    from compression import zstd

    try:
        with zstd.ZstdFile(raw) as stream:
            yield from iter(lambda: stream.read(CHUNK), b"")
    except (zstd.ZstdError, EOFError) as exc:
        raise ZstdError("damaged or truncated zstd file") from exc


class _Reader(io.RawIOBase):
    def __init__(self, chunks: Generator[bytes, None, None]) -> None:
        self._chunks = chunks
        self._rest = b""

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        if not self._rest:
            self._rest = next(self._chunks, b"")
        count = min(len(buffer), len(self._rest))
        buffer[:count] = self._rest[:count]
        self._rest = self._rest[count:]
        return count

    def close(self) -> None:
        self._chunks.close()
        super().close()


def open_zstd(raw: IO[bytes]) -> io.BufferedReader:
    """Stream the content of an open zstd file, whose position must be its start.

    Reading raises ZstdError for a damaged or truncated file.
    """
    chunks = {
        "python": _python_chunks,
        "library": _library_chunks,
        "command": _command_chunks,
    }.get(decoder() or "")
    if chunks is None:
        raise ZstdError("no zstd decoder found")
    return io.BufferedReader(_Reader(chunks(raw)), CHUNK)
