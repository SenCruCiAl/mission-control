from pathlib import Path

from server.tokens.reader import context_used, read_usage

FX = Path(__file__).parent / "fixtures"


def test_dedupe_and_half_written_line():
    rows = read_usage(FX / "main.jsonl")
    assert [r["message_id"] for r in rows] == ["msg_a", "msg_b"]
    assert rows[0] == {"message_id": "msg_a", "session_id": "sess1", "cwd": "/fake/proj", "model": "claude-test",
                       "ts": "2026-12-08T10:00:00Z", "input": 10, "output": 5, "cache_read": 100,
                       "cache_creation": 20, "is_subagent": False}


def test_subagent_flag():
    assert [r["is_subagent"] for r in read_usage(FX / "sess1/subagents/agent-x.jsonl")] == [True]
    assert context_used(FX / "sess1/subagents/agent-x.jsonl") is None


def test_context_pct_uses_last_line():
    assert context_used(FX / "main.jsonl") == {"used": 100_001, "window": 200_000, "pct": 50}


def test_1m_window_by_model_or_peak():
    assert context_used(FX / "model_1m.jsonl") == {"used": 100_000, "window": 1_000_000, "pct": 10}
    assert context_used(FX / "peaked.jsonl") == {"used": 50_000, "window": 1_000_000, "pct": 5}


def test_no_assistant_lines():
    assert read_usage(FX / "no_assistant.jsonl") == []
    assert context_used(FX / "no_assistant.jsonl") is None


def test_empty_and_non_utf8(tmp_path):
    empty = tmp_path / "e.jsonl"
    empty.write_bytes(b"")
    assert read_usage(empty) == [] and context_used(empty) is None
    bad = tmp_path / "b.jsonl"
    bad.write_bytes(b"\xff\xfe garbage\n" + (FX / "main.jsonl").read_bytes())
    assert len(read_usage(bad)) == 2


def test_missing_usage_fields_are_zero(tmp_path):
    p = tmp_path / "m.jsonl"
    p.write_text('{"type":"assistant","message":{"id":"x","usage":{"output_tokens":3}}}\n')
    r = read_usage(p)[0]
    assert (r["input"], r["output"], r["cache_read"], r["cache_creation"]) == (0, 3, 0, 0)
