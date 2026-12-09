import asyncio
import json
import logging
import os
import re
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from starlette.background import BackgroundTask
from fastapi.staticfiles import StaticFiles

import importlib.util

from server import db, extra, status_md, watcher
from server.tokens.reader import context_used, read_usage_from

log = logging.getLogger("mission-control")
ROOT = Path(__file__).resolve().parents[1]
# kit/add-project.py has a dash in its name, so load it by path; one implementation for the CLI and the UI
_spec = importlib.util.spec_from_file_location("add_project", ROOT / "kit" / "add-project.py")
kit = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(kit)
EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
RUNNING = {"UserPromptSubmit", "PreToolUse", "PostToolUse", "SubagentStart", "SubagentStop"}
IDLE = {"SessionStart", "Stop", "SessionEnd"}
NEEDS_YOU_TYPES = {"permission_prompt", "elicitation_dialog"}  # Notification types that wait on the user
RANK = {"idle": 0, "opened": 1, "running": 2, "needs_you": 3}
IDLE_AFTER = timedelta(minutes=30)
TICK_SECONDS = 5
DEAD_GRACE_SECONDS = 10  # a session this fresh may not have written its ~/.claude/sessions file yet
LIVE_TTL_SECONDS = 2
PUSH_GAP = 0.25  # seconds between card pushes for one project
BACKFILL_DAYS = 30
# browsers send Origin; a page on any other site must not read the dashboard (non-browser clients send none)
ALLOWED_ORIGINS = {f"http://{h}:{port}" for h in ("127.0.0.1", "localhost") for port in (4820, 5173)}

state: dict = {}
_ctx_cache: dict = {}  # transcript path -> ((mtime, size), pct): avoid re-reading big transcripts on every hook


def _norm(p: str) -> str:
    return p.replace("\\", "/").rstrip("/")


def match_project(cwd) -> dict | None:
    """Project whose path equals cwd or contains it (case-insensitive, \\ == /). Deepest wins."""
    if not isinstance(cwd, str) or not cwd:
        return None
    c = _norm(cwd).lower()
    hits = [p for p in state["projects"] if c == _norm(p["path"]).lower() or c.startswith(_norm(p["path"]).lower() + "/")]
    return max(hits, key=lambda p: len(_norm(p["path"])), default=None)


def _rel(file_path: str, project_path: str) -> str:
    f, p = file_path.replace("\\", "/"), _norm(project_path)
    return f[len(p) + 1:] if f.lower().startswith(p.lower() + "/") else f


def _live() -> set[str] | None:
    """Session ids with a running Claude process (None = can't tell), re-read at most every 2 s."""
    at, ids = state.get("live_cache", (0.0, None))
    if time.monotonic() - at > LIVE_TTL_SECONDS:
        ids = extra.live_session_ids(state["sessions_dir"])
        state["live_cache"] = (time.monotonic(), ids)
    return ids


def _session_status(s, now, live) -> str:
    """idle: no Claude process has this chat open. opened: open, nothing in progress. running / needs_you:
    open and mid-turn. Without process info, fall back to hook events plus the 30-minute rule."""
    stale = datetime.fromisoformat(s["last_event_at"]) < now - IDLE_AFTER  # e.g. an Esc interrupt sends no Stop
    if live is None:
        return "idle" if stale else s["status"]
    fresh = datetime.fromisoformat(s["last_event_at"]) > now - timedelta(seconds=DEAD_GRACE_SECONDS)
    if s["session_id"] not in live and not fresh:
        return "idle"
    if s["status"] in ("running", "needs_you") and not stale:
        return s["status"]
    return "opened" if s["session_id"] in live else s["status"]


def _sessions(pid: str):
    now, live = datetime.now(timezone.utc), _live()
    rows = state["conn"].execute(  # older sessions are idle anyway; the cap keeps cards cheap
        "SELECT * FROM sessions WHERE project_id=? ORDER BY last_event_at DESC, rowid DESC LIMIT 20", (pid,)).fetchall()
    return [(s, _session_status(s, now, live)) for s in rows]


def project_status(pid: str) -> str:
    return max((st for _, st in _sessions(pid)), key=RANK.get, default="idle")


def _editing(sid: str, project_path: str) -> list[str]:
    rows = state["conn"].execute(
        "SELECT file_path FROM events WHERE session_id=? AND event='PreToolUse' AND file_path IS NOT NULL "
        "AND tool_name IN (?,?,?,?) AND id > COALESCE((SELECT MAX(id) FROM events WHERE session_id=? "
        "AND event='UserPromptSubmit'), 0) ORDER BY id", (sid, *EDIT_TOOLS, sid)).fetchall()
    return list(dict.fromkeys(_rel(r["file_path"], project_path) for r in rows))


