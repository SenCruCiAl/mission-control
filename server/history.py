"""Read-only views over the database: token usage per day and the event log."""
from datetime import datetime, timedelta, timezone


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
