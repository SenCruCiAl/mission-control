# Mission Control

A local dashboard for all my Claude Code projects: live status (running / needs you / idle), current step from each project's `STATUS.md`, files being edited, running subagents, tokens today and context %.

**App link (when the server is running): http://127.0.0.1:4820**

Everything stays on this machine: the server only listens on 127.0.0.1 and makes no outbound calls.

## Run

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
cd web; npm install; npm run build; cd ..
.venv\Scripts\python.exe -m uvicorn server.app:app --host 127.0.0.1 --port 4820
```
Then open http://127.0.0.1:4820.

## Add a project

```powershell
.venv\Scripts\python.exe kit\add-project.py C:\path\to\project --group personal
```
This adds `STATUS.md` and the CLAUDE.md rule to the project and registers it in `projects.json` (git-ignored). Restart the server afterwards.

## Hooks

The dashboard gets live status from a Claude Code hook in `~/.claude/settings.json` (see `docs/api.md` §2). It is fire-and-forget: 1-second timeout, always exits 0.

## Tests

```powershell
.venv\Scripts\python.exe -m pytest -q
cd web; npm test
```

The full contract (database, endpoints, STATUS.md format) is in `docs/api.md`.
