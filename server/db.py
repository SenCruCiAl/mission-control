import sqlite3
from datetime import datetime, timedelta, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (id TEXT PRIMARY KEY, path TEXT NOT NULL UNIQUE, grp TEXT NOT NULL CHECK (grp IN ('personal','professional')));
CREATE TABLE IF NOT EXISTS sessions (
  session_id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
  status TEXT NOT NULL, waiting_on TEXT, transcript_path TEXT,
  started_at TEXT NOT NULL, last_event_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, project_id TEXT NOT NULL,
  event TEXT NOT NULL, tool_name TEXT, file_path TEXT, agent_id TEXT, agent_type TEXT,
  message TEXT, ts TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS token_usage (
  message_id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL, project_id TEXT NOT NULL, model TEXT, ts TEXT NOT NULL,
  input INTEGER, output INTEGER, cache_read INTEGER, cache_creation INTEGER, is_subagent INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS events_session_ts ON events(session_id, ts);
CREATE INDEX IF NOT EXISTS usage_project_ts ON token_usage(project_id, ts);
"""


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")  # ms: orders same-second sessions


def now_iso() -> str:
    return iso(datetime.now(timezone.utc))


def connect(path: str, projects: list[dict]) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=0.2)  # fail fast if another program locks the DB; never stall the loop
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    prune(conn)
    conn.execute("DELETE FROM projects")  # projects.json is the truth; rebuilding avoids id/path UNIQUE clashes
    conn.executemany("INSERT OR REPLACE INTO projects (id, path, grp) VALUES (?,?,?)",
                     [(p["id"], p["path"], p["group"]) for p in projects])
    conn.commit()
    return conn


def prune(conn: sqlite3.Connection) -> None:
    """Keep the database small: events 7 days, token rows 90 days (the Token view shows at most 90),
    sessions 30 days after their last event."""
    ago = lambda days: iso(datetime.now(timezone.utc) - timedelta(days=days))  # noqa: E731
    conn.execute("DELETE FROM events WHERE ts < ?", (ago(7),))
    conn.execute("DELETE FROM token_usage WHERE ts < ?", (ago(90),))
    conn.execute("DELETE FROM sessions WHERE last_event_at < ?", (ago(30),))
    conn.commit()
