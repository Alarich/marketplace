from __future__ import annotations

import hashlib
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

READER = Path(__file__).resolve().parents[2] / "aiusage/readers/codex-reader.py"
DAY = "20260420"
TIMESTAMP = "2026-04-20T12:00:00Z"


def token(timestamp=TIMESTAMP, *, model=None, input_tokens=7, cached=2, output=3):
    info = {
        "last_token_usage": {
            "input_tokens": input_tokens,
            "cached_input_tokens": cached,
            "output_tokens": output,
        },
    }
    if model is not None:
        info["model"] = model
    return {
        "type": "event_msg",
        "timestamp": timestamp,
        "payload": {"type": "token_count", "info": info},
    }


def session(root, *rows, day="20", name="session.jsonl"):
    path = root / "2026" / "04" / day / name
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as stream:
        for row in rows:
            stream.write(row if isinstance(row, bytes) else json.dumps(row).encode())
            stream.write(b"\n")
    return path


def run(root, since=DAY, until=DAY, *, check=True):
    return subprocess.run(
        # By its path, so that coverage and devtools/mutate see which lines run.
        [sys.executable, "-I", str(READER)]
        + ["--root", str(root), "--since", since, "--until", until],
        text=True,
        capture_output=True,
        check=check,
        env={**os.environ, "TZ": "UTC"},
        timeout=60,  # opening a pipe would block for ever
    )


def test_older_sessions_use_event_date_regardless_of_mtime(tmp_path):
    stale = session(tmp_path, token(), day="10")
    stamp = datetime(2026, 4, 10, tzinfo=timezone.utc).timestamp()
    os.utime(stale, (stamp, stamp))
    active = session(tmp_path, token(), day="11")
    os.utime(active, None)
    session(tmp_path, token("2026-04-19T23:59:59Z"), day="12")
    session(tmp_path, token(), day="22")

    report = json.loads(run(tmp_path).stdout)
    assert report["stats"]["total_lines"] == 3
    assert report["daily"][0]["messages"] == 2


def test_future_window_can_include_already_written_events(tmp_path):
    session(tmp_path, token("2099-04-20T12:00:00Z"), day="11")
    assert json.loads(run(tmp_path, since="20990420", until="20990420").stdout)["daily"]


def test_window_does_not_change_attribution_and_bad_timestamp_cannot_hide_usage(
    tmp_path,
):
    session(
        tmp_path,
        token("2026-04-19T23:59:59Z", model="recorded-model"),
        token("invalid"),
        token(),
        token(),
    )

    narrow = json.loads(run(tmp_path).stdout)
    wide = json.loads(run(tmp_path, since="20260419").stdout)
    assert narrow["daily"] == [
        row for row in wide["daily"] if row["date"] == "2026-04-20"
    ]
    assert narrow["daily"][0]["model"] == "recorded-model"
    assert narrow["daily"][0]["messages"] == 1
    assert narrow["stats"]["repeated_usage"] == 1


def test_bad_utf8_fifo_and_counts_leave_healthy_usage_available(tmp_path):
    path = session(
        tmp_path,
        b'{"type":"\xff"}',
        token(model="recorded-model", input_tokens=11, cached=-3, output=float("inf")),
        token(model="recorded-model", input_tokens=10, cached=2, output=-4),
        token(model="recorded-model", input_tokens=7, cached=2, output=3),
    )
    os.mkfifo(path.with_name("fifo.jsonl"))
    report = json.loads(run(tmp_path).stdout)

    row = report["daily"][0]
    assert (row["input_tokens"], row["cache_read_tokens"], row["output_tokens"]) == (
        24,
        4,
        3,
    )
    assert "incomplete scan: invalid UTF-8 lines=1" in report["warnings"]
    assert "incomplete scan: invalid token counts=3" in report["warnings"]
    assert "incomplete scan: non-regular session files=1" in report["warnings"]


def test_anchor_with_undecodable_path_still_emits_json(tmp_path, raw_name):
    name = raw_name(b"session-\xff.jsonl")
    if name is None:
        pytest.skip("this filesystem only allows UTF-8 names")
    session(tmp_path, token(), name=name)
    report = json.loads(run(tmp_path).stdout)
    assert len(report["source_anchors"]) == 1
    assert report["daily"][0]["messages"] == 1