def _event_text(ev: str, body: dict, ti: dict, root: str) -> str | None:
    """What the event says, in one line: the permission request, the prompt, or the tool call."""
    if ev == "Notification":
        return _s(body.get("message"))
    if ev == "UserPromptSubmit":
        prompt = (_s(body.get("prompt")) or "").strip()
        return prompt.splitlines()[0][:160] if prompt else None
    if ev == "PreToolUse":
        return extra.summarize(_s(body.get("tool_name")), ti, root)
    return None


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


_SAFE_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")
_agent_cache: dict = {}  # transcript path -> ((mtime, size), tokens)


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
    sessions = _sessions(p["id"])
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
        "status": max((st for _, st in sessions), key=RANK.get, default="idle"),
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


def _s(v):
    return v if isinstance(v, str) else None


def _transcript(v) -> str | None:
    """Only trust transcript paths inside the Claude projects dir (blocks UNC/arbitrary paths)."""
    v, root = _s(v), _norm(str(state["claude_dir"])).lower() + "/"
    return v if v and _norm(v).lower().startswith(root) and ".." not in v else None


async def handle_hook(body) -> None:
    if not isinstance(body, dict):
        return
    ev, sid = _s(body.get("hook_event_name")), _s(body.get("session_id"))
    p = match_project(body.get("cwd"))
    if not ev or not sid or not p:
        return
    conn, ts = state["conn"], db.now_iso()
    ti = body.get("tool_input")
    ti = ti if isinstance(ti, dict) else {}
    conn.execute(
        "INSERT INTO events (session_id, project_id, event, tool_name, file_path, agent_id, agent_type, message, ts) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (sid, p["id"], ev, _s(body.get("tool_name")), _s(ti.get("file_path")) or _s(ti.get("notebook_path")),
         _s(body.get("agent_id")), _s(body.get("agent_type")), _event_text(ev, body, ti, p["path"]), ts))
    row = conn.execute("SELECT status, waiting_on FROM sessions WHERE session_id=?", (sid,)).fetchone()
    keep = (row["status"], row["waiting_on"]) if row else ("idle", None)
    if ev == "Notification":
        # Claude also notifies when a finished chat sits idle (idle_prompt) or after a login (auth_success);
        # only a permission/question prompt, or any notification that arrives mid-turn, means "needs you"
        kind = _s(body.get("notification_type"))
        asks = kind in NEEDS_YOU_TYPES if kind else bool(row and row["status"] in ("running", "needs_you"))
        status, waiting = ("needs_you", _s(body.get("message"))) if asks else keep
    elif ev in RUNNING or ev in IDLE:
        status, waiting = ("running" if ev in RUNNING else "idle"), None
    else:  # unknown event: keep the session's status
        status, waiting = keep
    conn.execute(
        "INSERT INTO sessions (session_id, project_id, status, waiting_on, transcript_path, started_at, last_event_at) "
        "VALUES (?,?,?,?,?,?,?) ON CONFLICT(session_id) DO UPDATE SET project_id=excluded.project_id, "
        "status=excluded.status, waiting_on=excluded.waiting_on, last_event_at=excluded.last_event_at, "
        "transcript_path=COALESCE(excluded.transcript_path, sessions.transcript_path)",
        (sid, p["id"], status, waiting, _transcript(body.get("transcript_path")), ts, ts))
    conn.commit()
    await push(p)


def ingest_usage(rows: list[dict]) -> set[str]:
    """Insert token rows (dedupe on message_id). Returns ids of projects that got new rows."""
    conn, changed = state["conn"], set()
    for r in rows:
        p = match_project(r.get("cwd"))
        if not p or not _s(r.get("message_id")) or not _s(r.get("session_id")):
            continue
        try:
            datetime.fromisoformat(r["ts"])
        except (KeyError, TypeError, ValueError):
            continue
        cur = conn.execute(
            "INSERT OR REPLACE INTO token_usage VALUES (?,?,?,?,?,?,?,?,?,?)",  # last line of a response wins
            (r["message_id"], r["session_id"], p["id"], r.get("model"), r["ts"], r.get("input"), r.get("output"),
             r.get("cache_read"), r.get("cache_creation"), int(bool(r.get("is_subagent")))))
        if cur.rowcount:
            changed.add(p["id"])
    conn.commit()
    return changed


async def handle_path(path: Path) -> None:
    if path.name == "STATUS.md":
        p = next((p for p in state["projects"] if _norm(p["path"]).lower() == _norm(str(path.parent)).lower()), None)
        if p:
            await push(p)
        return
    key = str(path)
    rows, end = await asyncio.to_thread(read_usage_from, path, state["offsets"].get(key, 0))  # off-loop read
    changed = ingest_usage(rows)
    state["offsets"][key] = end  # only after a successful insert, so a DB error retries these lines
    for pid in changed:
        await push(state["by_id"][pid])


