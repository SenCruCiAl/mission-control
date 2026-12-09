# Mission Control: contract (v1)

This file is the single source of truth. Subagents build against it and never edit it.
If something here is wrong, report it to the main agent.

Everything runs on one machine. The server binds **127.0.0.1:4820** only. No outbound network calls.

## 1. Architecture (one process, no extra services)

```
Claude Code hook ──curl POST (1 s timeout, always exit 0)──► FastAPI /hook ─┐
watchdog thread (STATUS.md + ~/.claude/projects/**/*.jsonl) ──► asyncio queue ─┤─► SQLite (WAL) ─► WebSocket /ws ─► React UI
```

- **FastAPI/uvicorn, one process.** Hook POSTs and WebSocket pushes are async, so they don't block each other.
- **One watchdog thread** detects file changes. It does **no** parsing and **no** DB writes. It only hands the changed path to the event loop with `loop.call_soon_threadsafe(queue.put_nowait, path)`.
- **Single writer = the event loop.** All SQLite writes happen on the asyncio thread, one at a time, so we never get "database is locked". WAL mode lets readers proceed at the same time. We don't need a separate writer thread or queue service.
- **Projects registry**: `projects.json` at the repo root. It is git-ignored because it holds your paths. `projects.example.json` is committed.

```json
[
  {"id": "jarvis-assistant", "path": "C:\\Users\\you\\Projects\\jarvis-assistant", "group": "personal"},
  {"id": "client-api",       "path": "C:\\Users\\you\\Projects\\client-api",       "group": "professional"}
]
```
A hook or jsonl line belongs to a project when its `cwd` equals the project `path` or is inside it. The comparison is case-insensitive and treats `\` and `/` alike. Anything else is ignored.

## 2. Hook (installed in ~/.claude/settings.json)

The same command is installed on SessionStart, UserPromptSubmit, PreToolUse (`*`), PostToolUse (`*`), Notification, SubagentStart, SubagentStop, Stop and SessionEnd:
```
curl -s -m 1 -H "Content-Type: application/json" --data-binary @- http://127.0.0.1:4820/hook >/dev/null 2>&1; exit 0
```
If the server is down, the connection is refused instantly. If it hangs, curl gives up after 1 s. It always exits 0, so Claude is never blocked.

### Real payload fields we use (captured 2026-12-08, Claude Code 2.1.326)
| Field | Present on | Use |
|---|---|---|
| `hook_event_name` | all | event type |
| `session_id`, `cwd`, `transcript_path` | all | session → project mapping |
| `tool_name`, `tool_input.file_path` (`tool_input.notebook_path` for NotebookEdit) | Pre/PostToolUse | "editing now" (tool in Edit, Write, MultiEdit, NotebookEdit) |
| `agent_id`, `agent_type` | SubagentStart/Stop | running subagents |
| `message` | Notification | "waiting on" text, e.g. a permission request |
| `source` (startup/resume/…), `reason` | SessionStart / SessionEnd | lifecycle |

The server must tolerate missing or unknown fields, because the payload format can change between versions.
`transcript_path` is stored only if it lies inside the Claude projects dir (anything else, e.g. a UNC path, becomes null).

## 3. Status rules (per session, then per project)

Each session's status combines its hook events with whether a Claude process has the chat open:

| Claude process for the chat | Last hook event | Status |
|---|---|---|
| none (and no event in the last 10 s) | any | `idle` |
| open | Notification that waits on you (see below) | `needs_you` (`waiting_on` = its `message`) |
| open | UserPromptSubmit, PreToolUse, PostToolUse, SubagentStart, SubagentStop (within 30 min) | `running` |
| open | SessionStart, Stop, SessionEnd, or a turn quiet for 30 min (an Esc interrupt sends no Stop) | `opened` |

Liveness comes from `~/.claude/sessions/<pid>.json` (`pid`, `sessionId`; the `.key` files beside them are never read), re-read at most every 2 s and on a 5 s tick that pushes changed cards. So a closed terminal shows `idle` within about 5 s. If that folder doesn't exist, the hook event alone decides (`opened` never appears) and 30 quiet minutes mean `idle`.

**Which Notifications mean `needs_you`.** Claude Code also sends a Notification when a finished chat has sat idle for about a minute ("Claude is waiting for your input") and after a login. So a Notification sets `needs_you` only when its `notification_type` is `permission_prompt` or `elicitation_dialog`. Other types (`idle_prompt`, `auth_success`, ...) leave the status as it was. Without a `notification_type` (older Claude Code), it sets `needs_you` only if the chat was `running` or `needs_you` when it arrived.

Project status is the most urgent of its sessions: `needs_you` > `running` > `opened` > `idle`.
- **editing**: distinct `tool_input.file_path` values from Edit, Write, MultiEdit and NotebookEdit PreToolUse events since the session's last UserPromptSubmit. Shown only while the session isn't idle. Paths are made relative to the project.
- **task**: the prompt text of the session's last UserPromptSubmit (shortened). Shown as "Last task" when idle or opened.
- **now**: `{"text", "at"}` for the main agent's latest PreToolUse in this turn (events without `agent_id`), summarised as `Tool · detail` (`Bash · npm test`, `Edit · src/a.py`). `null` when the session is idle.
- **subagents**: every subagent started in the current turn (since the last UserPromptSubmit): `{agent_id, agent_type, job, state, doing, tokens}`. `job` is the `description` of the parent's Agent/Task call, matched by `subagent_type`. `state` is `running` until its SubagentStop (or the parent's Stop/SessionEnd), then `done`. `doing` is the summary of the subagent's latest PreToolUse (events carrying its `agent_id`). `tokens` is read from `<session>/subagents/agent-<agent_id>.jsonl`. A new prompt starts a clean list.

## 4. SQLite (`mission-control.db`, WAL)

```sql
CREATE TABLE projects (id TEXT PRIMARY KEY, path TEXT NOT NULL UNIQUE, grp TEXT NOT NULL CHECK (grp IN ('personal','professional')));
CREATE TABLE sessions (
  session_id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
  status TEXT NOT NULL, waiting_on TEXT, transcript_path TEXT,
  started_at TEXT NOT NULL, last_event_at TEXT NOT NULL);           -- ISO-8601 UTC
