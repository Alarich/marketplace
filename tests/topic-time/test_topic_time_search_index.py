from __future__ import annotations

import json
import os
import random
import sqlite3
import stat
import zlib
from pathlib import Path

import pytest

from test_topic_time_flow import (
    debug_counts,
    import_report_module,
    pi_rows,
    run_topic_time,
    write_archive_config,
    write_claude_session,
    write_codex_archive,
    write_copilot_archive,
    write_jsonl,
    write_opencode_archive,
    write_pi_session,
)


@pytest.fixture
def indexed_archive(tmp_path):
    archive = tmp_path / "archive"
    config = write_archive_config(tmp_path, archive)
    index = (
        Path(os.environ["AI_DEV_TOOLS_DATA_HOME"])
        / "topic-time"
        / "search-index"
        / "prefilter.sqlite3"
    )
    return archive, config, index


def report(config, keyword, *extra):
    return run_topic_time(
        config,
        "report",
        "--keywords",
        keyword,
        "--no-jira",
        "--json",
        "--debug",
        *extra,
    )


def test_search_index_report_equality_and_privacy(indexed_archive, tmp_path):
    archive, config, index = indexed_archive
    host = "example-host"
    write_claude_session(archive, host, "-synthetic-repo", "phrase", "CAFÉ new phrase")
    write_claude_session(archive, host, "-synthetic-decoy", "decoy", "DEMO-10")
    write_jsonl(
        archive / "hosts" / host / "projects" / "-synthetic-repo" / "branch.jsonl",
        [
            {
                "type": "user",
                "timestamp": "2026-02-03T09:00:00Z",
                "gitBranch": "feature/only-DEMO-1",
                "message": {"content": "other content"},
            }
        ],
    )
    pi = pi_rows("metadata", "normal", cwd="/synthetic/cwdneedle")
    pi.append(
        {
            "type": "session_info",
            "timestamp": "2026-02-03T10:06:01Z",
            "name": "metaneedle",
        }
    )
    write_pi_session(archive, host, "project", "metadata", pi)
    write_codex_archive(archive)
    write_copilot_archive(archive)
    write_opencode_archive(archive, tmp_path)

    cold = report(config, "CAFÉ new phrase")
    assert index.is_file()
    build = run_topic_time(config, "index")
    assert "checked" in build.stderr and "bytes" in build.stderr
    assert stat.S_IMODE(index.stat().st_mode) == 0o600
    assert stat.S_IMODE(index.parent.stat().st_mode) == 0o700
    raw = index.read_bytes()
    for private in (b"example-host", b"cwdneedle", b"metaneedle", b"new phrase"):
        assert private not in raw

    for keyword, expected in (
        ("CAFÉ new phrase", "phrase"),
        ("DEMO-1", "branch"),
        ("cwdneedle", "metadata"),
        ("metaneedle", "metadata"),
        ("Summarize the tiers", "root-thread"),
        ("child pricing notes", "ses_root"),
        ("fé,tiers", "phrase"),
    ):
        warm = report(config, keyword)
        full = report(config, keyword, "--no-index")
        assert warm.stdout == full.stdout
        assert expected in {
            row["sid"] for row in json.loads(full.stdout)["per_session"]
        }
        warm_counts = debug_counts(warm.stderr)
        if keyword == "fé,tiers":
            assert (
                warm_counts["sessions_parsed"]
                == debug_counts(full.stderr)["sessions_parsed"]
            )
        else:
            assert warm_counts["sessions_skipped_index"] > 0
    assert cold.stdout == report(config, "CAFÉ new phrase", "--no-index").stdout
    markdown = ("report", "--keywords", "CAFÉ new phrase", "--no-jira")
    assert (
        run_topic_time(config, *markdown).stdout
        == run_topic_time(config, *markdown, "--no-index").stdout
    )


