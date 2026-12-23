"""Disposable, private negative cache for archive search."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import stat
import struct
import sys
import unicodedata
import zlib
from pathlib import Path
from typing import Iterable

from .adapters.model import SessionDescriptor

INDEX_DIRECTORY = "search-index"
INDEX_FILENAME = "prefilter.sqlite3"
MIN_BITSET_BYTES = 256
MAX_BITSET_BYTES = 1 << 21
_MAX_CHUNKS = 12
_MAX_QUERY_BYTES = 512
_BLOCK_BYTES = 65536
_TRIGRAM = re.compile(b"...", re.DOTALL)
# Sample at fixed byte values so membership never depends on position or the
# other text in a chunk. Queries with no sampled gram use the trigram filter.
_ANCHORS = b"".join(re.escape(bytes([i])) for i in range(0, 256, 4))
_FIVE_GRAM = re.compile(b"(?=([" + _ANCHORS + b"]....))", re.DOTALL)
_COMMIT_INTERVAL = 100
_TOPIC_TIME = Path(__file__).resolve().parents[1]


def _code_version() -> bytes:
    # Include the adapters, archive reader and matcher so edits invalidate
    # entries even in live marketplace installs with an unchanged version.
    digest = hashlib.sha256(
        repr((sys.version_info[:3], unicodedata.unidata_version)).encode("ascii")
    )
    for path in sorted(
        [
            *_TOPIC_TIME.glob("*.py"),
            *_TOPIC_TIME.glob("topic_time/**/*.py"),
            _TOPIC_TIME / "bin" / "topic-time",
            _TOPIC_TIME / "lib" / "session_archive_layout.py",
        ]
    ):
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.digest()


def _trigrams(encoded: bytes) -> set[bytes]:
    grams = set(_TRIGRAM.findall(encoded))
    grams.update(_TRIGRAM.findall(encoded, 1))
    grams.update(_TRIGRAM.findall(encoded, 2))
    return grams


def query_positions(keywords: list[str]) -> list[tuple[int, set[int]]] | None:
    if not keywords or any(len(keyword) < 3 for keyword in keywords):
        return None
    result = []
    for keyword in keywords:
        encoded = keyword.lower().encode("utf-8", "surrogatepass")
        if len(encoded) > _MAX_QUERY_BYTES:
            return None
        longer = set(_FIVE_GRAM.findall(encoded)) if len(encoded) >= 5 else set()
        grams = longer or _trigrams(encoded)
        result.append((5 if longer else 3, {zlib.crc32(g) for g in grams}))
    return result


def _bitset(grams: set[bytes], limit: int) -> bytes:
    size = min(limit, max(MIN_BITSET_BYTES, 1 << (len(grams) - 1).bit_length()))
    bits = bytearray(size)
    for gram in grams:
        pos = zlib.crc32(gram) & (size * 8 - 1)
        bits[pos >> 3] |= 1 << (pos & 7)
    return bytes(bits)


def make_bitset(texts: Iterable[str]) -> bytes:
    texts = tuple(texts)
    target = max(1 << 20, sum(map(len, texts)) // _MAX_CHUNKS + 1)
    trigrams: set[bytes] = set()
    longer: set[bytes] = set()
    recent: dict[bytes, set[bytes]] = {}
    chunks = []
    used = 0
    for text in texts:
        encoded = text.lower().encode("utf-8", "surrogatepass")
        start = 0
        while start < len(encoded):
            length = (
                min(len(encoded) - start, target - used)
                if len(chunks) < _MAX_CHUNKS - 1
                else len(encoded) - start
            )
            # A surface is the exact matcher's unit. Only splits within the
            # same surface need overlap. A 512-byte keyword fits in one chunk.
            stop = min(len(encoded), start + length + _MAX_QUERY_BYTES - 1)
            for offset in range(start, stop, _BLOCK_BYTES):
                block = encoded[offset : min(stop, offset + _BLOCK_BYTES + 4)]
                grams = recent.get(block)
                if grams is None:
                    trigrams.update(_trigrams(block))
                    grams = set(_FIVE_GRAM.findall(block))
                    if len(recent) >= 32:
                        recent.clear()
                    recent[block] = grams
                longer.update(grams)
            used += length
            start += length
            if used >= target and len(chunks) < _MAX_CHUNKS - 1:
                chunks.append(_bitset(longer, 1 << 17))
                longer.clear()
                used = 0
    chunks.append(_bitset(longer, 1 << 17))
    tri = _bitset(trigrams, 1 << 18)
    return b"".join(struct.pack("!I", len(bits)) + bits for bits in (tri, *chunks))


def _parts(data: bytes):
    start = 0
    while start + 4 <= len(data):
        size = struct.unpack_from("!I", data, start)[0]
        start += 4
        if size < MIN_BITSET_BYTES or size & (size - 1) or start + size > len(data):
            raise ValueError("invalid filter length")
        yield memoryview(data)[start : start + size]
        start += size
    if start != len(data):
        raise ValueError("incomplete filter")


def _contains(bits: memoryview, positions: set[int]) -> bool:
    mask = len(bits) * 8 - 1
    return all(bits[(pos & mask) >> 3] & (1 << (pos & 7)) for pos in positions)


def might_match(bits: bytes, query: list[tuple[int, set[int]]]) -> bool:
    try:
        tri, *chunks = _parts(bits)
        if chunks:
            return any(
                any(_contains(chunk, positions) for chunk in chunks)
                if width == 5
                else _contains(tri, positions)
                for width, positions in query
            )
    except ValueError:
        pass
    return True


def _under(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _private_file(path: Path) -> bool:
    info = path.lstat()
    return (
        stat.S_ISREG(info.st_mode)
        and stat.S_IMODE(info.st_mode) == 0o600
        and info.st_uid == os.getuid()
        and info.st_nlink == 1
    )


class SearchIndex:
    def __init__(
        self, data_root: Path, archive_root: Path, checkout: Path | None
    ) -> None:
        self.directory = data_root / INDEX_DIRECTORY
        self.path = self.directory / INDEX_FILENAME
        self.archive_root = archive_root
        self.checkout = checkout
        self.connection: sqlite3.Connection | None = None
        self.pending = 0

    def __enter__(self) -> SearchIndex:
        try:
            target = self.directory.resolve()
            if _under(target, self.archive_root.resolve()) or (
                self.checkout is not None and _under(target, self.checkout.resolve())
            ):
                return self
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            folder = self.directory.lstat()
            if (
                not stat.S_ISDIR(folder.st_mode)
                or stat.S_IMODE(folder.st_mode) != 0o700
                or folder.st_uid != os.getuid()
                or not os.access(self.directory, os.W_OK | os.X_OK)
            ):
                return self
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                pass
            else:
                os.close(fd)
            if not _private_file(self.path) or not os.access(
                self.path, os.R_OK | os.W_OK
            ):
                return self
            for suffix in ("-journal", "-wal", "-shm"):
                try:
                    if not _private_file(self.path.with_name(self.path.name + suffix)):
                        return self
                except FileNotFoundError:
                    pass
            self.version = _code_version()
            self.connection = sqlite3.connect(self.path, timeout=0)
            # A rollback journal keeps transactions atomic and avoids creating
            # WAL state. If another process holds a lock, scan immediately.
            if self.connection.execute("PRAGMA journal_mode").fetchone()[0] != "delete":
                self.close()
                return self
            self.connection.execute("BEGIN EXCLUSIVE")
            self.connection.execute(
                "CREATE TABLE IF NOT EXISTS filters "
                "(id BLOB PRIMARY KEY, entry BLOB NOT NULL) WITHOUT ROWID"
            )
        except (OSError, RuntimeError, sqlite3.Error):
            self.close()
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        if exc_type is None:
            self.flush()
        self.close()

    def flush(self) -> bool:
        if self.connection is None:
            return False
        try:
            self.connection.commit()
        except sqlite3.Error:
            self.close()
            return False
        return True

    def close(self) -> None:
        if self.connection is not None:
            self.connection.close()
            self.connection = None

    def stamp(self, descriptor: SessionDescriptor) -> tuple[bytes, bytes] | None:
        if self.connection is None:
            return None
        identity = hashlib.sha256(
            repr((descriptor.key, str(descriptor.paths[0]))).encode(
                "utf-8", errors="surrogatepass"
            )
        ).digest()
        # A filter covers the session's full file group, including child logs
        # and alternate copies. OpenCode keys each session within its snapshot.
        files = []
        try:
            for path in descriptor.paths:
                info = path.lstat()
                if not stat.S_ISREG(info.st_mode) or not os.access(path, os.R_OK):
                    return None
                files.append(
                    (
                        str(path),
                        info.st_dev,
                        info.st_ino,
                        info.st_mode,
                        info.st_uid,
                        info.st_gid,
                        info.st_size,
                        info.st_mtime_ns,
                        info.st_ctime_ns,
                    )
                )
        except OSError:
            return None
        signature = repr(
            (files, descriptor.cwd, descriptor.cwd_slug, descriptor.header_ts)
        ).encode("utf-8", errors="surrogatepass")
        return identity, hashlib.sha256(self.version + signature).digest()

    def lookup(self, stamp: tuple[bytes, bytes]) -> tuple[bytes, bytes] | None:
        if self.connection is None:
            return None
        identity, version = stamp
        try:
            row = self.connection.execute(
                "SELECT entry FROM filters WHERE id = ?", (identity,)
            ).fetchone()
            if row is None:
                return None
            entry = row[0]
            if not isinstance(entry, bytes) or len(entry) < 96 or entry[:32] != version:
                return None
            pricing = entry[64:96]
            unpacker = zlib.decompressobj()
            bits = unpacker.decompress(entry[96:], MAX_BITSET_BYTES + 1)
            size = len(bits)
            if (
                MIN_BITSET_BYTES <= size <= MAX_BITSET_BYTES
                and unpacker.eof
                and not unpacker.unused_data
                and hashlib.sha256(identity + version + pricing + bits).digest()
                == entry[32:64]
            ):
                return bits, pricing
        except sqlite3.Error:
            self.close()
        except zlib.error:
            pass
        return None

    def store(self, stamp: tuple[bytes, bytes], bits: bytes, pricing: bytes) -> bool:
        if self.connection is None:
            return False
        identity, version = stamp
        checksum = hashlib.sha256(identity + version + pricing + bits).digest()
        try:
            self.connection.execute(
                "INSERT OR REPLACE INTO filters VALUES (?, ?)",
                (identity, version + checksum + pricing + zlib.compress(bits, level=1)),
            )
            self.pending += 1
            if self.pending == _COMMIT_INTERVAL:
                self.connection.commit()
                self.connection.execute("BEGIN EXCLUSIVE")
                self.pending = 0
        except sqlite3.Error:
            self.close()
            return False
        return True
