from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "topic-time"))

from topic_time.adapters import claude, codex, copilot, opencode, pi  # noqa: E402
from topic_time.adapters.model import (  # noqa: E402
    NormalizedSession,
    SessionDescriptor,
    coerce_int,
    fmt_iso,
    parse_ts,
)


def write_jsonl(path, *records):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(record) + "\n" for record in records))
    return path


def test_codex_malformed_originator_preserves_interactive_default():
    assert codex._interactive({"originator": {"unexpected": True}})


def test_codex_cycle_contains_its_descendants():
    threads = {
        ("example", sid): (None, {"id": sid, "parent_thread_id": parent})
        for sid, parent in [
            ("a-child", "b-cycle"),
            ("b-cycle", "c-cycle"),
            ("c-cycle", "b-cycle"),
        ]
    }
    assert {codex._root_thread(threads, "example", sid) for _, sid in threads} == {
        "b-cycle"
    }


def test_opencode_cycle_does_not_index_early_sorting_descendants():
    rows = [("a-child", "b-cycle"), ("b-cycle", "c-cycle"), ("c-cycle", "b-cycle")]
    assert opencode._root_rows(rows) == [("b-cycle", "c-cycle")]


def test_copilot_keeps_session_after_non_object_record(tmp_path):
    path = write_jsonl(
        tmp_path / "events.jsonl",
        [],
        {"type": "session.start", "data": {"sessionId": "example"}},
    )
    warnings = []
    descriptor = copilot._descriptor_from_file("example", "session", path, warnings)
    assert descriptor.sid == "example"
    assert warnings[0].line == 1


def test_pi_reports_unmatched_entries_before_fork_timestamp(tmp_path, capsys):
    folder = (
        tmp_path / "hosts" / "example" / "harnesses" / "pi" / "sessions" / "project"
    )
    timestamp = "2026-02-03T10:00:00Z"
    header = {"type": "session", "id": "parent", "timestamp": timestamp}
    write_jsonl(folder / "parent.jsonl", header)
    write_jsonl(
        folder / "child.jsonl",
        {**header, "id": "child", "parentSession": "/synthetic/project/parent.jsonl"},
        {
            "type": "message",
            "id": "unknown",
            "timestamp": timestamp,
            "message": {"role": "user", "content": "ambiguous"},
        },
    )
    sessions = pi.discover(tmp_path)
    child = next(session for session in sessions if session.sid == "child")
    assert [warning.code for warning in child.warnings] == ["ambiguous_fork_entry"]
    assert child.events
    assert "unmatched fork entry" in capsys.readouterr().err


def test_claude_decision_answer_can_be_in_first_file(tmp_path):
    result = write_jsonl(
        tmp_path / "a.jsonl",
        {
            "type": "user",
            "timestamp": "2026-02-03T10:01:00Z",
            "message": {
                "content": [
                    {"type": "tool_result", "tool_use_id": "question", "content": "yes"}
                ]
            },
        },
    )
    call = write_jsonl(
        tmp_path / "b.jsonl",
        {
            "type": "assistant",
            "timestamp": "2026-02-03T10:00:00Z",
            "message": {
                "content": [
                    {"type": "tool_use", "id": "question", "name": "AskUserQuestion"}
                ]
            },
        },
    )
    descriptor = SessionDescriptor(
        "claude-code", "example", "session", "project", (result, call)
    )
    answer = claude.parse_descriptor(descriptor).events[-1]
    assert (answer.human_input, answer.tool_name) == (True, "AskUserQuestion")


@pytest.mark.parametrize("message", ["", "<command-message>goal</command-message>\n"])
@pytest.mark.parametrize("as_blocks", [False, True])
def test_claude_searches_command_arguments(as_blocks, message):
    prompt = message + (
        "<command-name>/goal</command-name>\n<command-args>Example goal</command-args>"
    )
    content = [{"type": "text", "text": prompt}] if as_blocks else prompt
    record = {"type": "user", "message": {"content": content}}
    assert claude._searchable_texts(record) == [("/goal Example goal", "prompt")]


def test_claude_searches_nested_tool_input():
    block = {
        "type": "tool_use",
        "name": "AskUserQuestion",
        "input": {"questions": [{"question": "Example choice"}]},
    }
    record = {"type": "assistant", "message": {"content": [block]}}
    assert claude._searchable_texts(record) == [
        ("AskUserQuestion\nExample choice", "tool_use")
    ]