def test_search_index_tracks_subagent_edits_and_live_analyzer_cwd(
    indexed_archive, tmp_path
):
    archive, config, _ = indexed_archive
    host = "example-host"
    slug = "-synthetic-repo"
    write_claude_session(archive, host, slug, "searchable", "normal text")
    assert json.loads(report(config, "needle").stdout)["kept"] == 0
    child = (
        archive
        / "hosts"
        / host
        / "projects"
        / slug
        / "searchable"
        / "subagents"
        / "agent-synthetic.jsonl"
    )
    row = {
        "type": "user",
        "timestamp": "2026-02-03T09:01:00Z",
        "message": {"content": "first needle"},
    }
    write_jsonl(child, [row])
    assert (
        report(config, "first needle").stdout
        == report(config, "first needle", "--no-index").stdout
    )
    info = child.stat()
    row["message"]["content"] = "other needle"
    write_jsonl(child, [row])
    os.utime(child, ns=(info.st_atime_ns, info.st_mtime_ns))
    changed = report(config, "other needle")
    assert changed.stdout == report(config, "other needle", "--no-index").stdout
    assert json.loads(changed.stdout)["kept"] == 1

    analyzer = tmp_path / "no-session-analyzer-db"
    analyzer.mkdir()
    with sqlite3.connect(analyzer / "sessions.db") as db:
        db.execute(
            "CREATE TABLE sessions (session_id, host, cwd, started_at, ended_at)"
        )
        db.execute(
            "INSERT INTO sessions VALUES (?, ?, ?, NULL, NULL)",
            ("searchable", host, "/synthetic/analyzerneedle"),
        )
    live = report(config, "analyzerneedle")
    assert live.stdout == report(config, "analyzerneedle", "--no-index").stdout
    assert {row["sid"] for row in json.loads(live.stdout)["per_session"]} == {
        "searchable"
    }


def test_search_index_keeps_pi_fork_dependencies_live(indexed_archive):
    archive, config, _ = indexed_archive
    host = "example-host"
    parent = pi_rows("parent", "parent material")
    fork = pi_rows("fork", "copied needle", parent_session="parent.jsonl")
    write_pi_session(archive, host, "project", "parent", [parent[0], fork[1]])
    write_pi_session(archive, host, "project", "fork", fork[:2])
    first = report(config, "copied needle")
    assert first.stdout == report(config, "copied needle", "--no-index").stdout
    assert {row["sid"] for row in json.loads(first.stdout)["per_session"]} == {"parent"}
    parent[1]["id"] = "replacement-info"
    write_pi_session(archive, host, "project", "parent", parent)
    changed = report(config, "copied needle")
    assert changed.stdout == report(config, "copied needle", "--no-index").stdout
    assert {row["sid"] for row in json.loads(changed.stdout)["per_session"]} == {"fork"}


def test_search_index_falls_back_when_locked_corrupt_or_unwritable(indexed_archive):
    archive, config, index = indexed_archive
    write_claude_session(archive, "example-host", "-synthetic-test", "match", "needle")
    write_claude_session(archive, "example-host", "-synthetic-test", "miss", "other")
    baseline = report(config, "needle", "--no-index")
    assert not index.exists()
    run_topic_time(config, "index")
    with sqlite3.connect(index) as db:
        db.execute("BEGIN EXCLUSIVE")
        locked = report(config, "needle")
    assert locked.stdout == baseline.stdout
    assert debug_counts(locked.stderr)["sessions_parsed"] == 2
    with sqlite3.connect(index) as db:
        rows = db.execute("SELECT id, entry FROM filters").fetchall()
        db.executemany(
            "UPDATE filters SET entry = ? WHERE id = ?",
            [(entry[:96] + zlib.compress(bytes(4096)), key) for key, entry in rows],
        )
    assert report(config, "needle").stdout == baseline.stdout
    index.write_bytes(b"synthetic corruption")
    corrupt = report(config, "needle")
    assert corrupt.stdout == baseline.stdout
    assert debug_counts(corrupt.stderr)["sessions_parsed"] == 2
    index.unlink()
    index.parent.chmod(0o500)
    try:
        assert report(config, "needle").stdout == baseline.stdout
        assert not index.exists()
    finally:
        index.parent.chmod(0o700)


def test_search_index_does_not_write_into_the_archive(indexed_archive):
    archive, config, index = indexed_archive
    write_claude_session(archive, "example-host", "-synthetic-test", "match", "needle")
    index.parent.parent.mkdir(parents=True)
    index.parent.symlink_to(archive, target_is_directory=True)
    before = sorted(archive.rglob("*"))
    assert (
        report(config, "needle").stdout == report(config, "needle", "--no-index").stdout
    )
    assert not run_topic_time(config, "index", check=False).returncode == 0
    assert sorted(archive.rglob("*")) == before


