from __future__ import annotations

import errno
import io
import json
import os
import runpy
import subprocess
import sys
from pathlib import Path

import pytest

READERS = Path(__file__).resolve().parents[2] / "aiusage" / "readers"
DAY = "20260203"
TIME = "2026-02-03T10:00:00Z"


@pytest.fixture(
    params=[("pi-reader.py", "openai"), ("pi-codex-reader.py", "openai-codex")]
)
def reader(request):
    name, provider = request.param
    return READERS / name, provider


def message(provider, timestamp=TIME, *, entry_id="message", model="gpt-5", usage=None):
    return {
        "type": "message",
        "id": entry_id,
        "timestamp": timestamp,
        "message": {
            "role": "assistant",
            "model": model,
            "provider": provider,
            "usage": {"input": 5} if usage is None else usage,
        },
    }


def session(path, *records):
    path.write_text("".join(json.dumps(record) + "\n" for record in records))
    return path


def invoke(reader, root, *args, timezone="UTC"):
    path, _ = reader
    return subprocess.run(
        # By its path, so that coverage and devtools/mutate see which lines run.
        [sys.executable, "-I", str(path), "--root", str(root), *args],
        text=True,
        capture_output=True,
        env={**os.environ, "TZ": timezone},
        timeout=60,  # opening a pipe would block for ever
    )


def scan(reader, root, *, since=DAY, until=DAY, timezone="UTC"):
    result = invoke(reader, root, "--since", since, "--until", until, timezone=timezone)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize(
    "args",
    [
        ("--since", DAY),
        ("--since", DAY, "--until", DAY, "--unexpected"),
        ("--since", "202641", "--until", "20260401"),
        ("--since", "2026041", "--until", "20260401"),
    ],
)
def test_pi_argument_errors_are_json(reader, tmp_path, args):
    result = invoke(reader, tmp_path, *args)
    assert result.returncode == 2
    assert json.loads(result.stdout)["error"]


@pytest.mark.parametrize("cutoff", [TIME, None, "malformed"])
def test_pi_fork_compares_parent_ids(reader, tmp_path, cutoff):
    _, provider = reader
    inherited = message(provider, entry_id="inherited")
    parent = session(tmp_path / "parent.jsonl", {"type": "session"}, inherited)
    session(
        tmp_path / "fork.jsonl",
        {"type": "session", "timestamp": cutoff, "parentSession": str(parent)},
        {**inherited, "parentId": None},
        message(provider, TIME, entry_id="equal"),
        message(provider, "2026-02-03T09:59:59Z", entry_id="clock-rewind"),
    )

    out = scan(reader, tmp_path)

    assert out["daily"][0]["input_tokens"] == 15
    assert out["daily"][0]["messages"] == 3
    assert out["shape"][0]["assistant_turns"] == 3
    if cutoff == TIME:
        assert out["warnings"] == [
            "incomplete scan: fork records ambiguous between replay and clock skew=2"
        ]
    else:
        assert not out["warnings"]


def test_pi_fork_warns_when_no_safe_replay_boundary(reader, tmp_path):
    _, provider = reader
    root = tmp_path / "store"
    root.mkdir()
    outside = session(tmp_path / "outside.jsonl", message(provider, entry_id="outside"))
    session(
        root / "fork.jsonl",
        {"type": "session", "timestamp": "invalid", "parentSession": str(outside)},
        message(provider),
    )
    session(root / "healthy.jsonl", message(provider))

    out = scan(reader, root)

    assert out["daily"][0]["input_tokens"] == 5
    assert (
        "incomplete scan: forks without usable parent or timestamp=1" in out["warnings"]
    )


def test_pi_skips_broken_lines_and_preserves_healthy_records(reader, tmp_path):
    _, provider = reader
    path = tmp_path / "mixed.jsonl"
    record = (json.dumps(message(provider)) + "\n").encode()
    path.write_bytes(b'{"message":"\xff"}\n' + record)
    session(tmp_path / "healthy.jsonl", message(provider))

    out = scan(reader, tmp_path)
    assert out["daily"][0]["input_tokens"] == 10
    assert out["stats"]["unparseable_lines"] == 1
    assert out["warnings"] == ["problematic lines: 1/3 (unparseable=1)"]


