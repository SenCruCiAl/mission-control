"""Reading Claude Code's transcript folders: every folder Claude has run in, and each project's chats."""
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from server.launch import UUID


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


def transcript_dir(claude_dir: Path, project_path: str) -> Path:
    """Claude Code's folder for a project: every non-alphanumeric character of the path becomes '-'."""
    return claude_dir / re.sub(r"[^A-Za-z0-9]", "-", project_path.rstrip("/" + chr(92)))


_chat_cache: dict[str, tuple] = {}


def _chat_info(f: Path) -> tuple[str | None, str | None]:
    """(latest custom title, first real prompt) of one transcript, cached by mtime and size."""
    st = f.stat()
    key = (st.st_mtime_ns, st.st_size)
    hit = _chat_cache.get(str(f))
    if hit and hit[0] == key:
        return hit[1]
    title = prompt = None
    desktop = False
    with open(f, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if not desktop and '"claude-desktop"' in line:
                desktop = True
            if '"custom-title"' in line:
                try:
                    title = json.loads(line).get("customTitle") or title
                except ValueError:
                    pass
            elif prompt is None and '"user"' in line:  # cheap pre-filter; the json check below decides
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(d, dict) or d.get("type") != "user" or d.get("isMeta") or d.get("isSidechain"):
                    continue
                c = (d.get("message") or {}).get("content")
                texts = [c] if isinstance(c, str) else [b.get("text") for b in c or [] if isinstance(b, dict)]
                for t in texts:
                    if isinstance(t, str) and t.strip() and t.lstrip()[0] not in "<[":
                        prompt = t.strip().splitlines()[0][:120]
                        break
    # desktop-app chats always get a title, so an untitled desktop transcript is a background helper run
    # (e.g. the app's summariser); terminal chats are never titled and are named by their first prompt
    result = (title, None if desktop else prompt)
    _chat_cache[str(f)] = (key, result)
    return result


def chats(claude_dir: Path, project_path: str, live: set[str] | None, limit: int = 15) -> list[dict]:
    """The project's chats, newest first: id, title (the app's chat name, else the first prompt), last
    activity and whether a Claude process has it open. Chats with neither a title nor a prompt are skipped."""
    d = transcript_dir(claude_dir, project_path)
    files = sorted(d.glob("*.jsonl"), key=lambda f: -f.stat().st_mtime) if d.is_dir() else []
    out = []
    for f in files:
        if not UUID.fullmatch(f.stem):
            continue
        try:
            title, prompt = _chat_info(f)
        except OSError:
            continue
        if not (title or prompt):
            continue
        out.append({"session_id": f.stem, "title": title or prompt,
                    "last_active": datetime.fromtimestamp(f.stat().st_mtime, timezone.utc)
                    .isoformat(timespec="seconds").replace("+00:00", "Z"),
                    "live": bool(live and f.stem in live)})
        if len(out) >= limit:
            break
    return out