CREATE TABLE events (
  id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, project_id TEXT NOT NULL,
  event TEXT NOT NULL, tool_name TEXT, file_path TEXT, agent_id TEXT, agent_type TEXT,
  message TEXT, ts TEXT NOT NULL);                                    -- no raw payload stored (may hold secrets)
CREATE TABLE token_usage (
  message_id TEXT PRIMARY KEY,                                        -- dedupe key, see §5
  session_id TEXT NOT NULL, project_id TEXT NOT NULL, model TEXT, ts TEXT NOT NULL,
  input INTEGER, output INTEGER, cache_read INTEGER, cache_creation INTEGER, is_subagent INTEGER NOT NULL);
CREATE INDEX events_session_ts ON events(session_id, ts);
CREATE INDEX usage_project_ts ON token_usage(project_id, ts);
```
Events older than 7 days are deleted at startup and on every 60 s tick. Timestamps are stored with milliseconds (`2026-12-08T10:14:03.512Z`). Token rows are kept because Claude deletes old transcripts after 30 days by default, and the later "token usage per day" view needs the history.

## 5. Tokens (Subagent B, `server/tokens/`)

Sources: `~/.claude/projects/*/<session>.jsonl` (main session) **and** `~/.claude/projects/*/<session>/subagents/agent-*.jsonl` (subagents).

Facts read from a real file. Lines with `"type": "assistant"` carry `message.id`, `message.model`, `message.usage.{input_tokens, output_tokens, cache_read_input_tokens, cache_creation_input_tokens}`, `timestamp` (ISO UTC), `sessionId`, `cwd` and `isSidechain`.
- **One API response is written as several lines that repeat the same `usage`**: 162 lines contained only 60 unique `message.id`s. Always dedupe by `message.id`.
- Other line types (attachment, system, …) are ignored. Unparseable lines are skipped.

Python interface (pure functions, no DB, no threads):
```python
# server/tokens/reader.py
def read_usage(jsonl_path: Path) -> list[dict]
    # one dict per unique message.id:
    # {"message_id","session_id","cwd","model","ts","input","output","cache_read","cache_creation","is_subagent"}
def context_used(jsonl_path: Path) -> dict | None
    # from the LAST assistant line of a main (non-subagent) transcript:
    # {"used": input + cache_read + cache_creation, "window": 200_000 or 1_000_000, "pct": int 0-100}
    # window = 1_000_000 if model id contains "[1m]" or used ever exceeded 200_000, else 200_000