def test_pi_json_recursion_failure_skips_one_line(reader, monkeypatch):
    path, provider = reader
    globals_ = runpy.run_path(str(path))["main"].__globals__
    load = json.loads
    healthy = message(provider)

    def decode(line):
        if line.startswith("["):
            raise RecursionError("decoder nesting limit")
        return load(line)

    monkeypatch.setattr(json, "loads", decode)
    stream = io.BytesIO(b"[[]]\n" + json.dumps(healthy).encode())
    stats = globals_["Counter"]()
    assert list(globals_["_records"](stream, stats, globals_["Counter"]())) == [healthy]
    assert stats["unparseable_lines"] == 1


def test_pi_token_counts_and_models_are_safe(reader, tmp_path):
    _, provider = reader
    session(
        tmp_path / "usage.jsonl",
        message(provider),
        message(
            provider,
            model={"bad": "value"},
            usage={"input": float("inf"), "output": -2, "cacheRead": "3"},
        ),
        message(provider, model=42, usage={"input": 2}),
    )

    out = scan(reader, tmp_path)

    assert [(row["model"], row["input_tokens"]) for row in out["daily"]] == [
        ("gpt-5", 5),
        ("unknown", 2),
    ]
    assert out["daily"][1]["output_tokens"] == 0
    assert out["daily"][1]["cache_read_tokens"] == 3
    assert "incomplete scan: invalid token counts=2" in out["warnings"]
    assert "incomplete scan: usage records without model names=2" in out["warnings"]


def test_pi_invalid_timestamps_cannot_abort_or_add_usage(reader, tmp_path):
    _, provider = reader
    bad_records = [
        message(provider, None),
        message(provider, None),
        message(provider, "0001-01-01T00:00:00+01:00"),
        message(provider, "0001-01-01T00:00:00Z"),
    ]
    bad_records[0]["message"]["timestamp"] = True
    bad_records[1]["message"]["timestamp"] = 1e20
    fallback = message(provider, "0001-01-01T00:00:00+01:00")
    fallback["message"]["timestamp"] = 1770112800000
    session(tmp_path / "timestamps.jsonl", *bad_records, fallback, message(provider))

    out = scan(reader, tmp_path, since="00010101", timezone="UTC+01")

    assert out["daily"][0]["date"] == "2026-02-03"
    assert out["daily"][0]["input_tokens"] == 10
    assert out["stats"]["skipped_no_timestamp"] == 4


def test_pi_ignores_nonregular_paths_in_totals_and_anchors(reader, tmp_path, raw_name):
    _, provider = reader
    root = str(tmp_path / (raw_name(b"store-\xff") or "store"))
    os.mkdir(root)
    path = Path(root) / (raw_name(b"source-\xfe.jsonl") or "source.jsonl")
    session(path, message(provider))
    first = scan(reader, root)
    for index in range(5):
        (Path(root) / f"a-{index}.jsonl").symlink_to(path)
    os.mkfifo(Path(root) / "fifo.jsonl")

    second = scan(reader, root)

    assert second["daily"] == first["daily"]
    assert second["source_anchors"] == first["source_anchors"]
    assert len(second["source_anchors"]) == 1
    assert "incomplete scan: non-regular session files=1" in second["warnings"]


def test_pi_scan_warnings_survive_open_walk_and_read_failures(
    reader, tmp_path, monkeypatch, capsys
):
    path, provider = reader
    globals_ = runpy.run_path(str(path))["main"].__globals__
    session(tmp_path / "healthy.jsonl", message(provider))
    (tmp_path / "blocked.jsonl").touch()
    (tmp_path / "broken.jsonl").touch()
    original_walk = os.walk
    original_open = globals_["_open_regular"]

    def walk(root, onerror):
        onerror(PermissionError(errno.EACCES, "blocked directory"))
        return original_walk(root, onerror=onerror)

    class BrokenStream(io.BytesIO):
        def __next__(self):
            raise OSError(errno.EIO, "read failed")

    def open_session(path):
        if Path(path).name == "blocked.jsonl":
            raise PermissionError(errno.EACCES, "blocked file")
        if Path(path).name == "broken.jsonl":
            return BrokenStream()
        return original_open(path)

    monkeypatch.setattr(os, "walk", walk)
    monkeypatch.setitem(globals_, "_open_regular", open_session)
    assert (
        globals_["main"](["--since", DAY, "--until", DAY, "--root", str(tmp_path)]) == 0
    )

    out = json.loads(capsys.readouterr().out)
    assert out["daily"][0]["input_tokens"] == 5
    assert set(out["warnings"]) == {
        "incomplete scan: directory scan failures=1",
        "incomplete scan: file open failures=1",
        "incomplete scan: file read failures=1",
    }