def test_source_anchor_accounts_for_file_identity(tmp_path):
    path = session(tmp_path, token())
    fingerprint = f"{tmp_path.resolve()}\n{path.relative_to(tmp_path)}\n{path.stat().st_ino}".encode(
        "utf-8"
    )
    assert json.loads(run(tmp_path).stdout)["source_anchors"] == [
        hashlib.sha256(fingerprint).hexdigest()[:24]
    ]


@pytest.mark.parametrize("until", ["99991230", "99991231"])
def test_accepts_full_date_bounds_without_padding_overflow(tmp_path, until):
    session(tmp_path, token())
    assert json.loads(run(tmp_path, since="00010101", until=until).stdout)["daily"]


def test_argument_errors_use_json_envelope(tmp_path):
    invalid_date = run(tmp_path, since="202641", check=False)
    assert invalid_date.returncode == 2
    assert "expected YYYYMMDD" in json.loads(invalid_date.stdout)["error"]

    missing_flags = subprocess.run(
        [sys.executable, str(READER)],
        text=True,
        capture_output=True,
        check=False,
    )
    assert missing_flags.returncode == 2
    assert "--since" in json.loads(missing_flags.stdout)["error"]


def test_fork_uses_parseable_envelope_timestamp_when_payload_is_bad(tmp_path):
    epoch = int(datetime.fromisoformat(TIMESTAMP.replace("Z", "+00:00")).timestamp())
    session(
        tmp_path,
        {
            "type": "session_meta",
            "timestamp": "2026-04-20T12:00:00.500Z",
            "payload": {"forked_from_id": "parent", "timestamp": "invalid"},
        },
        {
            "type": "event_msg",
            "payload": {"type": "task_started", "started_at": epoch - 0.1},
        },
        token(),
        {
            "type": "event_msg",
            "timestamp": "2026-04-20T12:00:00.250Z",
            "payload": {"type": "task_started", "started_at": epoch},
        },
        token(input_tokens=10),
        {
            "type": "event_msg",
            "timestamp": "2026-04-20T12:00:00.750Z",
            "payload": {"type": "task_started", "started_at": epoch},
        },
        token(input_tokens=14),
    )
    report = json.loads(run(tmp_path).stdout)
    assert report["stats"]["replayed_fork_usage"] == 2
    assert report["daily"][0]["input_tokens"] == 12


def test_fork_without_cutoff_warns_and_omits_ambiguous_usage(tmp_path):
    session(
        tmp_path,
        {"type": "session_meta", "payload": {"forked_from_id": "parent"}},
        token(),
    )
    report = json.loads(run(tmp_path).stdout)
    assert report["daily"] == []
    assert (
        "incomplete scan: forks without a usable cutoff timestamp=1"
        in report["warnings"]
    )


