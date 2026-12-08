import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles

from server import db, status_md, watcher
from server.tokens.reader import context_used, read_usage

log = logging.getLogger("mission-control")
ROOT = Path(__file__).resolve().parents[1]
EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
RUNNING = {"UserPromptSubmit", "PreToolUse", "PostToolUse", "SubagentStart", "SubagentStop"}
IDLE = {"SessionStart", "Stop", "SessionEnd"}
RANK = {"idle": 0, "running": 1, "needs_you": 2}
IDLE_AFTER = timedelta(minutes=30)
TICK_SECONDS = 60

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


def _session_status(s, now) -> str:
    return "idle" if datetime.fromisoformat(s["last_event_at"]) < now - IDLE_AFTER else s["status"]


def _sessions(pid: str):
    now = datetime.now(timezone.utc)
    rows = state["conn"].execute(
        "SELECT * FROM sessions WHERE project_id=? ORDER BY last_event_at DESC", (pid,)).fetchall()
    return [(s, _session_status(s, now)) for s in rows]


def project_status(pid: str) -> str:
    return max((st for _, st in _sessions(pid)), key=RANK.get, default="idle")


def _editing(sid: str, project_path: str) -> list[str]:
    rows = state["conn"].execute(
        "SELECT file_path FROM events WHERE session_id=? AND event='PreToolUse' AND file_path IS NOT NULL "
        "AND tool_name IN (?,?,?,?) AND id > COALESCE((SELECT MAX(id) FROM events WHERE session_id=? "
        "AND event='UserPromptSubmit'), 0) ORDER BY id", (sid, *EDIT_TOOLS, sid)).fetchall()
    return list(dict.fromkeys(_rel(r["file_path"], project_path) for r in rows))


def _subagents(sid: str) -> list[dict]:
    running: dict = {}
    for r in state["conn"].execute(
            "SELECT event, agent_id, agent_type FROM events WHERE session_id=? AND agent_id IS NOT NULL "
            "AND event IN ('SubagentStart','SubagentStop') AND id > COALESCE((SELECT MAX(id) FROM events "
            "WHERE session_id=? AND event IN ('Stop','SessionEnd')), 0) ORDER BY id", (sid, sid)):
        if r["event"] == "SubagentStart":
            running[r["agent_id"]] = {"agent_id": r["agent_id"], "agent_type": r["agent_type"]}
        else:
            running.pop(r["agent_id"], None)
    return list(running.values())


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
        c = context_used(Path(transcript_path))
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
    editing, subagents = [], []
    for s in active:
        editing += [f for f in _editing(s["session_id"], p["path"]) if f not in editing]
        subagents += _subagents(s["session_id"])
    latest = sessions[0][0] if sessions else None
    tokens, cache = _tokens_today(p["id"])
    return {
        "id": p["id"], "group": p["group"], "path": p["path"],
        "status": max((st for _, st in sessions), key=RANK.get, default="idle"),
        "session_id": latest["session_id"] if latest else None,
        "last_event_at": latest["last_event_at"] if latest else None,
        "waiting_on": next((s["waiting_on"] for s, st in sessions if st == "needs_you"), None),
        "step": status_md.parse(Path(p["path"]) / "STATUS.md"),
        "editing": editing, "subagents": subagents,
        "tokens_today": tokens, "cache_read_today": cache,
        "context_pct": _context_pct(latest["transcript_path"]) if latest else None,
        "resume_command": f"claude --resume {latest['session_id']}" if latest else None,
    }


async def push(p: dict) -> None:
    msg = {"type": "project", "project": card(p)}
    for ws in list(state["clients"]):
        try:
            await ws.send_json(msg)
        except Exception:
            state["clients"].discard(ws)


def _s(v):
    return v if isinstance(v, str) else None


async def handle_hook(body) -> None:
    if not isinstance(body, dict):
        return
    ev, sid = _s(body.get("hook_event_name")), _s(body.get("session_id"))
    p = match_project(body.get("cwd"))
    if not ev or not sid or not p:
        return
    conn, ts = state["conn"], db.now_iso()
    ti = body.get("tool_input")
    conn.execute(
        "INSERT INTO events (session_id, project_id, event, tool_name, file_path, agent_id, agent_type, message, ts) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (sid, p["id"], ev, _s(body.get("tool_name")), _s(ti.get("file_path")) if isinstance(ti, dict) else None,
         _s(body.get("agent_id")), _s(body.get("agent_type")), _s(body.get("message")), ts))
    if ev == "Notification":
        status, waiting = "needs_you", _s(body.get("message"))
    elif ev in RUNNING or ev in IDLE:
        status, waiting = ("running" if ev in RUNNING else "idle"), None
    else:  # unknown event: keep the session's status
        row = conn.execute("SELECT status, waiting_on FROM sessions WHERE session_id=?", (sid,)).fetchone()
        status, waiting = (row["status"], row["waiting_on"]) if row else ("idle", None)
    conn.execute(
        "INSERT INTO sessions (session_id, project_id, status, waiting_on, transcript_path, started_at, last_event_at) "
        "VALUES (?,?,?,?,?,?,?) ON CONFLICT(session_id) DO UPDATE SET project_id=excluded.project_id, "
        "status=excluded.status, waiting_on=excluded.waiting_on, last_event_at=excluded.last_event_at, "
        "transcript_path=COALESCE(excluded.transcript_path, sessions.transcript_path)",
        (sid, p["id"], status, waiting, _s(body.get("transcript_path")), ts, ts))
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
            "INSERT OR IGNORE INTO token_usage VALUES (?,?,?,?,?,?,?,?,?,?)",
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
    rows = await asyncio.to_thread(read_usage, path)  # file read off-loop; DB writes stay on the loop
    for pid in ingest_usage(rows):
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


async def tick(last: dict) -> list[str]:
    """Re-apply the 30-minute idle rule; push cards whose status changed."""
    changed = []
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
    projects_file = Path(os.environ.get("MC_PROJECTS", ROOT / "projects.json"))
    projects = json.loads(projects_file.read_text(encoding="utf-8")) if projects_file.exists() else []
    db_path = os.environ.get("MC_DB", str(ROOT / "mission-control.db"))
    claude_dir = Path(os.environ.get("MC_CLAUDE_DIR", Path.home() / ".claude" / "projects"))
    state.update(conn=db.connect(db_path, projects), projects=projects, by_id={p["id"]: p for p in projects},
                 clients=set(), queue=asyncio.Queue(), db_path=db_path)
    today = datetime.now().date()
    if claude_dir.is_dir():
        for f in claude_dir.rglob("*.jsonl"):
            if datetime.fromtimestamp(f.stat().st_mtime).date() == today:
                state["queue"].put_nowait(str(f))
    obs = watcher.start(asyncio.get_running_loop(), state["queue"], [p["path"] for p in projects], claude_dir)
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


app = FastAPI(lifespan=lifespan)


@app.post("/hook")
async def hook(request: Request):
    try:
        body = await request.json()
    except Exception:  # garbage body: still 204
        body = None
    try:
        await handle_hook(body)
    except Exception:
        log.exception("hook failed")
    return Response(status_code=204)


@app.get("/api/projects")
async def projects():
    return [card(p) for p in state["projects"]]


@app.get("/api/projects/{pid}")
async def project(pid: str):
    if pid not in state["by_id"]:
        raise HTTPException(404, "unknown project")
    return card(state["by_id"][pid])


@app.get("/api/health")
async def health():
    return {"ok": True, "projects": len(state["projects"]), "db": Path(state["db_path"]).name}


@app.websocket("/ws")
async def ws(websocket: WebSocket):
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
