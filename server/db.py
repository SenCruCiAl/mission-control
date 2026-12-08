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
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def now_iso() -> str:
    return iso(datetime.now(timezone.utc))


def connect(path: str, projects: list[dict]) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    conn.execute("DELETE FROM events WHERE ts < ?", (iso(datetime.now(timezone.utc) - timedelta(days=7)),))
    for p in projects:
        conn.execute(
            "INSERT INTO projects (id, path, grp) VALUES (?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET path=excluded.path, grp=excluded.grp",
            (p["id"], p["path"], p["group"]),
        )
    conn.commit()
    return conn
