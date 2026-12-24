"""Explicit topic-time harness adapter registry."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Iterable

from . import claude, codex, copilot, opencode, pi
from .model import NormalizedSession, ParseCounters, SessionDescriptor

# Adapters other than Claude Code share one discover/parse signature.
_ADAPTERS = {module.HARNESS: module for module in (pi, copilot, codex, opencode)}
# Harnesses whose sessions are parsed one file at a time and then joined.
_SPLIT = {module.HARNESS: module for module in (claude, codex)}
SUPPORTED_HARNESSES = (claude.HARNESS, *_ADAPTERS)


def discover_session_descriptors(
    archive_root: Path,
    *,
    enabled_harnesses: Iterable[str] | None = None,
    debug: bool = False,
    counters: ParseCounters | None = None,
) -> list[SessionDescriptor]:
    enabled = set(
        SUPPORTED_HARNESSES if enabled_harnesses is None else enabled_harnesses
    )
    descriptors: list[SessionDescriptor] = []
    if claude.HARNESS in enabled:
        descriptors.extend(claude.discover_descriptors(archive_root))
    for harness, adapter in _ADAPTERS.items():
        if harness in enabled:
            descriptors.extend(
                adapter.discover_descriptors(
                    archive_root, counters=counters, debug=debug
                )
            )
    descriptors = sorted(
        descriptors, key=lambda s: (s.host, s.harness, s.sid, str(s.paths[0]))
    )
    if counters is not None:
        counters.descriptors_discovered += len(descriptors)
    _warn_unsupported_namespaces(archive_root, debug=debug)
    return descriptors


def parse_session_descriptor(
    descriptor: SessionDescriptor,
    *,
    counters: ParseCounters | None = None,
    debug: bool = False,
) -> NormalizedSession | None:
    if descriptor.harness == claude.HARNESS:
        return claude.parse_descriptor(descriptor, counters=counters, debug=debug)
    adapter = _ADAPTERS.get(descriptor.harness)
    if adapter is None:
        return None
    return adapter.parse_descriptor(descriptor, counters=counters, debug=debug)


def split_adapter(descriptor: SessionDescriptor):
    """The adapter whose `parse_part` and `join_parts` handle the session's
    files one at a time, or None when a session is parsed as a whole."""
    return _SPLIT.get(descriptor.harness)


def discover_sessions(
    archive_root: Path,
    *,
    enabled_harnesses: Iterable[str] | None = None,
    debug: bool = False,
) -> list[NormalizedSession]:
    sessions = [
        parse_session_descriptor(descriptor, debug=debug)
        for descriptor in discover_session_descriptors(
            archive_root,
            enabled_harnesses=enabled_harnesses,
            debug=debug,
        )
    ]
    return [session for session in sessions if session is not None]


def _warn_unsupported_namespaces(archive_root: Path, *, debug: bool) -> None:
    if not debug:
        return
    hosts_dir = archive_root / "hosts"
    if not hosts_dir.is_dir():
        return
    seen: set[str] = set()
    for harness_dir in hosts_dir.glob("*/harnesses/*"):
        if not harness_dir.is_dir():
            continue
        harness = harness_dir.name
        if harness in SUPPORTED_HARNESSES or harness in seen:
            continue
        print(
            f"topic-time: skipping unsupported harness namespace {harness!r}",
            file=sys.stderr,
        )
        seen.add(harness)