async def _consume() -> None:
    q = state["queue"]
    while True:
        paths = {await q.get()}
        await asyncio.sleep(0.3)  # a transcript gets many writes per response: coalesce them
        while not q.empty():
            paths.add(q.get_nowait())
        for path in paths:
            try:
                await handle_path(Path(path))
            except Exception:
                log.exception("failed to process %s", path)


def reap_closed_sessions() -> None:
    """A terminal closed mid-turn never sends Stop: mark running/needs_you sessions idle once their Claude
    process is gone. The grace period avoids racing a session that has just started."""
    live = extra.live_session_ids(state["sessions_dir"])
    if live is None:
        return
    cutoff = db.iso(datetime.now(timezone.utc) - timedelta(seconds=DEAD_GRACE_SECONDS))
    conn = state["conn"]
    for r in conn.execute("SELECT session_id FROM sessions WHERE status != 'idle' AND last_event_at < ?",
                          (cutoff,)).fetchall():
        if r["session_id"] not in live:
            conn.execute("UPDATE sessions SET status='idle', waiting_on=NULL WHERE session_id=?", (r["session_id"],))
    conn.commit()


async def tick(last: dict) -> list[str]:
    """Re-apply the idle rules (closed process, 30 minutes of silence); push cards whose status changed."""
    changed = []
    db.prune(state["conn"])
    state.pop("live_cache", None)  # the tick always sees the current processes
    reap_closed_sessions()
    for p in state["projects"]:
        st = project_status(p["id"])
        if last.get(p["id"]) != st:
            last[p["id"]] = st
            changed.append(p["id"])
            await push(p)
    return changed


async def _ticker() -> None:
    last = {p["id"]: project_status(p["id"]) for p in state["projects"]}
    while True:
        await asyncio.sleep(TICK_SECONDS)
        try:
            await tick(last)
        except Exception:
            log.exception("tick failed")


@asynccontextmanager
async def lifespan(app: FastAPI):
    state.pop("live_cache", None)
    projects_file = Path(os.environ.get("MC_PROJECTS", ROOT / "projects.json"))
    raw = json.loads(projects_file.read_text(encoding="utf-8")) if projects_file.exists() else []
    projects = [p for p in raw if _valid(p)]
    db_path = os.environ.get("MC_DB", str(ROOT / "mission-control.db"))
    claude_dir = Path(os.environ.get("MC_CLAUDE_DIR", Path.home() / ".claude" / "projects"))
    state.update(conn=db.connect(db_path, projects), projects=projects, by_id={p["id"]: p for p in projects},
                 clients=set(), queue=asyncio.Queue(), db_path=db_path,
                 claude_dir=claude_dir, offsets={}, projects_file=projects_file,
                 sessions_dir=Path(os.environ.get("MC_SESSIONS_DIR", Path.home() / ".claude" / "sessions")))
    _backfill()
    obs = state["obs"] = watcher.start(asyncio.get_running_loop(), state["queue"], [p["path"] for p in projects], claude_dir)
    tasks = [asyncio.create_task(_consume()), asyncio.create_task(_ticker())]
    try:
        yield
    finally:
        for t in tasks:
            t.cancel()
        obs.stop()
        obs.join()
        state["conn"].close()
        _ctx_cache.clear()


def _backfill() -> None:
    """Queue transcripts from the last 30 days. Token rows outlive transcripts; replaces are idempotent."""
    since = (datetime.now() - timedelta(days=BACKFILL_DAYS)).timestamp()
    if state["claude_dir"].is_dir():
        for f in state["claude_dir"].rglob("*.jsonl"):
            if f.stat().st_mtime >= since:
                state["queue"].put_nowait(str(f))


async def _register(entry: dict) -> None:
    """Make a newly added project live without a restart."""
    state["projects"] = [p for p in state["projects"] if p["id"] != entry["id"]] + [entry]
    state["by_id"][entry["id"]] = entry
    conn = state["conn"]
    conn.execute("DELETE FROM projects WHERE id=? OR path=?", (entry["id"], entry["path"]))
    conn.execute("INSERT INTO projects (id, path, grp) VALUES (?,?,?)", (entry["id"], entry["path"], entry["group"]))
    conn.commit()
    watcher.watch(state["obs"], entry["path"])
    state["offsets"].clear()  # rows skipped before (no matching project) must be read again
    _backfill()
    snapshot = {"type": "snapshot", "projects": [card(p) for p in state["projects"]]}
    for ws in list(state["clients"]):
        try:
            await ws.send_json(snapshot)
        except Exception:
            state["clients"].discard(ws)