@pytest.fixture
def reader():
    loader = importlib.machinery.SourceFileLoader("codex_reader", str(READER))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def test_scan_failures_surface_alongside_healthy_usage(
    tmp_path, reader, monkeypatch, capsys
):
    session(
        tmp_path,
        token("2026-04-20T12:00:00", model="recorded-model"),
        name="healthy.jsonl",
    )
    denied = session(tmp_path, token(), name="denied.jsonl")
    unreadable = session(tmp_path, token(), name="unreadable.jsonl")
    real_open = open
    real_walk = os.walk

    def open_session(path, *args, **kwargs):
        if path == str(denied):
            raise PermissionError
        if path == str(unreadable):
            return Unreadable()
        return real_open(path, *args, **kwargs)

    class Unreadable:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

        def __iter__(self):
            raise OSError("read failure")

    def walk(path, *, onerror=None, **kwargs):
        if onerror is not None:
            onerror(PermissionError())
        return real_walk(path, onerror=onerror, **kwargs)

    monkeypatch.setattr(reader, "open", open_session, raising=False)
    monkeypatch.setattr(reader.os, "walk", walk)
    assert reader.main(["--root", str(tmp_path), "--since", DAY, "--until", DAY]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["daily"][0]["messages"] == 1
    assert report["warnings"] == [
        "incomplete scan: directory scan failures=1",
        "incomplete scan: file open failures=1",
        "incomplete scan: file read failures=1",
    ]


def test_oversized_counts_leave_healthy_sqlite_compatible_totals(tmp_path):
    limit = (1 << 63) - 1
    session(
        tmp_path,
        token(model="recorded-model", input_tokens=7, cached=0, output=1),
        token(model="recorded-model", input_tokens=limit + 1, cached=0, output=limit),
    )
    report = json.loads(run(tmp_path).stdout)
    assert report["daily"][0]["input_tokens"] == 7
    assert report["daily"][0]["output_tokens"] == 1
    assert "incomplete scan: invalid token counts=1" in report["warnings"]
    assert (
        "incomplete scan: token totals outside SQLite integer range=1"
        in report["warnings"]
    )


def test_copied_file_at_same_path_changes_source_anchor(tmp_path):
    path = session(tmp_path, token())
    original = json.loads(run(tmp_path).stdout)["source_anchors"]
    renamed = path.rename(path.with_suffix(".backup"))
    path.write_bytes(renamed.read_bytes())
    assert json.loads(run(tmp_path).stdout)["source_anchors"] != original


def test_codex_anchors_exclude_pruned_directory_branches(tmp_path):
    session(tmp_path, token())
    session(tmp_path, token(), day="22")
    assert len(json.loads(run(tmp_path).stdout)["source_anchors"]) == 1


def test_codex_keeps_identical_usage_from_different_context_models(tmp_path):
    first = {"type": "turn_context", "payload": {"model": "gpt-one"}}
    second = {"type": "turn_context", "payload": {"model": "gpt-two"}}
    session(tmp_path, first, token(), second, token())
    assert {row["model"] for row in json.loads(run(tmp_path).stdout)["daily"]} == {
        "gpt-one",
        "gpt-two",
    }


def test_codex_reports_excess_cache_and_sparse_truncated_records(tmp_path):
    session(tmp_path, token(cached=12), *[{}] * 25, b'{"type": "event_msg"')
    report = json.loads(run(tmp_path).stdout)
    assert report["daily"][0]["cache_read_tokens"] == 7
    assert "incomplete scan: cache reads exceeding input tokens=1" in report["warnings"]
    assert "incomplete scan: malformed JSON lines=1" in report["warnings"]


def test_codex_reports_nul_only_integrity_gaps_separately(tmp_path):
    path = session(
        tmp_path,
        token(model="recorded-model"),
        b"\0" * (2**20),
        b"\0\r",
        token(model="recorded-model", input_tokens=8),
        b"",
    )
    with path.open("ab") as stream:
        stream.write(b"\0")
    report = json.loads(run(tmp_path).stdout)
    assert report["nul_only_lines"] == 3
    assert report["stats"]["unparseable_lines"] == 0
    assert report["stats"]["total_lines"] == 6
    assert report["daily"][0]["messages"] == 2
    assert report["warnings"] == []


@pytest.mark.parametrize("line", [b"\0{}", b"{}\0", b" \0", b"\0\t", b"\0\r\0"])
def test_codex_treats_mixed_nul_content_as_malformed_json(tmp_path, line):
    session(tmp_path, token(model="recorded-model"), line)
    report = json.loads(run(tmp_path).stdout)
    assert report["nul_only_lines"] == 0
    assert report["stats"]["unparseable_lines"] == 1
    assert "incomplete scan: malformed JSON lines=1" in report["warnings"]


@pytest.mark.parametrize("info", [{"last_token_usage": [7]}, [7]])
def test_codex_marks_malformed_usage_in_the_window_incomplete(tmp_path, info):
    malformed = token()
    malformed["payload"]["info"] = info
    session(tmp_path, token(model="recorded-model"), malformed)

    report = json.loads(run(tmp_path).stdout)
    assert report["daily"][0]["messages"] == 1
    assert report["stats"]["skipped_no_info"] == 1
    assert report["warnings"] == ["incomplete scan: malformed usage records=1"]
    # A bad record on another day does not make this window partial.
    other_day = json.loads(run(tmp_path, since="20260421", until="20260421").stdout)
    assert other_day["warnings"] == []


@pytest.mark.parametrize("info", [None, {}, {"last_token_usage": None}])
def test_codex_records_without_usage_are_not_incomplete(tmp_path, info):
    empty = token()
    empty["payload"]["info"] = info
    session(tmp_path, token(model="recorded-model"), empty)
    report = json.loads(run(tmp_path).stdout)
    assert report["stats"]["skipped_no_info"] == 1
    assert report["warnings"] == []


def test_codex_rejects_fractional_token_counts(tmp_path):
    session(tmp_path, token(model="gpt-5", input_tokens=1.9, cached=0, output=3))
    report = json.loads(run(tmp_path).stdout)
    assert report["daily"][0]["input_tokens"] == 0
    assert report["daily"][0]["output_tokens"] == 3
    assert "incomplete scan: invalid token counts=1" in report["warnings"]


def counted(total, model=None):
    row = token(model=model)
    row["payload"]["info"]["total_token_usage"] = {"input_tokens": total}
    return row


def turn(model):
    return {"type": "turn_context", "payload": {"model": model}}


def test_codex_skips_usage_repeated_after_a_model_switch(tmp_path):
    session(
        tmp_path, turn("gpt-one"), counted(7), turn("gpt-two"), counted(7), counted(14)
    )
    report = json.loads(run(tmp_path).stdout)
    assert [(row["model"], row["messages"]) for row in report["daily"]] == [
        ("gpt-one", 1),
        ("gpt-two", 1),
    ]
    assert report["stats"]["repeated_usage"] == 1


@pytest.mark.parametrize("live_model", ["gpt-one", "gpt-two"])
def test_codex_fork_skips_a_repeat_of_the_last_replayed_usage(tmp_path, live_model):
    meta = {
        "type": "session_meta",
        "timestamp": TIMESTAMP,
        "payload": {"forked_from_id": "parent", "timestamp": TIMESTAMP},
    }
    started = {
        "type": "event_msg",
        "timestamp": TIMESTAMP,
        "payload": {
            "type": "task_started",
            "started_at": datetime(2026, 4, 20, 12, tzinfo=timezone.utc).timestamp(),
        },
    }
    replay = [meta, turn("gpt-one"), counted(7), counted(14)]
    session(tmp_path, *replay, started, turn(live_model), counted(14), counted(21))
    report = json.loads(run(tmp_path).stdout)
    assert [(row["model"], row["messages"]) for row in report["daily"]] == [
        (live_model, 1)
    ]
    assert report["stats"]["replayed_fork_usage"] == 2
    assert report["stats"]["repeated_usage"] == 1


def write_row(tmp_path, *counts, model="gpt-6.2-sol"):
    """Daily row of one session with (input, cached, reported write) requests."""
    rows = []
    for number, (total, cached, write) in enumerate(counts):
        row = token(model=model, input_tokens=total, cached=cached, output=number)
        usage = row["payload"]["info"]["last_token_usage"]
        usage["cache_write_input_tokens"] = write
        rows.append(row)
    session(tmp_path, *rows)
    report = json.loads(run(tmp_path).stdout)
    (row,) = report["daily"]
    return row, report["warnings"]


def split(row):
    return (
        row["input_tokens"],
        row["cache_creation_tokens"],
        row["cache_read_tokens"],
        row.get("cache_creation_estimated_tokens"),
    )


@pytest.mark.parametrize(
    "model", ["gpt-5.6", "gpt-6-astra", "openai/gpt-6.2-sol", "gpt-10"]
)
def test_codex_estimates_unreported_cache_writes(tmp_path, model):
    row, warnings = write_row(tmp_path, (5000, 3000, 0), model=model)
    assert split(row) == (0, 2000, 3000, 2000)
    assert warnings == []


@pytest.mark.parametrize(
    "model", ["gpt-5", "gpt-5.5", "gpt-5.5-fast", "codex-auto-review", "gpt-oss-120b"]
)
def test_codex_estimates_no_writes_for_models_without_a_charge(tmp_path, model):
    row, _ = write_row(tmp_path, (5000, 3000, 0), model=model)
    assert split(row) == (2000, 0, 3000, None)


def test_codex_estimates_no_writes_for_short_prompts(tmp_path):
    row, _ = write_row(tmp_path, (1023, 0, 0), (1024, 0, 0))
    assert split(row) == (1023, 1024, 0, 1024)


def test_codex_prefers_reported_cache_writes(tmp_path):
    row, _ = write_row(tmp_path, (5000, 3000, 1500), (5000, 4900, 0))
    assert split(row) == (600, 1500, 7900, None)


def test_codex_estimates_do_not_depend_on_the_window(tmp_path):
    """A write reported on an earlier day ends the estimates in every window."""
    rows = [
        token(f"2026-04-{day}T12:00:00Z", model="gpt-6.2-sol", input_tokens=5000)
        for day in (19, 20)
    ]
    rows[0]["payload"]["info"]["last_token_usage"]["cache_write_input_tokens"] = 1500
    session(tmp_path, *rows, day="19")
    for since in ("20260419", DAY):
        report = json.loads(run(tmp_path, since=since).stdout)
        assert split(report["daily"][-1]) == (4998, 0, 2, None)


def test_codex_limits_cache_writes_to_uncached_input(tmp_path):
    row, warnings = write_row(tmp_path, (5000, 3000, 2500))
    assert split(row) == (0, 2000, 3000, None)
    assert any("cache writes exceeding" in warning for warning in warnings)


def compress(path):
    """Replace a log with a valid zstd frame of one uncompressed block."""
    content = path.read_bytes()
    assert len(content) < 128 * 1024
    packed = path.with_name(path.name + ".zst")
    packed.write_bytes(
        b"\x28\xb5\x2f\xfd\xa0"
        + len(content).to_bytes(4, "little")
        + (len(content) << 3 | 1).to_bytes(3, "little")
        + content
    )
    return packed


def run_through_aiusage(root):
    loader = importlib.machinery.SourceFileLoader(
        "aiusage_compressed", str(READER.parents[1] / "bin" / "aiusage")
    )
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec
    aiusage = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = aiusage
    loader.exec_module(aiusage)
    host = aiusage.HostCfg(name="here")
    result = aiusage.run_local_reader(host, READER, DAY, DAY, str(root))
    assert result["exit_code"] == 0, result["stderr"]
    return json.loads(result["stdout"])


def test_compressed_sessions_count_once(tmp_path):
    compress(session(tmp_path, token(model="gpt-5.5"), name="old.jsonl")).with_name(
        "old.jsonl"
    ).unlink()
    # Both forms exist while Codex is compressing.
    compress(
        session(tmp_path, token(model="gpt-5.5", input_tokens=30), name="both.jsonl")
    )

    report = run_through_aiusage(tmp_path)

    if (
        "incomplete scan: compressed sessions without a zstd decoder=1"
        in (report["warnings"])
    ):
        pytest.skip("no zstd decoder on this machine")
    assert report["warnings"] == []
    assert [(r["messages"], r["input_tokens"]) for r in report["daily"]] == [(2, 33)]


def test_unreadable_compressed_session_makes_the_scan_incomplete(tmp_path):
    packed = compress(session(tmp_path, token()))
    packed.with_name("session.jsonl").unlink()
    packed.write_bytes(packed.read_bytes()[:-4])

    warnings = run_through_aiusage(tmp_path)["warnings"]

    assert len(warnings) == 1
    assert "compressed sessions" in warnings[0]
    # The reader alone, without the helper that aiusage sends, says so too.
    alone = json.loads(run(tmp_path).stdout)["warnings"]
    assert alone == ["incomplete scan: compressed sessions without a zstd decoder=1"]


def test_archived_threads_are_read_once(tmp_path):
    root = tmp_path / "sessions"
    session(root, token(), name="rollout-a.jsonl")
    folder = tmp_path / "archived_sessions"
    folder.mkdir()
    for name in ("rollout-a.jsonl", "rollout-b.jsonl"):  # a is being moved
        (folder / name).write_text(json.dumps(token()) + "\n")
    report = json.loads(run(root).stdout)
    assert report["daily"][0]["messages"] == 2
