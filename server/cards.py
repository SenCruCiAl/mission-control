"""Building a project's card (docs/api.md §7) and pushing it to every open browser."""
import asyncio
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from server import db, hooks, status_md
from server.state import _rel, state
from server.tokens.reader import context_used, read_usage_from

EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
PUSH_GAP = 0.25  # seconds between card pushes for one project
_SAFE_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")
_agent_cache: dict = {}  # transcript path -> ((mtime, size), tokens)
_ctx_cache: dict = {}  # transcript path -> ((mtime, size), pct): avoid re-reading big transcripts on every hook


def _editing(sid: str, project_path: str) -> list[str]:
    rows = state["conn"].execute(
        "SELECT file_path FROM events WHERE session_id=? AND event='PreToolUse' AND file_path IS NOT NULL "
        "AND tool_name IN (?,?,?,?) AND id > COALESCE((SELECT MAX(id) FROM events WHERE session_id=? "
        "AND event='UserPromptSubmit'), 0) ORDER BY id", (sid, *EDIT_TOOLS, sid)).fetchall()
    return list(dict.fromkeys(_rel(r["file_path"], project_path) for r in rows))


def _turn(sid: str, live: bool, transcript_path: str | None = None) -> dict:
    """The session's current turn: the task, the main agent's latest action, and every subagent it started."""
    conn = state["conn"]
    start = conn.execute("SELECT id, message FROM events WHERE session_id=? AND event='UserPromptSubmit' "
                         "ORDER BY id DESC LIMIT 1", (sid,)).fetchone()
    now, pending, agents = None, [], {}
    for r in conn.execute("SELECT * FROM events WHERE session_id=? AND id >= ? ORDER BY id",
                          (sid, start["id"] if start else 0)):
        ev, aid = r["event"], r["agent_id"]
        if ev == "PreToolUse" and not aid:
            now = {"text": r["message"], "at": r["ts"]}
            if r["tool_name"] in ("Agent", "Task"):
                pending.append(r["message"])  # "Explore: find the router" -> matched to the next SubagentStart
        elif ev == "SubagentStart" and aid:
            job = next((m for m in pending if m and m.split(":")[0] == r["agent_type"]), pending[0] if pending else None)
            if job in pending:
                pending.remove(job)
            agents[aid] = {"agent_id": aid, "agent_type": r["agent_type"] or "agent",
                           "job": job.split(":", 1)[1].strip() if job and ":" in job else job,
                           "state": "running", "doing": None, "tokens": 0}
        elif ev == "PreToolUse" and aid in agents:
            agents[aid]["doing"] = r["message"]
        elif ev == "SubagentStop" and aid in agents:
            agents[aid]["state"] = "done"
    for a in agents.values():
        if not live:
            a["state"] = "done"
        a["tokens"] = _agent_tokens(sid, a["agent_id"], transcript_path)
    return {"task": start["message"] if start else None, "now": now if live else None, "subagents": list(agents.values())}


def _agent_tokens(sid: str, aid: str, transcript_path: str | None = None) -> int:
    """Tokens a subagent has used so far, from its own transcript <session>/subagents/agent-<id>.jsonl."""
    if not (_SAFE_ID.fullmatch(sid) and _SAFE_ID.fullmatch(aid)):  # ids go into a path / glob pattern
        return 0
    total = 0
    # <claude_dir>/<project>/<sid>.jsonl -> <claude_dir>/<project>/<sid>/subagents/agent-<aid>.jsonl;
    # glob every project folder only when the session's transcript path is unknown
    files = ([Path(transcript_path).with_suffix("") / "subagents" / f"agent-{aid}.jsonl"] if transcript_path
             else state["claude_dir"].glob(f"*/{sid}/subagents/agent-{aid}.jsonl"))
    for f in files:
        try:
            st = f.stat()
            key = (st.st_mtime_ns, st.st_size)
            hit = _agent_cache.get(str(f))
            if not hit or hit[0] != key:
                rows = read_usage_from(f, 0)[0]
                hit = _agent_cache[str(f)] = (key, sum(r["input"] + r["cache_creation"] + r["output"] for r in rows))
            total += hit[1]
        except OSError:
            continue
    return total


def _last_transcript_session(pid: str) -> str | None:
    """Latest main-session id seen in transcripts: lets projects added later open with one click."""
    r = state["conn"].execute("SELECT session_id FROM token_usage WHERE project_id=? AND is_subagent=0 "
                              "ORDER BY ts DESC LIMIT 1", (pid,)).fetchone()
    return r["session_id"] if r else None