@pytest.mark.parametrize("has_drift", [False, True])
def test_pi_provider_notice_uses_only_in_window_other_providers(
    reader, tmp_path, has_drift
):
    _, provider = reader
    other = "openai-codex" if provider == "openai" else "openai"
    records = [
        message(provider, "2026-02-02T10:00:00Z"),
        message("old-key", "2026-02-02T10:00:00Z"),
        message(other),
    ]
    if has_drift:
        records.append(message("new-key"))
    session(tmp_path / "usage.jsonl", *records)

    out = scan(reader, tmp_path)

    assert not out["daily"]
    assert not out["warnings"]
    assert bool(out["notices"]) == has_drift


@pytest.mark.parametrize("key", ["openai-renamed", None, ["openai"]])
def test_pi_renamed_provider_key_marks_the_scan_incomplete(reader, tmp_path, key):
    _, provider = reader
    session(
        tmp_path / "session.jsonl",
        message(provider),
        message("anthropic", entry_id="other"),
        message(key, entry_id="skipped"),
    )
    out = scan(reader, tmp_path)
    assert out["daily"][0]["messages"] == 1
    assert out["warnings"] == [
        "incomplete scan: usage records with unrecognized provider keys=1"
    ]
    assert "anthropic" in out["notices"][0]


def test_pi_uses_time_cutoff_when_parent_is_provably_damaged(reader, tmp_path):
    _, provider = reader
    inherited = message(provider, entry_id="inherited")
    parent = session(tmp_path / "parent.jsonl", {"type": "session"}, inherited)
    with parent.open("a") as stream:
        stream.write("{damaged")
    session(
        tmp_path / "fork.jsonl",
        {"type": "session", "timestamp": TIME, "parentSession": str(parent)},
        inherited,
        message(provider, "2026-02-03T10:01:00Z", entry_id="fresh"),
    )
    out = scan(reader, tmp_path)
    assert out["daily"][0]["messages"] == 2
    assert "incomplete scan: damaged fork parent logs=1" in out["warnings"]


def test_pi_resolves_parent_in_sibling_directory(reader, tmp_path):
    _, provider = reader
    parent_folder = tmp_path / "parent"
    parent_folder.mkdir()
    child_folder = tmp_path / "child"
    child_folder.mkdir()
    copied = message(provider, entry_id="copied")
    session(parent_folder / "session.jsonl", {"type": "session"}, copied)
    session(
        child_folder / "fork.jsonl",
        {
            "type": "session",
            "timestamp": TIME,
            "parentSession": "../parent/session.jsonl",
        },
        copied,
        message(provider, entry_id="new"),
    )
    assert scan(reader, tmp_path)["daily"][0]["messages"] == 2


def test_pi_warns_about_undated_fork_usage_and_rejects_fractional_counts(
    reader, tmp_path
):
    _, provider = reader
    session(
        tmp_path / "fork.jsonl",
        {"type": "session", "timestamp": TIME, "parentSession": "missing.jsonl"},
        message(provider, None, entry_id="untimed"),
        message(provider, "2026-02-03T10:00:01Z", usage={"input": 1.9, "output": 3}),
    )
    report = scan(reader, tmp_path)
    assert report["daily"][0]["input_tokens"] == 0
    assert report["daily"][0]["output_tokens"] == 3
    assert (
        "incomplete scan: usage records without usable timestamps=1"
        in report["warnings"]
    )
    assert "incomplete scan: invalid token counts=1" in report["warnings"]


@pytest.mark.parametrize("parent", ["missing.jsonl", "\ud800.jsonl"])
def test_pi_fork_warns_about_clock_ambiguity_with_unavailable_parent(
    reader, tmp_path, parent
):
    _, provider = reader
    session(
        tmp_path / "fork.jsonl",
        {"type": "session", "timestamp": TIME, "parentSession": parent},
        message(provider, "2026-02-03T09:59:59Z", entry_id="rewound"),
        message(provider, "2026-02-03T10:00:01Z", entry_id="later"),
    )
    out = scan(reader, tmp_path)
    assert out["daily"][0]["messages"] == 1
    assert (
        "incomplete scan: fork records excluded by ambiguous timestamp cutoff=1"
        in out["warnings"]
    )
    if parent != "missing.jsonl":
        assert "incomplete scan: unreadable fork parent logs=1" in out["warnings"]
