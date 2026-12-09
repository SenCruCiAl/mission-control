"""Token ingest: the watcher queues changed transcripts and STATUS.md files; this turns them into card updates."""
import asyncio
import logging
from datetime import datetime, timedelta
from pathlib import Path

from server import cards
from server.state import _norm, _s, match_project, state
from server.tokens.reader import read_usage_from

log = logging.getLogger("mission-control")
BACKFILL_DAYS = 30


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
            await cards.push(p)
        return
    key = str(path)
    rows, end = await asyncio.to_thread(read_usage_from, path, state["offsets"].get(key, 0))  # off-loop read
    changed = ingest_usage(rows)
    state["offsets"][key] = end  # only after a successful insert, so a DB error retries these lines
    for pid in changed:
        await cards.push(state["by_id"][pid])


async def consume() -> None:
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


def backfill() -> None:
    """Queue transcripts from the last 30 days. Token rows outlive transcripts; replaces are idempotent."""
    since = (datetime.now() - timedelta(days=BACKFILL_DAYS)).timestamp()
    if state["claude_dir"].is_dir():
        for f in state["claude_dir"].rglob("*.jsonl"):
            if f.stat().st_mtime >= since:
                state["queue"].put_nowait(str(f))