def _context_pct(transcript_path: str | None) -> int | None:
    if not transcript_path:
        return None
    try:
        st = os.stat(transcript_path)
    except OSError:
        return None
    key = (st.st_mtime_ns, st.st_size)
    hit = _ctx_cache.get(transcript_path)
    if not hit or hit[0] != key:
        try:
            c = context_used(Path(transcript_path))
        except Exception:  # a folder, locked or vanished file must not break the card
            c = None
        hit = _ctx_cache[transcript_path] = (key, c["pct"] if c else None)
    return hit[1]


def _tokens_today(pid: str) -> tuple[int, int]:
    since = db.iso(datetime.now(timezone.utc) - timedelta(days=2))
    today = datetime.now().astimezone().date()
    total = cache = 0
    for r in state["conn"].execute(
            "SELECT ts, input, output, cache_read, cache_creation FROM token_usage WHERE project_id=? AND ts>=?",
            (pid, since)):
        if datetime.fromisoformat(r["ts"]).astimezone().date() == today:
            total += (r["input"] or 0) + (r["cache_creation"] or 0) + (r["output"] or 0)
            cache += r["cache_read"] or 0
    return total, cache


def card(p: dict) -> dict:
    sessions = hooks.sessions(p["id"])
    active = [s for s, st in sessions if st != "idle"]
    editing = []
    for s in active:
        editing += [f for f in _editing(s["session_id"], p["path"]) if f not in editing]
    latest = sessions[0][0] if sessions else None
    busy = [s for s, st in sessions if st in ("running", "needs_you")]
    focus = (busy or active or [latest])[0]  # the session whose turn the card describes
    turn = (_turn(focus["session_id"], bool(busy), focus["transcript_path"]) if focus
            else {"task": None, "now": None, "subagents": []})
    sid = latest["session_id"] if latest else _last_transcript_session(p["id"])
    tokens, cache = _tokens_today(p["id"])
    return {
        "id": p["id"], "group": p["group"], "path": p["path"],
        "status": max((st for _, st in sessions), key=hooks.RANK.get, default="idle"),
        "session_id": sid,
        "last_event_at": latest["last_event_at"] if latest else None,
        "waiting_on": next((s["waiting_on"] for s, st in sessions if st == "needs_you"), None),
        "step": status_md.parse(Path(p["path"]) / "STATUS.md"),
        "task": turn["task"], "now": turn["now"],
        "editing": editing, "subagents": turn["subagents"],
        "tokens_today": tokens, "cache_read_today": cache,
        "context_pct": _context_pct(latest["transcript_path"]) if latest else None,
        "resume_command": f"claude --resume {sid}" if sid else "claude",
    }


_pushed_at: dict[str, float] = {}
_push_pending: set[str] = set()
_bg: set = set()  # strong refs so delayed pushes aren't garbage-collected


async def push(p: dict) -> None:
    """Send the project's card to every browser. Nothing to do with no browser open; a card pushed under
    PUSH_GAP ago gets one delayed push instead of a rebuild on every Pre/PostToolUse."""
    if not state["clients"]:
        return
    wait = PUSH_GAP - (time.monotonic() - _pushed_at.get(p["id"], -PUSH_GAP))
    if wait <= 0:
        return await _push_now(p)
    if p["id"] not in _push_pending:
        _push_pending.add(p["id"])
        t = asyncio.create_task(_push_after(p, wait))
        _bg.add(t)
        t.add_done_callback(_bg.discard)


async def _push_after(p: dict, wait: float) -> None:
    await asyncio.sleep(wait)
    await _push_now(p)


async def _push_now(p: dict) -> None:
    _push_pending.discard(p["id"])
    _pushed_at[p["id"]] = time.monotonic()
    msg = {"type": "project", "project": card(p)}
    for ws in list(state["clients"]):
        try:
            await ws.send_json(msg)
        except Exception:
            state["clients"].discard(ws)


async def send_snapshot() -> None:
    """Every card to every browser (after a project is added)."""
    snapshot = {"type": "snapshot", "projects": [card(p) for p in state["projects"]]}
    for ws in list(state["clients"]):
        try:
            await ws.send_json(snapshot)
        except Exception:
            state["clients"].discard(ws)