def read_usage_from(jsonl_path: Path, offset: int = 0) -> tuple[list[dict], int]
    # same rows, only from complete lines after byte `offset`; returns the offset to resume from (used by the server)
    # pct = floor(used * 100 / window), capped at 100. Returns None for subagent files or files with no assistant line.
```
Definitions:
- **tokens_today** = sum of `input + cache_creation + output` for rows whose `ts` falls on today's **local** date. Cache reads are excluded: they are re-reads of the same context and would inflate the number about 10×. They are reported separately as `cache_read_today`.
- **context_pct** = `context_used` of the project's most recent session (reads only the last 1 MB of the transcript).
- At startup the server re-reads transcripts modified in the last 30 days, so days the server was off still get token rows.

## 6. STATUS.md (Subagent D, `kit/`)

```markdown
# STATUS
## Goal
Voice assistant that runs offline.
## Current step
2/5 — Wake-word listener
## Next steps
- Hook up speech-to-text
- Intent router
## Blockers
- none
```
Parser rules: sections are split on `## ` headings (case-insensitive). `Current step` is the first non-empty line. `Next steps` and `Blockers` are bullet lines with `- ` stripped. A bullet that says `none` (or no bullets) means `[]`. A missing file or section means `null` / `[]`, never an error. The file stays under 40 lines.

The CLAUDE.md rule added to each project:
> After finishing any step, update STATUS.md: move it out of "Current step", set the new current step, and update "Next steps" and "Blockers". Keep STATUS.md under 40 lines.

`kit/add_project.py <path> --group personal|professional` (Python instead of .sh, so it runs the same on Windows):
1. Creates `STATUS.md` from `kit/STATUS.template.md` if it's missing.
2. Appends the rule to `<path>/CLAUDE.md` if it's not already there.
3. Adds or updates the entry in `projects.json`. The project id is the folder name.

The script is idempotent: running it twice changes nothing.

## 7. REST + WebSocket

All JSON. All times are ISO-8601 UTC strings.

### `POST /hook`
Body: the raw Claude hook payload (§2). Response: `204` **always**, even for bad or unknown input, and it is sent **before** processing (the event is stored and pushed in a background task). Requests whose Content-Type is not `application/json` are ignored, so a web page cannot forge events.

### `GET /api/projects` → `200`
```json
[
  {
    "id": "jarvis-assistant",
    "group": "personal",
    "path": "C:\\Users\\you\\Projects\\jarvis-assistant",
    "status": "running",
    "session_id": "a91f3c2e-…",
    "last_event_at": "2026-12-08T10:14:03Z",
    "waiting_on": null,
    "step": {"goal": null, "current": null, "next": [], "blockers": []},
    "task": "Add a wake-word listener and test it",
    "now": {"text": "Edit · src/audio/wake.py", "at": "2026-12-08T10:14:03Z"},
    "editing": ["src/audio/wake.py"],
    "subagents": [
      {"agent_id": "a3cf00…", "agent_type": "test-runner", "job": "Run the audio tests", "state": "running",
       "doing": "Bash · pytest tests/test_wake.py", "tokens": 18400},
      {"agent_id": "a4b13c…", "agent_type": "Explore", "job": "Find the mic input code", "state": "done",
       "doing": null, "tokens": 9100}
    ],
    "tokens_today": 186000,
    "cache_read_today": 2410000,
    "context_pct": 41,
    "resume_command": "claude --resume a91f3c2e-…"
  },
  {
    "id": "expense-tracker", "group": "personal", "path": "…", "status": "idle",
    "session_id": "05de…", "last_event_at": "2026-12-06T18:02:11Z", "waiting_on": null,
    "step": {"goal": null, "current": null, "next": [], "blockers": []},
    "task": "Auto-categorize transactions", "now": null,
    "editing": [], "subagents": [], "tokens_today": 0, "cache_read_today": 0, "context_pct": null,
    "resume_command": "claude --resume 05de…"
  }
]
```
`session_id` is the newest hook session, else the newest transcript in the project's `~/.claude/projects` folder. `session_id`, `last_event_at`, `task` and `context_pct` are `null` for a project that has never had a session, and `resume_command` is then just `"claude"`. `step` (from STATUS.md) is still sent but the UI no longer shows it.

### `GET /api/projects/{id}` → `200` one card as above, or `404 {"detail": "unknown project"}`