@pytest.mark.parametrize("as_blocks", [False, True])
def test_claude_injected_text_is_not_a_prompt(as_blocks):
    def prompts(text, **extra):
        content = [{"type": "text", "text": text}] if as_blocks else text
        record = {"type": "user", "message": {"content": content}, **extra}
        return claude._searchable_texts(record)

    feedback = "Stop hook feedback:\nwidget checks failed"
    assert prompts(feedback) == []
    assert prompts("widget job done", origin={"kind": "task-notification"}) == []
    assert prompts("widget", promptSource="system") == []
    assert prompts("widget skill body", isMeta=True) == []
    assert prompts("<bash-stdout>widget</bash-stdout>") == []
    assert prompts("widget", origin={"kind": "peer"}) == []
    # A person can paste such text, and delegated prompts stay searchable.
    assert prompts(feedback, promptSource="typed") == [(feedback, "prompt")]
    assert prompts(feedback, origin={"kind": "human"}) == [(feedback, "prompt")]
    assert prompts("widget", isSidechain=True) == [("widget", "prompt")]
    assert prompts("widget", entrypoint="sdk-cli") == [("widget", "prompt")]


def test_claude_reminder_block_hides_neither_prompt_nor_tool_result():
    blocks = [
        {"type": "text", "text": "<system-reminder>widget</system-reminder>"},
        {"type": "text", "text": "real prompt"},
        {"type": "tool_result", "tool_use_id": "t", "content": "output"},
    ]
    record = {"type": "user", "message": {"content": blocks}}
    assert claude._searchable_texts(record) == [
        ("output", "tool_result"),
        ("real prompt", "prompt"),
    ]


def test_claude_request_usage_counts_once_across_blocks_and_files(tmp_path):
    def row(second, block, request="req", message="msg"):
        return {
            "type": "assistant",
            "requestId": request,
            "timestamp": f"2026-02-03T10:00:{second:02d}Z",
            "message": {
                "id": message,
                "model": "demo",
                "content": [block],
                "usage": {"input_tokens": 10, "output_tokens": 2},
            },
        }

    text = {"type": "text", "text": "widget"}
    tool = {"type": "tool_use", "id": "t", "name": "Bash", "input": {}}
    first = write_jsonl(
        tmp_path / "a.jsonl",
        row(0, text),
        row(1, tool),
        row(2, text, message="other"),
        row(3, text, request=None),
        row(4, text, request=None),
    )
    second = write_jsonl(tmp_path / "b.jsonl", row(5, text))
    events = claude.parse_descriptor(
        SessionDescriptor("claude-code", "example", "s", "project", (first, second))
    ).events
    assert [event.usage is not None for event in events] == [
        True,
        False,
        True,
        True,
        False,
        False,
    ]
    assert events[1].kind == "assistant_tool" and events[1].model == "demo"


def test_oversized_token_counts_are_ignored(tmp_path):
    huge = 10**400
    assert coerce_int(huge) == coerce_int(str(huge)) == coerce_int(1e300) == 0
    assert coerce_int(2**63 - 1) == 2**63 - 1
    for value in (huge, str(huge), 1e300):
        session = NormalizedSession("pi", "example", "s", "project", ())
        usage = pi._usage(
            {"usage": {"input": value, "output": 3}}, tmp_path / "s.jsonl", 1, session
        )
        assert (usage.input, usage.output) == (0, 3)
        assert [warning.code for warning in session.warnings] == ["malformed_usage"]


@pytest.mark.parametrize("empty", [{}, {"input_tokens": 0, "output_tokens": 0}])
def test_codex_empty_legacy_usage_keeps_the_fallback(tmp_path, empty):
    stamp = "2026-02-03T10:00:00Z"
    path = write_jsonl(
        tmp_path / "thread.jsonl",
        {"type": "session_meta", "timestamp": stamp, "payload": {"id": "t"}},
        {"type": "token_usage_record", "usage": {"input_tokens": 7}},
        {
            "type": "event_msg",
            "timestamp": stamp,
            "payload": {"type": "token_count", "info": {"last_token_usage": empty}},
        },
        {"type": "token_usage_record", "usage": {"output_tokens": 4}},
    )
    usages = [e.usage for e in codex.parse_thread_file(path, []) if e.usage]
    assert [(u.input, u.output) for u in usages] == [(7, 0), (0, 4)]


