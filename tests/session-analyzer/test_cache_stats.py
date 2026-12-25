import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(Path(__file__).parent), str(ROOT / "session-analyzer/lib")]

import cache_stats as cache  # noqa: E402
from cache_stats import LONG, SHORT  # noqa: E402
from test_session_analyzer_flow import (  # noqa: E402
    config_for,
    run_analyzer,
    write_jsonl,
)

WHERE = ("2026-02-03", "example", "claude-code", "app")
PRICE = cache.Price(short=5e-6, long=8e-6, read=2e-7)


def usage(read, written, lifetime=SHORT):
    kind = "ephemeral_1h_input_tokens" if lifetime == LONG else "ephemeral_5m_input_tokens"  # fmt: skip
    return {
        "input_tokens": 2,
        "cache_read_input_tokens": read,
        "cache_creation_input_tokens": written,
        "cache_creation": {kind: written},
    }


class Agent:
    def __init__(self, log, stream="s", agent=cache.SUBAGENT):
        self.log, self.stream, self.agent, self.number = log, stream, agent, 0

    def ask(self, clock, used, *, model="m", version="1", response=None):
        self.number += 1
        self.log.request(
            response or (self.stream, self.number),
            used,
            stream=self.stream,
            where=WHERE,
            agent=self.agent,
            model=model,
            version=version,
            clock=clock,
        )


def losses(log):
    return [
        (row.reason, row.pause, row.times, row.tokens)
        for row in log.rows([], {}).losses
    ]


@pytest.mark.parametrize(
    "lifetime, pause, second, more, expected",
    [
        (SHORT, 400, usage(20_000, 81_000), {}, [("expired", "short", 1, 80_000)]),
        (SHORT, 4000, usage(20_000, 81_000), {}, [("expired", "long", 1, 80_000)]),
        (SHORT, 60, usage(100_000, 1_000), {}, []),
        (SHORT, 60, usage(98_000, 3_000), {}, []),
        (LONG, 400, usage(100_000, 1_000, LONG), {}, [("kept", "short", 1, 100_000)]),
        (LONG, 60, usage(100_000, 1_000, LONG), {}, []),
        (LONG, 4000, usage(0, 101_000, LONG), {}, [("expired", "long", 1, 100_000)]),
        (SHORT, 60, usage(0, 101_000), {"model": "n"}, [("the model changed", "short", 1, 100_000)]),
        (SHORT, 60, usage(0, 101_000), {"version": "2"}, [("Claude Code was updated", "short", 1, 100_000)]),
        (SHORT, 60, usage(0, 101_000), {}, [("gone before it expired", "short", 1, 100_000)]),
        (SHORT, 400, usage(0, 30_000), {}, []),  # compacted
    ],
)  # fmt: skip
def test_what_counts_as_lost(lifetime, pause, second, more, expected):
    log = cache.CacheLog()
    agent = Agent(log)
    agent.ask(1000, usage(0, 100_000, lifetime))
    agent.ask(1000 + pause, second, **more)
    assert losses(log) == expected


def test_copied_responses_count_once_but_say_what_was_cached():
    log = cache.CacheLog()
    parent, fork = Agent(log, "parent"), Agent(log, "fork")
    parent.ask(1000, usage(0, 100_000), response="shared")
    parent.ask(1000, usage(0, 100_000), response="shared")
    fork.ask(1000, usage(0, 100_000), response="shared")
    fork.ask(1400, usage(0, 101_000))
    rows = log.rows([], {})
    assert [(row.requests, row.written) for row in rows.use] == [(2, 201_000)]
    assert losses(log) == [("expired", "short", 1, 100_000)]


def test_the_other_lifetime_is_priced_from_what_expired_and_what_survived():
    log = cache.CacheLog()
    short, long = Agent(log, "short"), Agent(log, "long", cache.MAIN)
    short.ask(1000, usage(0, 100_000))
    short.ask(1400, usage(0, 100_000))
    long.ask(1000, usage(0, 100_000, LONG))
    long.ask(1400, usage(100_000, 0, LONG))
    found = log.rows([], {})
    table = cache.lifetime_table(found, {"m": PRICE})
    assert [line.split()[-3:] for line in table[1:]] == [
        # 5 minutes: one write of 100k more, instead of reading them.
        ["$0.00", "$0.80", "$0.98"],
        # 1 hour: the second write becomes a read.
        ["$0.48", "$1.00", "$0.82"],
    ]
    assert cache.lifetime_table(found, {})[1].split()[-1] == "?"


@pytest.mark.parametrize(
    "text", ["", "[]", '{"models": []}', '{"models": {"m": 1, "n": {}}}']
)
def test_a_bad_price_list_gives_no_prices(tmp_path, text):
    path = tmp_path / "prices.json"
    assert cache.load_prices(path) == {}
    path.write_text(text, encoding="utf-8")
    assert cache.load_prices(path) == {}


def test_cache_report_from_an_archive(tmp_path):
    archive, data = tmp_path / "archive", tmp_path / "data"
    project = archive / "hosts/example/projects/-home-user-app"
    session = "11111111-1111-4111-8111-111111111111"

    def reply(number, clock, used, *blocks):
        return {
            "type": "assistant", "uuid": f"u{number}", "sessionId": session,
            "requestId": f"r{number}", "timestamp": f"2026-02-03T12:{clock}Z",
            "cwd": "/home/user/app", "version": "1",
            "message": {"id": f"m{number}", "model": "claude-example", "usage": used, "content": list(blocks)},
        }  # fmt: skip

    call = {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "slowtool --token PRIVATE_ARG"}}  # fmt: skip
    done = {
        "type": "user", "uuid": "u9", "sessionId": session,
        "timestamp": "2026-02-03T12:09:55Z",
        "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "PRIVATE_OUT"}]},
    }  # fmt: skip
    write_jsonl(
        project / session / "subagents/agent-a1.jsonl",
        [
            reply(1, "00:00", usage(0, 100_000), call),
            done,
            reply(2, "10:00", usage(0, 101_000)),
        ],
    )
    write_jsonl(
        project / f"{session}.jsonl", [reply(3, "00:00", usage(0, 50_000, LONG))]
    )
    config = config_for(tmp_path, archive, data)
    run_analyzer(config, "sync")
    window = ("--days", "1", "--end-date", "2026-02-03")
    text = run_analyzer(config, "cache", *window).stdout
    assert "The cache was lost 1 times. 0.1M tokens were sent again, 40%" in text
    for heading in ("By agent and cache", "Why it was lost", "What ran while it expired", "Where"):  # fmt: skip
        assert f"\n{heading}\n" in text
    assert "slowtool" in text and "5 minutes" in text and "1 hour" in text
    other = run_analyzer(config, "cache", *window, "--folder", "other").stdout
    assert "No Claude Code requests in this window." in other
    assert "Claude Code cache:" in run_analyzer(config, "report", *window).stdout
    with sqlite3.connect(data / "sessions.db") as conn:
        dump = "\n".join(conn.iterdump())
        conn.execute("DELETE FROM meta WHERE key='cache_indexed'")
    conn.close()
    for private in ("PRIVATE_ARG", "PRIVATE_OUT", "/home/user"):
        assert private not in dump
    old = run_analyzer(config, "cache", *window, check=False)
    assert old.returncode == 2 and "sync" in old.stderr
