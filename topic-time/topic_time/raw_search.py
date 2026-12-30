"""Rule out sessions by searching their raw log text, before any parsing.

A log line is JSON, so a keyword the matcher would find in the parsed text is
also in the raw line, give or take JSON escapes. `RawSearch` may report a log
that parsing then rejects. It never misses one that parsing would accept.
"""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import os
import re
import tempfile
import sys
import zlib
from functools import lru_cache
from pathlib import Path
from typing import BinaryIO, Callable, Iterable, Iterator

from session_archive_layout import ArchiveSafetyError, open_regular_file

_READ_BYTES = 1 << 18
# Text built while parsing, so the raw line can spell it differently: joined
# prompt blocks, and tool arguments printed again as JSON.
_REBUILT = re.compile(r'[\n\r{}",]|^:')


def _escape(char: str) -> str:
    """The char as JSON's \\uXXXX, lowercased, with a pair for astral ones."""
    units = char.encode("utf-16-be").hex()
    return "".join(f"\\u{units[i : i + 4]}" for i in range(0, len(units), 4))


def _spellings(char: str) -> bytes:
    """A pattern for each way a raw, ASCII-lowercased line can hold the char."""
    if char == "\\":
        return rb"\\+"
    if char == "/":
        return rb"\\*/"
    if char == "\t":
        return rb"(?:\t|\\+t|\\+u0009)"
    if char.isascii():
        return re.escape(char.encode())
    options = set()
    for original in _originals(char):
        options.add(re.escape(original.encode()))
        # Arguments that are JSON inside JSON double the backslash.
        options.add(re.escape(_escape(original).encode()).replace(rb"\\", rb"\\+"))
    return b"(?:" + b"|".join(sorted(options)) + b")"


@lru_cache(maxsize=None)
def _lowered_from() -> dict[str, set[str]]:
    # A capital sigma ends a word as a final sigma, which depends on context.
    originals = {"\u03c2": {"\u03a3"}}
    for original in map(chr, range(sys.maxunicode + 1)):
        lowered = original.lower()
        if lowered != original:
            for part in lowered:
                originals.setdefault(part, set()).add(original)
    return originals


def _originals(char: str) -> set[str]:
    """The char and every character whose lowercase form contains it."""
    return {char, *_lowered_from().get(char, ())}


class RawSearch:
    """Whether raw log text may hold one of the lowercased keywords."""

    def __init__(self, keywords: Iterable[str], cache: Path | None = None) -> None:
        keywords = list(keywords)
        self.cache = cache
        self.query = b""
        if cache is not None:
            try:
                payload = json.dumps([1, sys.version_info[:2], sorted(keywords)])
                self.query = hmac.digest(
                    _cache_secret(cache), payload.encode(), "sha256"
                )
            except (OSError, ArchiveSafetyError):
                self.cache = None
                print(
                    "topic-time: search cache unavailable, results unchanged",
                    file=sys.stderr,
                )
        # False: some keyword cannot be ruled out from the raw text.
        self.usable = not any(_REBUILT.search(k) or not _encodable(k) for k in keywords)
        self._words: list[bytes] = []
        self._patterns: list[re.Pattern] = []
        self._escaped: re.Pattern | None = None
        self._folded: tuple[bytes, ...] = ()
        self._overlap = 256
        if not self.usable:
            return
        patterns = []
        for keyword in keywords:
            if keyword.isascii() and not set(keyword) & set("\\/\t"):
                self._words.append(keyword.encode())
            else:
                patterns.append(b"".join(map(_spellings, keyword)))
            # "/name args" is a slash command, logged as two tagged fields.
            for i, char in enumerate(keyword):
                if char == " " and i:
                    patterns.append(
                        b"".join(map(_spellings, keyword[:i]))
                        + rb"(?:\s|\\+[nrt])*</command-name>"
                    )
            self._overlap = max(self._overlap, 16 * len(keyword) + 64)
        self._patterns = [re.compile(p) for p in patterns]
        # Loggers rarely escape plain letters, but JSON allows it. Such a log
        # counts as a match if the escaped letter is one the keywords use.
        letters = {
            original
            for char in set("".join(keywords))
            if char.isascii()
            for original in _originals(char)
        }
        self._escaped = re.compile(
            b"|".join(sorted(re.escape(_escape(c).encode()) for c in letters))
        )
        # The Kelvin sign and the dotted capital I become ASCII letters.
        self._folded = tuple(sorted(c.encode() for c in letters if not c.isascii()))

    def in_text(self, text: bytes) -> bool:
        text = text.lower()
        return (
            any(word in text for word in self._words)
            or any(pattern.search(text) for pattern in self._patterns)
            or (
                self._escaped is not None
                and b"\\u" in text
                and self._escaped.search(text) is not None
            )
            or (not text.isascii() and any(char in text for char in self._folded))
        )

    def in_file(self, path: Path, misses: set[bytes] | None = None) -> bool:
        """An unreadable or damaged log counts as a match, so parsing reports it."""
        try:
            with open_regular_file(path) as raw:
                if not path.name.endswith(".gz"):
                    return self._scan(iter(lambda: raw.read(_READ_BYTES), b""))
                if (
                    self.cache is not None
                    and misses is not None
                    and os.fstat(raw.fileno()).st_size <= _MAX_LOG
                ):
                    previous = _previous(self.cache, self.query)
                    if not previous:
                        # Keep early exit on a cold search. Only complete misses
                        # need the digest of every compressed byte.
                        digest = hashlib.sha256()
                        if self._scan(_inflate(raw, digest.update)):
                            return True
                        if raw.tell() <= _MAX_LOG:
                            misses.add(
                                hashlib.sha256(self.query + digest.digest()).digest()
                            )
                        return False
                    # Hash and search the very same bytes, even during an append.
                    packed = raw.read(_MAX_LOG + 1)
                    if len(packed) <= _MAX_LOG:
                        key = hashlib.sha256(
                            self.query + hashlib.sha256(packed).digest()
                        ).digest()
                        if key in previous or not self._scan(
                            _inflate(io.BytesIO(packed))
                        ):
                            misses.add(key)
                            return False
                        return True
                    raw.seek(0)
                return self._scan(_inflate(raw))
        except (ArchiveSafetyError, OSError, EOFError, ValueError, zlib.error):
            return True

    def _scan(self, chunks: Iterable[bytes]) -> bool:
        tail = b""
        for chunk in chunks:
            if self.in_text(tail + chunk):
                return True
            tail = (tail + chunk)[-self._overlap :]
        return False


