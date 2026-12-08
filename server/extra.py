"""Discovery of Claude Code projects, token history, event log and session launching (contract sections 7-8)."""
import json
import re
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def _cwd_of(jsonl: Path) -> str | None:
    """First `cwd` field in a transcript (only the first lines are read)."""
    try:
        with open(jsonl, encoding="utf-8", errors="replace") as f:
            for i, line in enumerate(f):
                if i > 50:
                    break
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if isinstance(d, dict) and isinstance(d.get("cwd"), str):
                    return d["cwd"]
    except OSError:
        pass
    return None


def discover(claude_dir: Path, match) -> list[dict]:
    """Every folder Claude Code has run in, newest first. `match(cwd)` returns the registered project or None."""
    found: dict[str, dict] = {}
    if not claude_dir.is_dir():
        return []
    for d in claude_dir.iterdir():
        files = list(d.glob("*.jsonl")) if d.is_dir() else []
        if not files:
            continue
        newest = max(files, key=lambda f: f.stat().st_mtime)
        cwd = _cwd_of(newest)
        # hide Claude's throwaway scratch workspaces (".../scratch-workspaces/...", ".../scratchpad/...")
        parts = cwd.lower().replace("\\", "/").split("/") if cwd else []
        if not cwd or any(s.startswith("scratch") for s in parts) or not Path(cwd).is_dir():
            continue
        key = cwd.replace("\\", "/").rstrip("/").lower()
        mtime = newest.stat().st_mtime
        if key in found and found[key]["_mtime"] >= mtime:
            continue
        p = match(cwd)
        found[key] = {"path": cwd, "sessions": len(files), "_mtime": mtime,
                      "last_active": datetime.fromtimestamp(mtime, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
                      "registered": p is not None, "project_id": p["id"] if p else None}
    out = sorted(found.values(), key=lambda r: -r["_mtime"])
    for r in out:
        del r["_mtime"]
    return out


def tokens_by_day(conn, days: int) -> list[dict]:
    """Rows {date, project_id, tokens, cache_read} per local day for the last `days` days, oldest first."""
    since = (datetime.now(timezone.utc) - timedelta(days=days + 1)).isoformat()
    first = datetime.now().astimezone().date() - timedelta(days=days - 1)
    agg: dict[tuple, list] = {}
    for r in conn.execute("SELECT ts, project_id, input, output, cache_read, cache_creation FROM token_usage "
                          "WHERE ts >= ?", (since,)):
        try:
            day = datetime.fromisoformat(r["ts"]).astimezone().date()
        except ValueError:
            continue
        if day < first:
            continue
        a = agg.setdefault((day.isoformat(), r["project_id"]), [0, 0])
        a[0] += (r["input"] or 0) + (r["cache_creation"] or 0) + (r["output"] or 0)
        a[1] += r["cache_read"] or 0
    return [{"date": d, "project_id": p, "tokens": t, "cache_read": c} for (d, p), (t, c) in sorted(agg.items())]


def events(conn, limit: int, project: str | None) -> list[dict]:
    q = ("SELECT id, ts, project_id, session_id, event, tool_name, file_path, agent_type, message FROM events"
         + (" WHERE project_id=?" if project else "") + " ORDER BY id DESC LIMIT ?")
    return [dict(r) for r in conn.execute(q, ((project,) if project else ()) + (limit,))]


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


def _pid_alive(pid: int) -> bool:
    if sys.platform == "win32":
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION; os.kill(pid, 0) would KILL it on Windows
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k.GetExitCodeProcess(h, ctypes.byref(code))
        k.CloseHandle(h)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    import os
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def live_session_ids(sessions_dir: Path) -> set[str] | None:
    """Session ids of running Claude Code processes, from ~/.claude/sessions/<pid>.json.
    None when the folder doesn't exist (older Claude Code): callers then keep the 30-minute rule.
    Reads only pid + sessionId; the *.key files next to them hold tokens and are never opened."""
    if not sessions_dir.is_dir():
        return None
    live = set()
    for f in sessions_dir.glob("*.json"):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            pid, sid = int(d["pid"]), d["sessionId"]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        # shortcut: a reused pid from a crashed session counts as alive; the 30-minute rule still catches it
        if isinstance(sid, str) and _pid_alive(pid):
            live.add(sid)
    return live


def open_session(path: str, session_id: str | None) -> None:
    """Open a new terminal window in `path` running `claude --resume <id>`, or a fresh `claude` when there is
    no session yet. Fixed argv, never a shell string."""
    if session_id is not None and not UUID.fullmatch(session_id):
        raise ValueError("bad session id")
    if ";" in path or not Path(path).is_dir():  # ';' would split a Windows Terminal command line
        raise ValueError("bad project path")
    if sys.platform != "win32":
        raise RuntimeError("opening a terminal is only implemented for Windows")
    cmd = [shutil.which("claude") or "claude"] + (["--resume", session_id] if session_id else [])
    wt = shutil.which("wt")
    if wt:
        subprocess.Popen([wt, "-w", "new", "-d", path, *cmd])
    else:
        subprocess.Popen(["cmd", "/c", "start", "", "/D", path, "cmd", "/k", *cmd])