### `GET /api/health` → `200 {"ok": true, "projects": 4, "db": "mission-control.db"}`

### `WS /ws`
Server → client only. A browser connection whose `Origin` is not `http://127.0.0.1:4820`, `http://localhost:4820` or the Vite dev port 5173 is closed with code 1008. All HTTP/WS requests must use Host `127.0.0.1` or `localhost` (DNS-rebinding guard).
- On connect: `{"type": "snapshot", "projects": [ <card>, … ]}`
- On any change (hook event, STATUS.md edit, jsonl change): `{"type": "project", "project": <card>}`, the full card that replaces the old one.

The client reconnects every 2 s if the socket drops, and treats each new snapshot as the whole truth.

### Header totals (computed by the client from the cards)
Running = count(`running`), Waiting on you = count(`needs_you`), Tokens today = sum(`tokens_today`).

## 8. More endpoints (views, adding projects, opening sessions)

State-changing POSTs require `Content-Type: application/json` (else 415) and, when the browser sends an `Origin`, one of the allowed origins (else 403).

### `GET /api/projects/{id}/chats` → `200`
The project's chats, newest first (at most 15), from the transcripts in its `~/.claude/projects/<encoded path>` folder (every non-alphanumeric character of the path becomes `-`). `title` is the desktop app's chat name (the last `custom-title` record), else the first real prompt. Untitled desktop-app transcripts are background helper runs and are hidden. `live` = a Claude process has it open. `404` unknown project.
```json
[{"session_id": "5f91a4ca-…", "title": "Secondary research", "last_active": "2026-12-08T10:21:31Z", "live": false}]
```

### `GET /api/discover` → `200`
Every folder Claude Code has run in, from the first `cwd` of the newest transcript in each `~/.claude/projects/*` folder, newest first. Folders that no longer exist and Claude scratch workspaces (any path segment starting with `scratch`) are hidden.
```json
[{"path": "C:\\Users\\you\\Projects\\new-app", "sessions": 3, "last_active": "2026-12-08T10:21:31Z", "registered": false, "project_id": null}]
```

### `POST /api/projects` → `200` card
Body `{"path": "...", "group": "personal|professional", "setup": false}`. Same logic as `kit/add_project.py` (one shared function). `setup` defaults to `false`: nothing is written inside the project folder unless it is `true` (then STATUS.md and the CLAUDE.md rule are added). The project goes live without a restart: it is watched, its transcripts are re-read, and every client gets a new `snapshot`. `400` with `detail` on a bad path, bad group or id clash.

### `POST /api/projects/{id}/open` → `200 {"ok": true}`
Opens a new Windows Terminal window (or `cmd` if `wt` is missing) in the project folder running `claude --resume <latest session id>`, or a fresh `claude` when the project has no session yet. Body `{"session_id": "<uuid>"}` opens that chat instead; it must be one of the project's transcripts (else `404`). The terminal gets a clean environment: every `CLAUDE*` / `ANTHROPIC_*` variable is removed (a server started from inside another Claude Code session would otherwise pass on host-auth and child-session markers, which force a login and turn transcript saving off) and `CLAUDE_CODE_FORCE_SESSION_PERSISTENCE=1` is set. Fixed argument list and the session id must be a UUID. Windows Terminal gets the folder as a plain argument (a `;` in the path is refused, because it splits a `wt` command line). The `cmd` fallback re-parses its command line, so there a path containing `& | ^ < > % "` is refused with `400` (rename the folder or install Windows Terminal). `404` unknown project, `400` if the launch fails. The UI falls back to copying `resume_command`.

### `GET /api/tokens?days=14` → `200`
`[{"date": "2026-12-08", "project_id": "knee-exo", "tokens": 1400000, "cache_read": 18500000}]`, one row per local day and project, oldest first. `days` is clamped to 1–90.

### `GET /api/events?limit=200&project=<id>` → `200`
Newest first: `[{"id", "ts", "project_id", "session_id", "event", "tool_name", "file_path", "agent_type", "message"}]`. `limit` is clamped to 1–1000; events are kept 7 days.

## 9. Folder ownership
| Folder | Owner |
|---|---|
| `server/` except `server/tokens/` | A backend-builder |
| `server/tokens/` | B token-reader |
| `web/` | C frontend-builder (mock data = the JSON examples above) |
| `kit/` | D status-kit |
| `docs/`, `.gitignore`, `projects*.json`, root files | main agent |