def test_search_index_preserves_named_pricing_notice(indexed_archive):
    archive, config, _ = indexed_archive
    prices = (
        Path(os.environ["AI_DEV_TOOLS_DATA_HOME"])
        / "aiusage"
        / "cache"
        / "litellm_pricing.json"
    )
    prices.parent.mkdir(parents=True)
    prices.write_text(
        json.dumps({"models": {"synthetic-priced": {"input_cost_per_token": 0.01}}}),
        encoding="utf-8",
    )
    root = archive / "hosts" / "example-host" / "projects" / "-synthetic-repo"
    for sid, text, model in (
        ("matching", "needle", "synthetic-matching"),
        ("unrelated", "other", "synthetic-unrelated"),
        ("duplicate", "other", "synthetic-unrelated"),
    ):
        write_jsonl(
            root / f"{sid}.jsonl",
            [
                {
                    "type": "user",
                    "timestamp": "2026-02-03T09:00:00Z",
                    "message": {"content": text},
                },
                {
                    "type": "assistant",
                    "timestamp": "2026-02-03T09:00:15Z",
                    "message": {
                        "content": [{"type": "text", "text": text}],
                        "model": model,
                        "usage": {"input_tokens": 1, "output_tokens": 1},
                    },
                },
            ],
        )
    run_topic_time(config, "index")
    warm = report(config, "needle")
    full = report(config, "needle", "--no-index")
    assert warm.stdout == full.stdout
    assert "synthetic-unrelated" in json.loads(warm.stdout)["pricing_notice"]
    counts = debug_counts(warm.stderr)
    assert counts["sessions_skipped_index"] == 2
    assert counts["sessions_parsed"] == 2


def test_search_index_invalidates_extraction_code(indexed_archive, monkeypatch):
    archive, _config, index_path = indexed_archive
    import_report_module()
    from topic_time import search_index
    from topic_time.adapters import discover_session_descriptors

    write_claude_session(archive, "example-host", "-synthetic-test", "match", "needle")
    (descriptor,) = discover_session_descriptors(archive)
    data_root = index_path.parent.parent
    with search_index.SearchIndex(data_root, archive, None) as index:
        stamp = index.stamp(descriptor)
        assert stamp is not None
        assert index.store(stamp, search_index.make_bitset(["needle"]), bytes(32))
    monkeypatch.setattr(
        search_index, "_code_version", lambda: b"new extraction version"
    )
    with search_index.SearchIndex(data_root, archive, None) as index:
        stamp = index.stamp(descriptor)
        assert stamp is not None
        assert index.lookup(stamp) is None


def test_large_filter_stays_sparse_and_matches_across_blocks():
    import_report_module()
    from topic_time import search_index

    rng = random.Random(109)
    text = "".join(rng.choices("abcdef0123456789", k=150000))
    # Put the phrase across the 64 KiB boundary inside one searchable surface.
    text = text[:65534] + "Éclair rework" + text[65534:]
    bits = search_index.make_bitset([text, text])
    assert len(bits) >= 4096
    assert sum(bin(byte).count("1") for byte in bits) <= len(bits)
    assert search_index.might_match(
        bits, search_index.query_positions(["ÉCLAIR REWORK"])
    )
    assert not search_index.might_match(
        bits, search_index.query_positions(["未収録 難読語"])
    )


def test_long_grams_must_coexist_and_cover_chunk_boundaries():
    import_report_module()
    from topic_time import search_index

    text = "!" * ((1 << 20) - len("abcd")) + "abcd efgh"
    query = search_index.query_positions(["abcd efgh"])
    assert query[0][0] == 5
    assert search_index.might_match(search_index.make_bitset([text]), query)
    split = ["abcd " + "!" * (1 << 20), " efgh"]
    assert not search_index.might_match(search_index.make_bitset(split), query)
    assert search_index.query_positions(["x" * 513]) is None


def test_spawn_and_serial_builds_and_reports_agree(indexed_archive):
    archive, config, index = indexed_archive
    for i, keyword in enumerate(("needle", "other", "needle", "another")):
        write_claude_session(
            archive, "example-host", "-synthetic-repo", f"log-{i}", keyword
        )
    serial = report(config, "needle", "--workers", "1", "--no-index")
    parallel = report(config, "needle", "--workers", "4", "--no-index")
    assert parallel.stdout == serial.stdout
    assert debug_counts(parallel.stderr) == debug_counts(serial.stderr)
    run_topic_time(config, "index", "--workers", "4")
    assert index.is_file()
    warm = report(config, "needle", "--workers", "4")
    assert warm.stdout == serial.stdout
    assert debug_counts(warm.stderr)["sessions_skipped_index"] == 2