_MAX_LOG = 8 << 20
MAX_MISSES = 65536


def _trusted_cache(path: Path) -> bool:
    if path.is_symlink() or path.parent.is_symlink():
        return False
    if os.name == "posix":
        folder = path.parent.stat()
        if folder.st_uid != os.getuid() or folder.st_mode & 0o022:
            return False
        if path.exists():
            info = path.stat()
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                return False
    return True


def _cache_secret(cache: Path) -> bytes:
    """A copy of the miss file alone must not verify guesses about keywords."""
    path = cache.with_suffix(".key")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not _trusted_cache(path):
        raise OSError("unsafe search key")
    # A rollback can recreate the unkeyed file while the key still exists.
    if cache.name == "search-misses.v2":
        legacy = cache.with_suffix(".bin")
        if not _trusted_cache(legacy):
            raise OSError("unsafe legacy search cache")
        legacy.unlink(missing_ok=True)
    if not path.exists():
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
            temporary = Path(out.name)
            try:
                secret = os.urandom(32)
                out.write(secret)
                out.close()
                # Publish only a complete key, without replacing a concurrent one.
                os.link(temporary, path)
                return secret
            finally:
                temporary.unlink(missing_ok=True)
    with open_regular_file(path) as source:
        secret = source.read(33)
    if len(secret) != 32:
        raise OSError("invalid search key")
    return secret


@lru_cache(maxsize=1)
def _previous(path: Path, query: bytes) -> set[bytes]:
    # Bind the checksum to the query so unrelated searches can stream hits.
    try:
        if not _trusted_cache(path):
            return set()
        with open_regular_file(path) as source:
            data = source.read(32 * (MAX_MISSES + 1) + 1)
    except (OSError, ArchiveSafetyError):
        return set()
    body = data[32:]
    if (
        len(body) % 32
        or len(body) > 32 * MAX_MISSES
        or hashlib.sha256(query + body).digest() != data[:32]
    ):
        return set()
    return {body[i : i + 32] for i in range(0, len(body), 32)}


def save_misses(path: Path, misses: set[bytes], query: bytes) -> None:
    try:
        if not query or not misses or misses == _previous(path, query):
            return
        body = b"".join(sorted(misses)[:MAX_MISSES])
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not _trusted_cache(path):
            raise OSError("unsafe search cache")
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
            temporary = Path(out.name)
            try:
                out.write(hashlib.sha256(query + body).digest() + body)
                out.close()
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)
    except OSError:
        print(
            "topic-time: search cache unavailable, results unchanged", file=sys.stderr
        )
    finally:
        _previous.cache_clear()


def _encodable(keyword: str) -> bool:
    try:
        keyword.encode()
    except UnicodeEncodeError:
        return False
    return True


def _inflate(
    raw: BinaryIO, observe: Callable[[bytes], None] | None = None
) -> Iterator[bytes]:
    stream = None
    for data in iter(lambda: raw.read(_READ_BYTES), b""):
        if observe:
            observe(data)
        while data:
            if stream is None:
                # Zero padding may follow a gzip member.
                data = data.lstrip(b"\0")
                if not data:
                    break
                stream = zlib.decompressobj(31)
            # A single compressed read can expand to hundreds of MiB.
            yield stream.decompress(data, 1 << 20)
            if stream.eof:
                data = stream.unused_data
                stream = None
            else:
                data = stream.unconsumed_tail
    if stream is not None:
        raise EOFError("truncated gzip log")
