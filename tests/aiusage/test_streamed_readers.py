import json
import runpy
from pathlib import Path

AIUSAGE = Path(__file__).resolve().parents[2] / "aiusage" / "bin" / "aiusage"
TIMESTAMP = "2026-03-04T12:00:00Z"


def write_session(path, *records):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(
        b"\n".join(
            record if isinstance(record, bytes) else json.dumps(record).encode()
            for record in records
        )
        + b"\n"
    )


def test_streamed_readers_keep_usage_after_invalid_utf8(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("TZ", "UTC")
    cli = runpy.run_path(str(AIUSAGE))
    malformed = b'{"detail":"\xff"}'
    write_session(
        tmp_path / ".codex/sessions/2026/03/04/session.jsonl",
        malformed,
        {
            "timestamp": TIMESTAMP,
            "type": "event_msg",
            "payload": {
                "type": "token_count",
                "info": {
                    "model": "codex-test",
                    "last_token_usage": {"input_tokens": 11, "output_tokens": 3},
                },
            },
        },
    )
    write_session(
        tmp_path / ".pi/agent/sessions/project/session.jsonl",
        malformed,
        *(
            {
                "timestamp": TIMESTAMP,
                "type": "message",
                "message": {
                    "role": "assistant",
                    "provider": transport,
                    "model": model,
                    "usage": {"input": tokens, "output": 3},
                },
            }
            for transport, model, tokens in (
                ("openai", "pi-test", 13),
                ("openai-codex", "pi-codex-test", 17),
            )
        ),
    )

    host = cli["HostCfg"](name="test")
    for reader, tokens in (("codex", 11), ("pi", 13), ("pi-codex", 17)):
        result = cli["run_local_reader"](
            host, cli["READERS"][reader], "20260304", "20260304"
        )
        assert result["exit_code"] == 0, (reader, result)
        rows, shapes, warnings, _, gaps, _ = cli["parse_reader_envelope"](
            result["stdout"]
        )
        assert gaps == 0
        (row,) = rows
        assert row["model"] == f"{reader}-test"
        assert row["provider"] == "openai"
        assert (row["input_tokens"], row["output_tokens"], row["messages"]) == (
            tokens,
            3,
            1,
        )
        (shape,) = shapes
        assert shape["assistant_turns"] == 1
        assert any("unparseable=1" in warning for warning in warnings), (
            reader,
            warnings,
        )