def test_process_start_failure_falls_back_to_serial(indexed_archive, monkeypatch):
    archive, _, _ = indexed_archive
    import_report_module()
    from topic_time import parallel
    from topic_time.adapters import discover_session_descriptors

    for i in range(2):
        write_claude_session(
            archive, "example-host", "-synthetic-repo", f"log-{i}", "needle"
        )
    descriptors = discover_session_descriptors(archive)

    def unavailable(*args, **kwargs):
        raise OSError("synthetic process limit")

    monkeypatch.setattr(parallel, "ProcessPoolExecutor", unavailable)
    monkeypatch.setattr(parallel.os, "cpu_count", lambda: 4)
    work = parallel.ordered_work([(d,) for d in descriptors], lambda d: d.sid, 4)
    assert [sid for _, sid in work] == ["log-0", "log-1"]


def test_fast_discovery_keeps_archive_layout_and_rejects_symlinked_leaves(
    indexed_archive,
):
    archive, _config, _index = indexed_archive
    import_report_module()
    from session_archive_layout import (
        ArchiveSafetyError,
        iter_harness_jsonl_files,
        iter_legacy_claude_jsonl_files,
    )
    from topic_time.adapters import discovery

    host = "example-host"
    write_claude_session(archive, host, "-synthetic-repo", "root", "needle")
    claude = archive / "hosts" / host / "projects" / "-synthetic-repo"
    subagents = claude / "root" / "subagents"
    workflows = subagents / "workflows"
    for folder in (subagents, workflows / "run-2", workflows / "run-1"):
        write_jsonl(folder / "agent-one.jsonl", [{}])
    write_jsonl(workflows / "run-1" / "journal.jsonl", [{}])
    write_jsonl(workflows / "agent-stray.jsonl", [{}])
    write_pi_session(archive, host, "nested/project", "pi-log", pi_rows("pi-log"))
    write_codex_archive(archive)
    write_copilot_archive(archive)
    found = list(discovery.iter_legacy_claude_jsonl_files(archive))
    assert found == list(iter_legacy_claude_jsonl_files(archive))
    assert [path.parent.name for *_, path in found[1:]] == [
        "subagents",
        "run-1",
        "run-2",
    ]
    for harness in ("codex", "pi", "copilot"):
        kwargs = {"recursive": harness != "copilot"}
        assert list(
            discovery.iter_harness_jsonl_files(archive, harness, **kwargs)
        ) == list(iter_harness_jsonl_files(archive, harness, **kwargs))
    outside = archive.parent / "missing.jsonl"
    for link in (
        workflows / "run-1" / "agent-link.jsonl",
        workflows / "run-link",
        claude / "outside.jsonl",
    ):
        link.symlink_to(outside)
        with pytest.raises(ArchiveSafetyError):
            list(discovery.iter_legacy_claude_jsonl_files(archive))
        link.unlink()
    workflows.rename(archive.parent / "workflows")
    workflows.symlink_to(archive.parent / "workflows", target_is_directory=True)
    with pytest.raises(ArchiveSafetyError):
        list(discovery.iter_legacy_claude_jsonl_files(archive))


def test_a_new_workflow_log_is_found_in_an_indexed_session(indexed_archive):
    archive, config, _index = indexed_archive
    host, slug = "example-host", "-synthetic-repo"
    write_claude_session(archive, host, slug, "root", "ordinary")
    run_topic_time(config, "index")
    before = report(config, "needle")
    assert json.loads(before.stdout)["per_session"] == []
    assert debug_counts(before.stderr)["sessions_skipped_index"] == 1

    run = archive / "hosts" / host / "projects" / slug / "root/subagents/workflows/run"
    write_jsonl(
        run / "agent-one.jsonl",
        [
            {
                "type": "user",
                "timestamp": f"2026-02-03T10:0{minute}:00Z",
                "isSidechain": True,
                "message": {"role": "user", "content": "needle"},
            }
            for minute in range(2)
        ],
    )
    after = json.loads(report(config, "needle").stdout)
    assert [row["sid"] for row in after["per_session"]] == ["root"]