def _guard(request: Request) -> None:
    """State-changing requests: JSON only (forces a CORS preflight cross-site) and from our own page."""
    origin = request.headers.get("origin")
    if origin is not None and origin not in ALLOWED_ORIGINS:
        raise HTTPException(403, "forbidden origin")
    if not request.headers.get("content-type", "").startswith("application/json"):
        raise HTTPException(415, "send application/json")


def _valid(p) -> bool:
    ok = (isinstance(p, dict) and isinstance(p.get("id"), str) and isinstance(p.get("path"), str)
          and p.get("group") in ("personal", "professional"))
    if not ok:
        log.warning("projects.json: skipping invalid entry %r", p)
    return ok


app = FastAPI(lifespan=lifespan)
# DNS-rebinding guard: only answer requests addressed to this machine ("testserver" = FastAPI TestClient)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])


@app.post("/hook")
async def hook(request: Request):
    # curl sends application/json; a cross-site browser form/text POST can't without a CORS preflight
    if not request.headers.get("content-type", "").startswith("application/json"):
        return Response(status_code=204)
    try:
        body = await request.json()
    except Exception:  # garbage body: still 204
        return Response(status_code=204)
    # respond first, process after: Claude's curl never waits on DB writes or WebSocket pushes
    return Response(status_code=204, background=BackgroundTask(_safe_hook, body))


async def _safe_hook(body) -> None:
    try:
        await handle_hook(body)
    except Exception:
        log.exception("hook failed")


@app.get("/api/projects")
async def projects():
    return [card(p) for p in state["projects"]]


@app.get("/api/projects/{pid}")
async def project(pid: str):
    if pid not in state["by_id"]:
        raise HTTPException(404, "unknown project")
    return card(state["by_id"][pid])


@app.post("/api/projects")
async def add_project(request: Request):
    _guard(request)
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(400, "bad json")
    if not isinstance(body, dict) or not isinstance(body.get("path"), str):
        raise HTTPException(400, "path required")
    try:
        entry = await asyncio.to_thread(kit.add_project, body["path"], body.get("group"), state["projects_file"],
                                        bool(body.get("setup", False)))  # never write into a project unless asked
    except ValueError as e:
        raise HTTPException(400, str(e))
    await _register(entry)
    return card(entry)


@app.post("/api/projects/{pid}/open")
async def open_project(pid: str, request: Request):
    _guard(request)
    if pid not in state["by_id"]:
        raise HTTPException(404, "unknown project")
    path = state["by_id"][pid]["path"]
    try:
        body = await request.json()
    except ValueError:
        body = None
    sid = body.get("session_id") if isinstance(body, dict) else None
    if sid is not None:  # a chat picked from the list: must be one of this project's transcripts
        if not isinstance(sid, str) or not extra.UUID.fullmatch(sid) \
                or not (extra.transcript_dir(state["claude_dir"], path) / f"{sid}.jsonl").is_file():
            raise HTTPException(404, "unknown chat")
    else:
        sid = card(state["by_id"][pid])["session_id"]  # hook session, else latest transcript, else None = new chat
    try:
        extra.open_session(path, sid)
    except (ValueError, RuntimeError, OSError) as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@app.get("/api/projects/{pid}/chats")
async def project_chats(pid: str):
    if pid not in state["by_id"]:
        raise HTTPException(404, "unknown project")
    live = extra.live_session_ids(state["sessions_dir"])
    return await asyncio.to_thread(extra.chats, state["claude_dir"], state["by_id"][pid]["path"], live)


@app.get("/api/discover")
async def discover():
    return await asyncio.to_thread(extra.discover, state["claude_dir"], match_project)


@app.get("/api/tokens")
async def tokens(days: int = 14):
    return extra.tokens_by_day(state["conn"], max(1, min(days, 90)))


@app.get("/api/events")
async def events(limit: int = 200, project: str | None = None):
    return extra.events(state["conn"], max(1, min(limit, 1000)), project)


@app.get("/api/health")
async def health():
    return {"ok": True, "projects": len(state["projects"]), "db": Path(state["db_path"]).name}


@app.websocket("/ws")
async def ws(websocket: WebSocket):
    origin = websocket.headers.get("origin")
    if origin is not None and origin not in ALLOWED_ORIGINS:
        await websocket.close(code=1008)
        return
    await websocket.accept()
    snapshot = {"type": "snapshot", "projects": [card(p) for p in state["projects"]]}
    state["clients"].add(websocket)
    try:
        await websocket.send_json(snapshot)
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        state["clients"].discard(websocket)


if (ROOT / "web" / "dist").is_dir():
    app.mount("/", StaticFiles(directory=ROOT / "web" / "dist", html=True), name="web")
