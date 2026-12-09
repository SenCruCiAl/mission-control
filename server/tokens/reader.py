"""Token usage from Claude Code jsonl transcripts (contract §5). Pure functions."""
import json
import os
from pathlib import Path

SMALL, BIG = 200_000, 1_000_000
TAIL_BYTES = 1 << 20  # context % only needs the last messages; transcripts reach 40+ MB


def _assistant_lines(data: bytes):
    # errors="replace": a non-UTF-8 byte must not kill the whole file
    for line in data.decode("utf-8", errors="replace").splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue  # half-written or junk line
        if isinstance(d, dict) and d.get("type") == "assistant" and isinstance(d.get("message"), dict):
            yield d


def _int(v) -> int:
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0


def _env_int(name: str) -> int:
    """A positive integer setting, read at call time; 0 when unset or not a number."""
    v = os.environ.get(name, "").strip().replace("_", "")
    return int(v) if v.isdigit() else 0


FIELDS = (("input", "input_tokens"), ("output", "output_tokens"),
          ("cache_read", "cache_read_input_tokens"), ("cache_creation", "cache_creation_input_tokens"))


def _iterations(m: dict) -> tuple[dict, list[dict]]:
    u = m.get("usage")
    u = u if isinstance(u, dict) else {}
    its = u.get("iterations")
    return u, [it for it in its if isinstance(it, dict)] if isinstance(its, list) else []


def _usage(m: dict) -> dict:
    """Token counts of one response. Some responses log zeros at the top level and the real numbers only
    per entry of usage.iterations; those are summed instead."""
    u, its = _iterations(m)
    out = {k: _int(u.get(src)) for k, src in FIELDS}
    if not any(out.values()):
        for it in its:
            for k, src in FIELDS:
                out[k] += _int(it.get(src))
    return out


def _in_window(m: dict) -> int:
    """Tokens in the context window after this response: its input side, or the last iteration's when the
    top level is all zeros (summing iterations would count the same context several times)."""
    u, its = _iterations(m)
    src = u if any(_int(u.get(f)) for _, f in FIELDS) or not its else its[-1]
    return sum(_int(src.get(f)) for f in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))


def read_usage(jsonl_path: Path) -> list[dict]:
    path = Path(jsonl_path)
    return _rows(path, path.read_bytes())


def read_usage_from(jsonl_path: Path, offset: int = 0) -> tuple[list[dict], int]:
    """Incremental read: rows from complete lines after `offset`, and the offset to resume from."""
    path = Path(jsonl_path)
    with open(path, "rb") as f:
        f.seek(offset)
        data = f.read()
    end = data.rfind(b"\n") + 1  # a line still being written is read next time
    return _rows(path, data[:end]), offset + end


def _rows(path: Path, data: bytes) -> list[dict]:
    is_sub = "subagents" in path.parent.parts
    rows = {}
    for d in _assistant_lines(data):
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
    with open(path, "rb") as f:
        f.seek(max(0, f.seek(0, 2) - TAIL_BYTES))
        data = f.read()
    last, peak = None, 0  # shortcut: peak only sees the tail, enough to detect a 1M window in practice
    for d in _assistant_lines(data):
        last = (_in_window(d["message"]), d["message"].get("model") or "")
        peak = max(peak, last[0])
    if last is None:
        return None
    used, model = last
    # transcripts log the plain model id, so the window can't be read from them; MC_CONTEXT_WINDOW overrides the guess
    window = _env_int("MC_CONTEXT_WINDOW") or (BIG if "[1m]" in model or peak > SMALL else SMALL)
    return {"used": used, "window": window, "pct": min(100, used * 100 // window)}
