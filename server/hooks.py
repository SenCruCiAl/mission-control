"""Hook intake and the status rules: what each Claude Code hook event means for its chat (docs/api.md §2-3)."""
import time
from datetime import datetime, timedelta, timezone

from server import db, launch
from server.state import _s, _norm, match_project, state

RUNNING = {"UserPromptSubmit", "PreToolUse", "PostToolUse", "SubagentStart", "SubagentStop"}
IDLE = {"SessionStart", "Stop", "SessionEnd"}
NEEDS_YOU_TYPES = {"permission_prompt", "elicitation_dialog"}  # Notification types that wait on the user
RANK = {"idle": 0, "opened": 1, "running": 2, "needs_you": 3}
IDLE_AFTER = timedelta(minutes=30)
DEAD_GRACE_SECONDS = 10  # a session this fresh may not have written its ~/.claude/sessions file yet
LIVE_TTL_SECONDS = 2


def _live() -> set[str] | None:
    """Session ids with a running Claude process (None = can't tell), re-read at most every 2 s."""
    at, ids = state.get("live_cache", (0.0, None))
    if time.monotonic() - at > LIVE_TTL_SECONDS:
        ids = launch.live_session_ids(state["sessions_dir"])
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


def sessions(pid: str):
    """The project's 20 most recent sessions, each with its current status."""
    now, live = datetime.now(timezone.utc), _live()
    rows = state["conn"].execute(  # older sessions are idle anyway; the cap keeps cards cheap
        "SELECT * FROM sessions WHERE project_id=? ORDER BY last_event_at DESC, rowid DESC LIMIT 20", (pid,)).fetchall()
    return [(s, _session_status(s, now, live)) for s in rows]


def project_status(pid: str) -> str:
    return max((st for _, st in sessions(pid)), key=RANK.get, default="idle")


def summarize(tool: str | None, ti: dict, root: str) -> str | None:
    """One short line for a tool call: 'Bash · npm test', 'Edit · src/app.py', 'Explore: find the router'."""
    if not tool:
        return None
    if tool in ("Agent", "Task"):
        return f"{ti.get('subagent_type') or 'agent'}: {ti.get('description') or ''}".strip().rstrip(":")[:120]
    arg = next((v for k in ("command", "file_path", "notebook_path", "pattern", "url", "query", "description")
                if isinstance(v := ti.get(k), str) and v.strip()), "")
    arg = arg.strip().splitlines()[0] if arg else ""
    r = root.replace("\\", "/").rstrip("/") + "/"
    if arg.replace("\\", "/").lower().startswith(r.lower()):
        arg = arg.replace("\\", "/")[len(r):]
    name = tool.split("__")[-1] if tool.startswith("mcp__") else tool
    return (f"{name} · {arg}" if arg else name)[:120]


def _event_text(ev: str, body: dict, ti: dict, root: str) -> str | None:
    """What the event says, in one line: the permission request, the prompt, or the tool call."""
    if ev == "Notification":
        return _s(body.get("message"))
    if ev == "UserPromptSubmit":
        prompt = (_s(body.get("prompt")) or "").strip()
        return prompt.splitlines()[0][:160] if prompt else None
    if ev == "PreToolUse":
        return summarize(_s(body.get("tool_name")), ti, root)
    return None


def _transcript(v) -> str | None:
    """Only trust transcript paths inside the Claude projects dir (blocks UNC/arbitrary paths)."""
    v, root = _s(v), _norm(str(state["claude_dir"])).lower() + "/"
    return v if v and _norm(v).lower().startswith(root) and ".." not in v else None


def handle_hook(body) -> dict | None:
    """Record one hook event and update its chat's status. Returns the project whose card changed."""
    if not isinstance(body, dict):
        return None
    ev, sid = _s(body.get("hook_event_name")), _s(body.get("session_id"))
    p = match_project(body.get("cwd"))
    if not ev or not sid or not p:
        return None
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
    return p


def reap_closed_sessions() -> None:
    """A terminal closed mid-turn never sends Stop: mark running/needs_you sessions idle once their Claude
    process is gone. The grace period avoids racing a session that has just started."""
    live = launch.live_session_ids(state["sessions_dir"])
    if live is None:
        return
    cutoff = db.iso(datetime.now(timezone.utc) - timedelta(seconds=DEAD_GRACE_SECONDS))
    conn = state["conn"]
    for r in conn.execute("SELECT session_id FROM sessions WHERE status != 'idle' AND last_event_at < ?",
                          (cutoff,)).fetchall():
        if r["session_id"] not in live:
            conn.execute("UPDATE sessions SET status='idle', waiting_on=NULL WHERE session_id=?", (r["session_id"],))
    conn.commit()
