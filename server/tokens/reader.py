"""Token usage from Claude Code jsonl transcripts (contract §5). Pure functions."""
import json
from pathlib import Path

SMALL, BIG = 200_000, 1_000_000


def _assistant_lines(jsonl_path: Path):
    # errors="replace": a non-UTF-8 byte must not kill the whole file
    with open(jsonl_path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                d = json.loads(line)
            except ValueError:
                continue  # half-written or junk line
            if isinstance(d, dict) and d.get("type") == "assistant" and isinstance(d.get("message"), dict):
                yield d


def _usage(m: dict) -> dict:
    u = m.get("usage") or {}
    return {k: u.get(src) or 0 for k, src in (
        ("input", "input_tokens"), ("output", "output_tokens"),
        ("cache_read", "cache_read_input_tokens"), ("cache_creation", "cache_creation_input_tokens"))}


def read_usage(jsonl_path: Path) -> list[dict]:
    path = Path(jsonl_path)
    is_sub = "subagents" in path.parent.parts
    rows = {}
    for d in _assistant_lines(path):
        m = d["message"]
        if not m.get("id"):
            continue
        # one response spans several lines with the same id; the last one wins
        rows[m["id"]] = {"message_id": m["id"], "session_id": d.get("sessionId"), "cwd": d.get("cwd"),
                         "model": m.get("model"), "ts": d.get("timestamp"), **_usage(m), "is_subagent": is_sub}
    return list(rows.values())


def context_used(jsonl_path: Path) -> dict | None:
    path = Path(jsonl_path)
    if "subagents" in path.parent.parts:
        return None
    last, peak = None, 0
    for d in _assistant_lines(path):
        u = _usage(d["message"])
        last = (u["input"] + u["cache_read"] + u["cache_creation"], d["message"].get("model") or "")
        peak = max(peak, last[0])
    if last is None:
        return None
    used, model = last
    window = BIG if "[1m]" in model or peak > SMALL else SMALL
    return {"used": used, "window": window, "pct": min(100, used * 100 // window)}