def test_adapters_link_tool_results_to_their_calls(tmp_path):
    stamp = "2026-02-03T10:00:00Z"
    expected = [((("a", "exec"),), ()), ((), ("a",))]

    def links(events):
        return [
            (event.tool_calls, event.tool_results)
            for event in events
            if event.tool_calls or event.tool_results
        ]

    path = write_jsonl(
        tmp_path / "claude.jsonl",
        {
            "type": "assistant",
            "message": {"content": [{"type": "tool_use", "id": "a", "name": "exec"}]},
        },
        {
            "type": "user",
            "message": {"content": [{"type": "tool_result", "tool_use_id": "a"}]},
        },
    )
    descriptor = SessionDescriptor("claude-code", "h", "s", "project", (path,))
    assert links(claude.parse_descriptor(descriptor).events) == expected

    path = write_jsonl(
        tmp_path / "codex.jsonl",
        {"type": "session_meta", "timestamp": stamp, "payload": {"id": "t"}},
        *(
            {"type": "response_item", "timestamp": stamp, "payload": payload}
            for payload in (
                {"type": "function_call", "name": "exec", "call_id": "a"},
                {"type": "function_call_output", "call_id": "a", "output": "ok"},
            )
        ),
    )
    assert links(codex.parse_thread_file(path, [])) == expected

    path = write_jsonl(
        tmp_path / "copilot.jsonl",
        {"type": "session.start", "data": {}},
        {
            "type": "assistant.message",
            "data": {"toolRequests": [{"name": "exec", "toolCallId": "a"}]},
        },
        {"type": "tool.execution_complete", "data": {"toolCallId": "a"}},
    )
    assert links(copilot.parse_session_file("h", "s", path).events) == expected

    session = NormalizedSession("pi", "example", "s", "project", ())
    messages = [
        {
            "role": "assistant",
            "content": [{"type": "toolCall", "id": "a", "name": "exec"}],
        },
        {"role": "toolResult", "toolCallId": "a", "toolName": "exec"},
    ]
    events = [
        pi._record_to_event({"type": "message", "message": message}, path, 1, session)
        for message in messages
    ]
    assert links(events) == expected

    part = {
        "type": "tool",
        "tool": "exec",
        "callID": "a",
        "state": {"status": "completed", "time": {"start": 1000, "end": 2000}},
    }
    events = opencode._message_events({"role": "assistant"}, [part], 0, path, 1, True)
    assert links(events) == expected


def test_early_timestamp_round_trips():
    raw = "0001-01-01T00:00:00Z"
    assert fmt_iso(parse_ts(raw)) == raw


def test_pi_thinking_is_searchable_but_not_part_of_the_reply(tmp_path):
    from report import _timeline

    stamp = "2026-02-03T10:00:00Z"
    blocks = [
        {"type": "thinking", "thinking": "hidden widget plan"},
        {"type": "text", "text": "short answer"},
    ]
    write_jsonl(
        tmp_path / "hosts/example/harnesses/pi/sessions/project/s.jsonl",
        {"type": "session", "id": "s", "timestamp": stamp},
        {
            "type": "message",
            "id": "m",
            "timestamp": stamp,
            "message": {"role": "assistant", "content": blocks},
        },
    )
    [session] = pi.discover(tmp_path)
    [event] = session.events
    assert "widget" in event.text_surfaces[0].text
    _events, _flags, words = _timeline(session)
    assert words == [2]


def codex_usage(second, total, last, **info):
    usage = {"last_token_usage": {"input_tokens": last}, **info}
    if total is not None:
        usage["total_token_usage"] = {"input_tokens": total}
    return {
        "type": "event_msg",
        "timestamp": f"2026-02-03T10:00:{second:02d}Z",
        "payload": {"type": "token_count", "info": usage},
    }


def test_codex_fork_skips_the_parents_last_usage_repeated_live(tmp_path):
    fork_time = "2026-02-03T10:00:00Z"
    path = write_jsonl(
        tmp_path / "fork.jsonl",
        {
            "type": "session_meta",
            "timestamp": fork_time,
            "payload": {"id": "f", "forked_from_id": "p", "timestamp": fork_time},
        },
        codex_usage(0, 50, 20),
        {
            "type": "event_msg",
            "timestamp": "2026-02-03T10:00:01Z",
            "payload": {
                "type": "task_started",
                "started_at": parse_ts("2026-02-03T10:00:01Z").timestamp(),
            },
        },
        codex_usage(2, 50, 20),
        codex_usage(3, 57, 7),
    )
    usages = [e.usage.input for e in codex.parse_thread_file(path, []) if e.usage]
    assert usages == [7]


def test_codex_equal_usage_without_a_total_counts_per_model(tmp_path):
    path = write_jsonl(
        tmp_path / "thread.jsonl",
        {"type": "session_meta", "payload": {"id": "t"}},
        {"type": "turn_context", "payload": {"model": "model-a"}},
        codex_usage(1, None, 5),
        codex_usage(2, None, 5),
        {"type": "turn_context", "payload": {"model": "model-b"}},
        codex_usage(3, None, 5),
    )
    models = [e.model for e in codex.parse_thread_file(path, []) if e.usage]
    assert models == ["model-a", "model-b"]
