from __future__ import annotations

import gzip
import json
import os
import sqlite3
import sys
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

HOST = "example-host"


@pytest.fixture
def searched_archive(tmp_path):
    archive = tmp_path / "archive"
    return archive, write_archive_config(tmp_path, archive)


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


def sids(result):
    return {row["sid"] for row in json.loads(result.stdout)["per_session"]}


def candidates(module, monkeypatch, keywords, *, parse_all=False, workers=1):
    with monkeypatch.context() as patch:
        if parse_all:
            patch.setattr(
                module, "_sessions_to_parse", lambda found, *_: list(range(len(found)))
            )
        return module.run_candidates(keywords, None, None, workers=workers)


def raw_search(*keywords):
    import_report_module()
    from topic_time.raw_search import RawSearch

    return RawSearch([keyword.lower() for keyword in keywords])


def write_every_harness(archive, tmp_path):
    write_claude_session(archive, HOST, "-synthetic-repo", "phrase", "CAFÉ new phrase")
    write_claude_session(archive, HOST, "-synthetic-decoy", "decoy", "DEMO-10")
    folder = archive / "hosts" / HOST / "projects" / "-synthetic-repo"
    row = {"type": "user", "timestamp": "2026-02-03T09:00:00Z"}
    write_jsonl(
        folder / "branch.jsonl",
        [
            {
                **row,
                "gitBranch": "feature/only-DEMO-1",
                "message": {"content": "other content"},
            }
        ],
    )
    write_jsonl(
        folder / "command.jsonl",
        [
            {
                **row,
                "message": {
                    "content": "<command-name>/deploy</command-name>\n"
                    "<command-args>staging now</command-args>"
                },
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
    write_pi_session(archive, HOST, "project", "metadata", pi)
    write_codex_archive(archive)
    write_copilot_archive(archive)
    write_opencode_archive(archive, tmp_path)


def test_raw_search_finds_what_parsing_every_session_finds(
    searched_archive, tmp_path, monkeypatch
):
    archive, config = searched_archive
    write_every_harness(archive, tmp_path)
    module = import_report_module()
    module.set_archive_root(archive)
    for keyword, expected in (
        ("CAFÉ new phrase", "phrase"),
        ("DEMO-1", "branch"),
        ("/deploy staging", "command"),
        ("cwdneedle", "metadata"),
        ("metaneedle", "metadata"),
        ("synthetic/repo", "phrase"),
        ("Summarize the tiers", "root-thread"),
        ("child pricing notes", "ses_root"),
        ("fé,tiers", "phrase"),
    ):
        keywords = keyword.split(",")
        full = candidates(module, monkeypatch, keywords, parse_all=True)
        assert expected in {row["sid"] for row in full}, keyword
        assert candidates(module, monkeypatch, keywords) == full
        result = report(config, keyword)
        assert debug_counts(result.stderr)["sessions_skipped_search"] > 0


def test_processes_and_a_single_process_agree(searched_archive, tmp_path, monkeypatch):
    archive, _ = searched_archive
    write_every_harness(archive, tmp_path)
    write_jsonl(
        archive
        / f"hosts/{HOST}/projects/-synthetic-repo/phrase/subagents/agent-a.jsonl",
        [
            {
                "type": "user",
                "timestamp": "2026-02-03T09:01:00Z",
                "isSidechain": True,
                "message": {"role": "user", "content": "phrase for a subagent"},
            }
        ],
    )
    module = import_report_module()
    module.set_archive_root(archive)
    monkeypatch.setattr(module, "_SERIAL_BYTES", 0)
    monkeypatch.setattr(module, "_JOB_FILES", 1)
    for keywords in (["phrase"], ["e"], ["tiers", "needle"]):
        alone = candidates(module, monkeypatch, keywords)
        assert alone
        assert candidates(module, monkeypatch, keywords, workers=3) == alone


def test_raw_search_accepts_every_lowercase_mapping():
    for original in map(chr, range(sys.maxunicode + 1)):
        lowered = original.lower()
        if lowered == original:
            continue
        search = raw_search(lowered)
        assert search.usable
        for ascii_only in (False, True):
            raw = json.dumps(f"x{original}y", ensure_ascii=ascii_only)
            assert search.in_text(raw.encode()), (hex(ord(original)), ascii_only)
            nested = json.dumps(raw, ensure_ascii=ascii_only)
            assert search.in_text(nested.encode()), (hex(ord(original)), ascii_only)
    # A capital sigma lowers differently at the end of a word.
    assert raw_search("ΟΔΟΣ").in_text("ΟΔΟΣ".encode())
    assert raw_search("ΟΔΟΣ").in_text(json.dumps("ΟΔΟΣ").encode())


@pytest.mark.parametrize(
    "text",
    [
        "src/app/main.py",
        r"C:\work\new",
        "tab\there",
        "<a & b>",
        "未収録 難読語",
        "🙂 done",
        "it's 100% + more?",
    ],
)
def test_raw_search_reads_through_json_escapes(text):
    search = raw_search(text)
    assert search.usable
    plain = json.dumps(text, ensure_ascii=False)
    units = text.encode("utf-16-be").hex()
    codes = [units[i : i + 4] for i in range(0, len(units), 4)]
    lower = '"' + "".join(f"\\u{code}" for code in codes) + '"'
    upper = '"' + "".join(f"\\u{code.upper()}" for code in codes) + '"'
    assert json.loads(lower) == json.loads(upper) == text
    for raw in (
        plain,
        json.dumps(text),
        json.dumps(plain),
        json.dumps(json.dumps(text)),
        plain.replace("/", "\\/"),
        lower,
        upper,
    ):
        assert search.in_text(raw.encode()), raw
    assert not search.in_text(b'"unrelated"')


def test_keywords_that_parsing_can_rebuild_are_not_ruled_out():
    for keyword in ('{"a": null}', "one\ntwo", '"quoted"', ": null", "\udc80"):
        assert not raw_search(keyword).usable


def test_raw_search_reads_damaged_joined_and_split_logs(tmp_path, monkeypatch):
    search = raw_search("needle phrase")
    from topic_time import raw_search as module

    monkeypatch.setattr(module, "_READ_BYTES", 7)
    path = tmp_path / "log.jsonl"
    path.write_bytes(b"x" * 500 + b"needle phrase" + b"x" * 500)
    assert search.in_file(path)
    path.write_bytes(b"x" * 500)
    assert not search.in_file(path)
    packed = tmp_path / "log.jsonl.gz"
    members = gzip.compress(b"x" * 90 + b"needle ") + gzip.compress(b"phrase")
    packed.write_bytes(members + b"\0" * 20)
    assert search.in_file(packed)
    packed.write_bytes(gzip.compress(b"other") + b"\0" * 20)
    assert not search.in_file(packed)
    # Parsing reports these, so they must reach it.
    for damaged in (gzip.compress(b"other")[:-4], b"not gzip"):
        packed.write_bytes(damaged)
        assert search.in_file(packed)
    packed.unlink()
    packed.symlink_to(path)
    assert search.in_file(packed)
    assert search.in_file(tmp_path / "missing.jsonl")


def test_analyzer_cwd_is_searched_too(searched_archive, tmp_path):
    archive, config = searched_archive
    write_claude_session(archive, HOST, "-synthetic-repo", "searchable", "normal text")
    assert sids(report(config, "analyzerneedle")) == set()
    analyzer = tmp_path / "no-session-analyzer-db"
    analyzer.mkdir()
    with sqlite3.connect(analyzer / "sessions.db") as db:
        db.execute(
            "CREATE TABLE sessions (session_id, host, cwd, started_at, ended_at)"
        )
        db.execute(
            "INSERT INTO sessions VALUES (?, ?, ?, NULL, NULL)",
            ("searchable", HOST, "/synthetic/analyzerneedle"),
        )
    assert sids(report(config, "analyzerneedle")) == {"searchable"}


def test_a_subagent_match_brings_in_the_whole_session(searched_archive):
    archive, config = searched_archive
    write_claude_session(archive, HOST, "-synthetic-repo", "root", "ordinary")
    assert sids(report(config, "needle")) == set()
    write_jsonl(
        archive
        / f"hosts/{HOST}/projects/-synthetic-repo"
        / "root/subagents/workflows/run/agent-one.jsonl",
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
    assert sids(report(config, "needle")) == {"root"}


def test_a_pi_fork_matches_on_its_own_text(searched_archive):
    archive, config = searched_archive
    parent = pi_rows("parent", "parent material")
    fork = pi_rows("fork", "copied needle", parent_session="parent.jsonl")
    write_pi_session(archive, HOST, "project", "parent", [parent[0], fork[1]])
    write_pi_session(archive, HOST, "project", "fork", fork[:2])
    assert sids(report(config, "copied needle")) == {"parent"}
    parent[1]["id"] = "replacement-info"
    write_pi_session(archive, HOST, "project", "parent", parent)
    assert sids(report(config, "copied needle")) == {"fork"}


def test_pricing_notice_names_only_models_of_matching_sessions(searched_archive):
    archive, config = searched_archive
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
    root = archive / "hosts" / HOST / "projects" / "-synthetic-repo"
    for sid, text, model, extra in (
        ("matching", "needle", "synthetic-matching", {}),
        ("unrelated", "other", "synthetic-unrelated", {}),
        # Parsed because of the raw text, but nothing searchable matches.
        ("unsearchable", "other", "synthetic-unsearchable", {"note": "needle"}),
    ):
        write_jsonl(
            root / f"{sid}.jsonl",
            [
                {
                    "type": "user",
                    "timestamp": "2026-02-03T09:00:00Z",
                    "message": {"content": text},
                    **extra,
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
    result = report(config, "needle")
    notice = json.loads(result.stdout)["pricing_notice"]
    assert "synthetic-matching" in notice
    assert "synthetic-un" not in notice
    counts = debug_counts(result.stderr)
    assert (counts["sessions_skipped_search"], counts["sessions_parsed"]) == (1, 2)


def _double(number):
    return number * 2


def _exit_in_a_worker(number, parent):
    if os.getpid() != parent:
        os._exit(1)
    return number * 2


def test_jobs_run_here_when_processes_cannot_start(monkeypatch):
    import_report_module()
    from topic_time import parallel

    def unavailable(*args, **kwargs):
        raise OSError("synthetic process limit")

    monkeypatch.setattr(parallel.os, "cpu_count", lambda: 4)
    with monkeypatch.context() as patch:
        patch.setattr(parallel, "ProcessPoolExecutor", unavailable)
        with parallel.Workers(4) as workers:
            results = list(workers.run(_double, ((i,) for i in range(20))))
    assert results == [((i,), i * 2) for i in range(20)]
    # A pool that dies midway loses no job.
    with parallel.Workers(2) as workers:
        jobs = ((i, os.getpid()) for i in range(20))
        results = list(workers.run(_exit_in_a_worker, jobs))
    assert sorted(result for _, result in results) == [i * 2 for i in range(20)]


def test_fast_discovery_keeps_archive_layout_and_rejects_symlinked_leaves(
    searched_archive,
):
    archive, _config = searched_archive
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
        recursive = harness != "copilot"
        assert list(
            discovery.iter_harness_jsonl_files(archive, harness, recursive=recursive)
        ) == list(iter_harness_jsonl_files(archive, harness, recursive=recursive))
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


def test_repeated_search_caches_only_verified_negative_gzip_results(
    tmp_path, monkeypatch
):
    import_report_module()
    from topic_time import raw_search as module

    path = tmp_path / "private-session.jsonl.gz"
    cache = tmp_path / "cache" / "search-misses.bin"
    path.write_bytes(gzip.compress(b"neutral", mtime=0))

    def run(word):
        search = module.RawSearch([word], cache)
        misses = set()
        found = search.in_file(path, misses)
        module.save_misses(cache, misses, search.query)
        return found

    assert not run("private-query")
    assert cache.stat().st_mode & 0o077 == 0
    assert len(cache.read_bytes()) == 64 and b"private" not in cache.read_bytes()
    with monkeypatch.context() as guard:
        guard.setattr(module, "_inflate", lambda *_: pytest.fail("inflated known miss"))
        assert not run("private-query")
    assert run("neutral")
    assert not run("keyword")
    stamp = path.stat()
    path.write_bytes(gzip.compress(b"keyword", mtime=0))
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert stamp.st_size == path.stat().st_size and run("keyword")
    assert not run("other")
    cache.write_bytes(b"damaged")
    assert not run("other")
    assert len(cache.read_bytes()) == 64
    path.write_bytes(path.read_bytes()[:-3])
    assert run("absent")
    path.unlink()
    assert run("absent")


def test_cached_cli_search_matches_full_report_after_edits(
    searched_archive, tmp_path, monkeypatch
):
    archive, config = searched_archive
    folder = archive / "hosts" / HOST / "projects" / "-repo"

    def put(sid, message):
        write_claude_session(archive, HOST, "-repo", sid, message)
        path = folder / f"{sid}.jsonl"
        zipped = path.with_suffix(".jsonl.gz")
        zipped.write_bytes(gzip.compress(path.read_bytes()))
        path.unlink()
        return zipped

    old = put("first", "CAFÉ")
    put("second", "other")
    env = {"AI_DEV_TOOLS_DATA_HOME": str(tmp_path / "data")}

    def run(*extra):
        result = run_topic_time(
            config,
            "report",
            "--keywords",
            "café",
            "--json",
            "--no-jira",
            "--workers",
            "2",
            *extra,
            env=env,
        )
        return sids(result)

    assert run() == {"first"}
    cache = tmp_path / "data" / "topic-time" / "search-misses.v2"
    assert not cache.exists()
    assert run("--cache-search") == run("--cache-search") == {"first"}
    assert cache.stat().st_size == 64
    stamp = cache.stat()
    legacy = cache.with_suffix(".bin")
    legacy.write_bytes(b"written after rollback")
    legacy.chmod(0o600)
    assert run("--cache-search") == {"first"}
    assert not legacy.exists()
    assert os.path.samestat(stamp, cache.stat())
    module = import_report_module()
    module.set_archive_root(archive)
    from topic_time import parallel

    monkeypatch.setattr(parallel.os, "cpu_count", lambda: 2)
    monkeypatch.setattr(module, "_SERIAL_BYTES", 0)
    monkeypatch.setattr(module, "_JOB_FILES", 1)
    observed = []

    class ObservedWorkers(parallel.Workers):
        def run(self, work, jobs):
            for batch, result in super().run(work, jobs):
                if work is module._search_job:
                    assert self._pool is not None
                    observed.append(result)
                yield batch, result

    monkeypatch.setattr(module, "Workers", ObservedWorkers)
    expected = candidates(module, monkeypatch, ["café"], parse_all=True)
    actual = module.run_candidates(["café"], None, None, workers=2, search_cache=cache)
    assert actual == expected and len(observed) == 2
    assert sum(len(misses) for _, misses in observed) == 1
    assert os.path.samestat(stamp, cache.stat())
    put("second", "CAFÉ")
    old.unlink()
    assert run("--cache-search") == run() == {"second"}


def test_cache_safety_and_large_log_fallback(tmp_path, monkeypatch, capsys):
    import_report_module()
    from topic_time import raw_search as module

    path = tmp_path / "log.jsonl.gz"
    path.write_bytes(gzip.compress(b"keyword"))
    cache = tmp_path / "search-misses.bin"
    private = tmp_path / "other"
    private.write_bytes(b"untouched")
    cache.symlink_to(private)
    search = module.RawSearch(["keyword"], cache)
    assert search.in_file(path, set())
    module.save_misses(cache, {b"x" * 32}, search.query)
    assert "cache unavailable" in capsys.readouterr().err
    assert private.read_bytes() == b"untouched" and cache.is_symlink()
    monkeypatch.setattr(module, "_MAX_LOG", 1)
    misses = set()
    assert not module.RawSearch(["absent"], cache).in_file(path, misses)
    assert not misses


def test_cold_cache_stops_reading_at_early_hit(tmp_path, monkeypatch):
    import_report_module()
    from topic_time import raw_search as module

    path = tmp_path / "log.jsonl.gz"
    cache = tmp_path / "empty.bin"
    path.write_bytes(gzip.compress(b"keyword" + b"x" * 2048, compresslevel=0))
    monkeypatch.setattr(module, "_READ_BYTES", 64)
    opened = module.open_regular_file
    reads = []

    from contextlib import contextmanager

    @contextmanager
    def capture(path):
        with opened(path) as raw:
            yield raw
            reads.append(raw.tell())

    monkeypatch.setattr(module, "open_regular_file", capture)
    misses = set()
    search = module.RawSearch(["keyword"], cache)
    assert search.in_file(path, misses)
    assert not misses and reads == [64]
    module.save_misses(cache, misses, search.query)
    assert not cache.exists()
    other = module.RawSearch(["unrelated"], cache)
    assert not other.in_file(path, misses)
    module.save_misses(cache, misses, other.query)
    reads.clear()
    assert search.in_file(path, set())
    assert reads[-1] == 64


def test_bounded_inflate_across_chunks_members_and_truncation(tmp_path):
    import io

    import_report_module()
    from topic_time import raw_search as module

    limit = 1 << 20
    first = b"a" * (limit - 3) + b"keyword" + b"x" * (2 * limit)
    packed = gzip.compress(first) + b"\0" * 7 + gzip.compress(b"end")
    chunks = list(module._inflate(io.BytesIO(packed)))
    assert max(map(len, chunks)) <= limit
    assert b"".join(chunks) == first + b"end"
    path = tmp_path / "large.jsonl.gz"
    path.write_bytes(packed)
    assert raw_search("keyword").in_file(path)
    assert not raw_search("missing").in_file(path)
    path.write_bytes(packed[:-1])
    misses = set()
    assert module.RawSearch(["missing"], tmp_path / "cache.bin").in_file(path, misses)
    assert not misses


def test_cache_is_bound_to_a_private_local_key(tmp_path, capsys):
    import_report_module()
    from topic_time import raw_search as module

    cache = tmp_path / "search-misses.bin"
    key = cache.with_suffix(".key")
    path = tmp_path / "sample.gz"
    path.write_bytes(gzip.compress(b"neutral"))
    search = module.RawSearch(["example"], cache)
    misses = set()
    assert not search.in_file(path, misses)
    module.save_misses(cache, misses, search.query)
    assert key.stat().st_mode & 0o077 == 0
    assert key.read_bytes() not in cache.read_bytes()
    key.unlink()
    replacement = module.RawSearch(["example"], cache)
    assert replacement.query != search.query
    assert not module._previous(cache, replacement.query)
    key.write_bytes(b"broken")
    for unsafe in ("damaged", "symlink"):
        if unsafe == "symlink":
            key.unlink()
            key.symlink_to(path)
        fallback = module.RawSearch(["example"], cache)
        assert fallback.cache is None
        assert not fallback.in_file(path, set())
        assert module.RawSearch(["neutral"], cache).in_file(path, set())
        assert "cache unavailable" in capsys.readouterr().err


def test_cache_upgrade_discards_legacy_misses_even_on_all_hits(tmp_path):
    import_report_module()
    from topic_time import raw_search as module

    legacy = tmp_path / "search-misses.bin"
    cache = tmp_path / "search-misses.v2"
    legacy.write_bytes(b"legacy")
    legacy.chmod(0o600)
    path = tmp_path / "match.gz"
    path.write_bytes(gzip.compress(b"keyword"))
    search = module.RawSearch(["keyword"], cache)
    misses = set()
    assert search.in_file(path, misses)
    module.save_misses(cache, misses, search.query)
    assert not legacy.exists() and not cache.exists()
    key = cache.with_suffix(".key").read_bytes()
    assert len(key) == 32
    legacy.write_bytes(b"rollback")
    legacy.chmod(0o600)
    assert module.RawSearch(["keyword"], cache).query == search.query
    assert not legacy.exists() and not cache.exists()
    assert cache.with_suffix(".key").read_bytes() == key
    legacy.symlink_to(path)
    fallback = module.RawSearch(["keyword"], cache)
    assert fallback.cache is None and fallback.in_file(path, set())
    assert legacy.is_symlink()


def test_failed_key_creation_retries_without_cleanup(tmp_path, monkeypatch, capsys):
    import_report_module()
    from topic_time import raw_search as module

    legacy = tmp_path / "search-misses.bin"
    cache = tmp_path / "search-misses.v2"
    legacy.write_bytes(b"legacy")
    legacy.chmod(0o600)

    def interrupted(size):
        raise OSError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(module.os, "urandom", interrupted)
        assert module.RawSearch(["keyword"], cache).cache is None
    assert "cache unavailable" in capsys.readouterr().err
    assert not cache.with_suffix(".key").exists()
    assert not legacy.exists() and not cache.exists()
    assert module.RawSearch(["keyword"], cache).cache == cache
    assert len(cache.with_suffix(".key").read_bytes()) == 32
