"""Mission Control server: routes, startup/shutdown and the background tick. The logic lives in hooks, cards,
ingest, chats, launch and history (docs/api.md)."""
import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask

from kit import add_project as kit
from server import cards, chats, db, history, hooks, ingest, launch, watcher
from server.cards import card
from server.state import match_project, state

log = logging.getLogger("mission-control")
ROOT = Path(__file__).resolve().parents[1]
TICK_SECONDS = 5
# browsers send Origin; a page on any other site must not read the dashboard (non-browser clients send none)
ALLOWED_ORIGINS = {f"http://{h}:{port}" for h in ("127.0.0.1", "localhost") for port in (4820, 5173)}


async def tick(last: dict) -> list[str]:
    """Re-apply the idle rules (closed process, 30 minutes of silence); push cards whose status changed."""
    changed = []
    db.prune(state["conn"])
    state.pop("live_cache", None)  # the tick always sees the current processes
    hooks.reap_closed_sessions()
    for p in state["projects"]:
        st = hooks.project_status(p["id"])
        if last.get(p["id"]) != st:
            last[p["id"]] = st
            changed.append(p["id"])
            await cards.push(p)
    return changed


async def _ticker() -> None:
    last = {p["id"]: hooks.project_status(p["id"]) for p in state["projects"]}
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
    ingest.backfill()
    obs = state["obs"] = watcher.start(asyncio.get_running_loop(), state["queue"], [p["path"] for p in projects], claude_dir)
    tasks = [asyncio.create_task(ingest.consume()), asyncio.create_task(_ticker())]
    try:
        yield
    finally:
        for t in tasks:
            t.cancel()
        obs.stop()
        obs.join()
        state["conn"].close()
        cards._ctx_cache.clear()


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
    ingest.backfill()
    await cards.send_snapshot()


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
        p = hooks.handle_hook(body)
        if p:
            await cards.push(p)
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
        if not isinstance(sid, str) or not launch.UUID.fullmatch(sid) \
                or not (chats.transcript_dir(state["claude_dir"], path) / f"{sid}.jsonl").is_file():
            raise HTTPException(404, "unknown chat")
    else:
        sid = card(state["by_id"][pid])["session_id"]  # hook session, else latest transcript, else None = new chat
    try:
        launch.open_session(path, sid)
    except (ValueError, RuntimeError, OSError) as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@app.get("/api/projects/{pid}/chats")
async def project_chats(pid: str):
    if pid not in state["by_id"]:
        raise HTTPException(404, "unknown project")
    live = launch.live_session_ids(state["sessions_dir"])
    return await asyncio.to_thread(chats.chats, state["claude_dir"], state["by_id"][pid]["path"], live)


@app.get("/api/discover")
async def discover():
    return await asyncio.to_thread(chats.discover, state["claude_dir"], match_project)


@app.get("/api/tokens")
async def tokens(days: int = 14):
    return history.tokens_by_day(state["conn"], max(1, min(days, 90)))


@app.get("/api/events")
async def events(limit: int = 200, project: str | None = None):
    return history.events(state["conn"], max(1, min(limit, 1000)), project)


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
