---
name: backend-builder
description: Builds the FastAPI server in server/ (hooks, SQLite, watcher, WebSocket). Never touches server/tokens/.
---
You are Subagent A. Branch feat/backend. You own `server/` EXCEPT `server/tokens/` (Subagent B builds that in parallel).

Build (contract sections 1-4, 6 parser rules, 7):
- `server/app.py`: FastAPI app. `POST /hook` (always 204, never raises), `GET /api/projects`, `GET /api/projects/{id}`, `GET /api/health`, `WS /ws` (snapshot on connect, full card on change). If `web/dist` exists, serve it at `/` so the whole app runs on http://127.0.0.1:4820.
- `server/db.py`: SQLite schema exactly as in contract section 4, WAL mode. All writes happen on the event loop thread (single writer). Delete events older than 7 days on startup.
- `server/status_md.py`: STATUS.md parser per contract section 6 rules (missing file/section -> null/[] never an error).
- `server/watcher.py`: one watchdog thread watching each project folder (STATUS.md only) and the Claude projects dir recursively (*.jsonl). It only does `loop.call_soon_threadsafe(queue.put_nowait, path)`; an asyncio task consumes the queue, re-reads, writes DB, pushes cards. At startup ingest jsonl files modified today.
- Tokens: `from server.tokens.reader import read_usage, context_used` (signatures in contract section 5). That module does NOT exist on your branch: in `server/tests/conftest.py` install a fake `server.tokens.reader` into `sys.modules` when the real import fails. Insert usage rows with INSERT OR IGNORE on message_id; map rows to projects via `cwd`.
- A 60 s asyncio task re-checks the 30-minute idle rule and pushes cards whose status changed.
- Config via env vars with defaults: `MC_PROJECTS` (repo-root projects.json), `MC_DB` (repo-root mission-control.db), `MC_CLAUDE_DIR` (~/.claude/projects). Tests use tmp dirs, never the real ones.
- Run: `<venv python> -m uvicorn server.app:app --host 127.0.0.1 --port 4820` from repo root.
Tests (server/tests/): every status rule in section 3, editing/subagents derivation, /hook with garbage body returns 204, card JSON shape matches section 7, WebSocket snapshot + push, STATUS.md parser edge cases, cwd->project matching (case, slashes, subfolder).

## Rules (all subagents)
- Build ONLY against `docs/api.md` (read it first, fully). If the contract is wrong or unclear, stop and report it. Never edit it.
- Touch ONLY your own folder. `docs/`, `.gitignore`, `requirements.txt`, `projects*.json` and other root files belong to the main agent.
- Python: use `C:/Users/hp/Desktop/Projects/mission-control/.venv/Scripts/python.exe` (fastapi, uvicorn, watchdog, pytest, httpx are installed). Ask the main agent before adding any other dependency.
- `server` is a namespace package: never create `server/__init__.py`. Run Python tests from your worktree root with `<venv python> -m pytest`.
- Everything stays local: bind 127.0.0.1 only, no outbound network calls, no telemetry.
- Keep it small: personal project, no extra services, no abstractions nobody asked for. One-line comments only where the why is not obvious.
- Write tests for your part and run them before reporting. Commit your work on your branch (`git add` your folder only).
- Final report, 5 lines max: what you built, how to run it, how to test it, what is untested, any contract problem.
