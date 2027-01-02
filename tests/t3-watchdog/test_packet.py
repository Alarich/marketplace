"""Tests for t3_watchdog.packet."""

from __future__ import annotations

import watchdog_test_helpers  # noqa: F401
from t3_watchdog import packet


def test_dynamic_fencing_and_truncation():
    text = "line ``` inside ```` end"
    fenced = packet.fence_untrusted(text, max_chars=200)
    assert fenced.startswith("`````text\n")
    assert fenced.endswith("\n`````")
    long_fenced = packet.fence_untrusted("a" * 300, max_chars=120)
    assert "[... truncated ...]" in long_fenced


def test_render_packet_and_prepend_standing(tmp_path):
    (tmp_path / "README.md").write_text("# demo\n", encoding="utf-8")
    action = {
        "incident_id": "inc-123",
        "episode_id": "ep-1",
        "attempt": 1,
        "rule": "runaway_turn",
        "severity": "hard",
        "authorization": "queue_only",
        "project": "example/service",
        "project_path": str(tmp_path),
        "environment_id": "env-1",
        "thread_id": "t-1",
        "target_thread_id": "t-1",
        "is_delegated_child": False,
        "link": "https://app.t3.codes/threads/env-1/t-1",
        "metrics": "active run 50m",
        "title": "Run ```injected```",
        "goal_messages": ["Complete API"],
        "siblings": [
            {
                "thread_id": "t-2",
                "branch": "feat/b",
                "conflicting": True,
                "behind_by": 3,
                "link": "https://app.t3.codes/threads/env-1/t-2",
                "title": "Sibling",
            }
        ],
        "history": [
            {
                "at": "2026-01-01T00:00:00Z",
                "rule": "spinning_wheels",
                "auth": "queue_only",
                "incident_id": "inc-0",
            }
        ],
        "recent_messages": [
            {
                "role": "assistant",
                "created_at": "2026-01-01T01:00:00Z",
                "text": "Still working",
            }
        ],
    }
    fleet = {
        "capacity": {
            "ok": True,
            "nodes": [{"host": "local", "available": 10.2, "slots": 4}],
        },
        "quota": {"providers": {"p1": {"min_remaining_pct": 80.0}}},
    }
    inc = packet.render_packet(action, fleet=fleet)
    assert inc.startswith("WATCHDOG-INCIDENT: inc-123\n")
    assert "````text\nRun ```injected```\n````" in inc
    assert str(tmp_path / "README.md") in inc
    assert "quota[p1]=80% min rem" in inc
    assert "Watchdog Driver Operating Rules" not in inc

    full = packet.prepend_standing_instructions(inc)
    assert full.startswith("WATCHDOG-INCIDENT: inc-123\n")
    assert "Watchdog Driver Operating Rules" in full
    assert "Follow your Standing Driver Operating Rules" not in full
