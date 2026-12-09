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


def test_context_window_setting(tmp_path, monkeypatch):
    import json
    f = tmp_path / "s.jsonl"
    f.write_text(json.dumps({"type": "assistant", "message": {"id": "m", "model": "claude-opus-5-5", "usage": {
        "input_tokens": 50_000, "cache_read_input_tokens": 100_000, "output_tokens": 10}}}) + "\n")
    assert context_used(f)["pct"] == 75  # unset: the 200k guess
    monkeypatch.setenv("MC_CONTEXT_WINDOW", "1000000")
    assert context_used(f) == {"used": 150_000, "window": 1_000_000, "pct": 15}
    monkeypatch.setenv("MC_CONTEXT_WINDOW", "not a number")
    assert context_used(f)["window"] == 200_000


def test_zero_top_level_usage_falls_back_to_iterations(tmp_path):
    import json
    zeros = {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
    its = [{"input_tokens": 2, "output_tokens": 100, "cache_read_input_tokens": 50_000, "cache_creation_input_tokens": 400},
           {"input_tokens": 3, "output_tokens": 200, "cache_read_input_tokens": 60_000, "cache_creation_input_tokens": 500}]
    f = tmp_path / "s.jsonl"
    f.write_text(json.dumps({"type": "assistant", "sessionId": "s", "cwd": "/p", "timestamp": "2026-12-09T10:00:00Z",
                             "message": {"id": "m1", "model": "claude-x", "usage": {**zeros, "iterations": its}}}) + "\n")
    r = read_usage(f)[0]
    assert (r["input"], r["output"], r["cache_read"], r["cache_creation"]) == (5, 300, 110_000, 900)  # summed
    assert context_used(f)["used"] == 3 + 60_000 + 500  # what's in the window now: the last iteration only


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


def test_incremental_read_and_bad_usage_types(tmp_path):
    import json
    from server.tokens.reader import read_usage_from
    p = tmp_path / "s.jsonl"
    line = lambda mid, u: json.dumps({"type": "assistant", "sessionId": "s", "cwd": "c", "timestamp": "t",
                                      "message": {"id": mid, "usage": u}}) + "\n"
    p.write_text(line("a", {"input_tokens": 5}) + line("b", "oops")[:-10])  # second line half-written
    rows, off = read_usage_from(p, 0)
    assert [r["message_id"] for r in rows] == ["a"]
    p.write_text(line("a", {"input_tokens": 5}) + line("b", {"input_tokens": "7", "output_tokens": 3}))
    rows, off2 = read_usage_from(p, off)
    assert [(r["message_id"], r["input"], r["output"]) for r in rows] == [("b", 0, 3)] and off2 == p.stat().st_size
