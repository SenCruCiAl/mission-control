# Mission Control

**One local dashboard for every Claude Code session you have running.**

Running Claude Code in several projects at once? Mission Control shows all of them side by side: which one is working, which one is **waiting for your approval**, what the main agent is doing right now, which subagents it started and what each one is doing, and how many tokens you've used today.

![Mission Control dashboard](docs/screenshot.png)

> **100% local.** The server listens only on `127.0.0.1`, makes no outbound calls, has no telemetry, and refuses requests from other websites. Your code and conversations never leave your machine.

---

## Highlights

| | |
|---|---|
| **Live status** | Each project shows **RUNNING**, **NEEDS YOU** (with the exact permission request it's waiting on), **OPENED** (a terminal has the chat open, nothing in progress) or **IDLE** (no terminal open), updated instantly over a WebSocket. |
| **Task and now** | The prompt Claude is working on, and the action the main agent is taking right now (`Bash · npm test`, `Edit · src/app.py`). |
| **Subagents** | A tree of every subagent started this turn: its type, its job, what it is doing right now, running or done, and its own token count. |
| **Tokens & context** | Tokens used today per project and a context-window bar, read straight from Claude Code's own transcripts. |
| **Every chat** | Expand **Chats** on a card to see each conversation in that project by name, and open the exact one you want. |
| **One-click sessions** | **Open / Resume session** opens a terminal window already running `claude --resume <session-id>`; a project with no session yet gets **Start session**, which opens a fresh `claude` there. |
| **Add projects from the UI** | Lists every folder you have ever run Claude Code in, including brand-new sessions; add one in a click. |
| **Token usage view** | 14-day chart plus today / 7-day / 14-day totals per project. |
| **Event log view** | Every prompt, tool call, subagent and permission request, newest first, filterable by project. |
| **Personal / Professional** | The sidebar groups your projects, just like your life. |
| **Never slows Claude down** | The hook is fire-and-forget: 1-second timeout, always exits 0, and the server replies before doing any work. |

## How it works

```
Claude Code ──hook (curl, 1 s timeout)──► FastAPI server ──► SQLite (WAL) ──► WebSocket ──► React dashboard
                                              ▲
      watchdog thread: STATUS.md files + ~/.claude/projects/**/*.jsonl (tokens)
```

| Data | Comes from |
|---|---|
| Status, task, current action, subagents | Claude Code **hooks** → local server → SQLite |
| Tokens today, context % | Claude Code's transcripts in `~/.claude/projects/` |

One Python process. No Docker, no Redis, no cloud. The full contract (database tables, endpoints, rules) is in [`docs/api.md`](docs/api.md).

---

## Setup (about 5 minutes)

### 1. Requirements
- **Python 3.11+**, **Node.js 18+**, **Git**
- **Claude Code** installed (`claude --version`)
- `curl` (built into Windows 10/11, macOS and Linux)

### 2. Get the code and install
```bash
git clone https://github.com/SenCruCiAl/mission-control.git
cd mission-control
python -m venv .venv
```
**Windows**
```powershell
.venv\Scripts\python.exe -m pip install -r requirements.txt
```
**macOS / Linux**
```bash
.venv/bin/python -m pip install -r requirements.txt
```
Then build the web app (once, and again after you change anything in `web/`):
```bash
cd web
npm install
npm run build
cd ..
```

### 3. Connect Claude Code (the hook)
Open `~/.claude/settings.json` (on Windows: `C:\Users\<you>\.claude\settings.json`) and add this `hooks` block. If you already have a `hooks` section, merge these events into it.

```json
{
  "hooks": {
    "SessionStart":     [{ "hooks": [{ "type": "command", "timeout": 3, "command": "curl -s -m 1 -H \"Content-Type: application/json\" --data-binary @- http://127.0.0.1:4820/hook >/dev/null 2>&1; exit 0" }] }],
    "UserPromptSubmit": [{ "hooks": [{ "type": "command", "timeout": 3, "command": "curl -s -m 1 -H \"Content-Type: application/json\" --data-binary @- http://127.0.0.1:4820/hook >/dev/null 2>&1; exit 0" }] }],
    "PreToolUse":       [{ "matcher": "*", "hooks": [{ "type": "command", "timeout": 3, "command": "curl -s -m 1 -H \"Content-Type: application/json\" --data-binary @- http://127.0.0.1:4820/hook >/dev/null 2>&1; exit 0" }] }],
    "PostToolUse":      [{ "matcher": "*", "hooks": [{ "type": "command", "timeout": 3, "command": "curl -s -m 1 -H \"Content-Type: application/json\" --data-binary @- http://127.0.0.1:4820/hook >/dev/null 2>&1; exit 0" }] }],
    "Notification":     [{ "hooks": [{ "type": "command", "timeout": 3, "command": "curl -s -m 1 -H \"Content-Type: application/json\" --data-binary @- http://127.0.0.1:4820/hook >/dev/null 2>&1; exit 0" }] }],
    "SubagentStart":    [{ "hooks": [{ "type": "command", "timeout": 3, "command": "curl -s -m 1 -H \"Content-Type: application/json\" --data-binary @- http://127.0.0.1:4820/hook >/dev/null 2>&1; exit 0" }] }],
    "SubagentStop":     [{ "hooks": [{ "type": "command", "timeout": 3, "command": "curl -s -m 1 -H \"Content-Type: application/json\" --data-binary @- http://127.0.0.1:4820/hook >/dev/null 2>&1; exit 0" }] }],
    "Stop":             [{ "hooks": [{ "type": "command", "timeout": 3, "command": "curl -s -m 1 -H \"Content-Type: application/json\" --data-binary @- http://127.0.0.1:4820/hook >/dev/null 2>&1; exit 0" }] }],
    "SessionEnd":       [{ "hooks": [{ "type": "command", "timeout": 3, "command": "curl -s -m 1 -H \"Content-Type: application/json\" --data-binary @- http://127.0.0.1:4820/hook >/dev/null 2>&1; exit 0" }] }]
  }
}
```
**Tip:** back up `settings.json` first. When the dashboard isn't running, the hook fails instantly and silently, so it's safe to leave installed.

### 4. Add your projects
Easiest: start the server (step 5), open **+ Add project** in the sidebar and click **Add** next to any folder you have used Claude Code in.

Or from the command line, once per project (use `--group personal` or `--group professional`):
```powershell
.venv\Scripts\python.exe kit\add_project.py C:\path\to\my-project --group personal
```
It does three things, and running it twice changes nothing:
1. creates `STATUS.md` in the project (never overwrites an existing one),
2. adds one rule to the project's `CLAUDE.md` so Claude keeps `STATUS.md` up to date,
3. registers the project in `projects.json` (git-ignored, because it holds your paths).

### 5. Start it
```powershell
.venv\Scripts\python.exe -m uvicorn server.app:app --host 127.0.0.1 --port 4820
```
Open **http://127.0.0.1:4820**

> On Windows, double-click **Mission Control.url** (in the repo root, and also in `multi claude/`) to open the dashboard once the server is running.

#### Context window size
Claude Code's transcripts record the plain model id, not the size of its context window, so the context bar guesses 200k (or 1M once a chat has gone past 200k). If `/context` in a chat shows a different total, tell Mission Control the real size before starting the server, for example:
```powershell
$env:MC_CONTEXT_WINDOW = "400000"
```
For the start-at-login shortcut, set it once as a user environment variable instead: `setx MC_CONTEXT_WINDOW 400000`.

#### Start it automatically at login (Windows, recommended)
So the link never breaks, let Windows start the server hidden every time you log in. Run this once in PowerShell from the repo folder:
```powershell
$s = (New-Object -ComObject WScript.Shell).CreateShortcut("$([Environment]::GetFolderPath('Startup'))\Mission Control server.lnk"); $s.TargetPath = "$PWD\.venv\Scripts\pythonw.exe"; $s.Arguments = '-m uvicorn server.app:app --host 127.0.0.1 --port 4820 --no-use-colors'; $s.WorkingDirectory = "$PWD"; $s.Save()
```
`pythonw` runs it with no window, and `--no-use-colors` is required because uvicorn crashes trying to colour output that doesn't exist. To stop auto-start, delete `Mission Control server.lnk` from the Startup folder (`Win+R`, `shell:startup`).

---

## Daily use

1. Start the server (step 5).
2. Work in your projects with Claude Code as usual, as many at once as you like.
3. Glance at the dashboard:
   - **RUNNING**: Claude is working.
   - **NEEDS YOU**: Claude is waiting for a permission or an answer; the card shows exactly what it's waiting on.
   - **OPENED** (yellow): a terminal has the chat open but Claude isn't doing anything right now.
   - **IDLE**: no terminal has the chat open (a closed terminal shows idle within about 5 seconds).
4. Click **Open session** (or **Resume** / **Start session**): a terminal window opens in that project, already inside the Claude Code conversation, or a new one if there was none.
5. New project? Open **+ Add project**, pick Personal or Professional, click **Add**. It appears immediately.

### Optional: `STATUS.md`
The cards no longer show steps. If you still want a written plan in a project, `kit/add_project.py` (or the **Add STATUS.md + CLAUDE.md rule** box when adding from the UI) creates this file and asks Claude to keep it current:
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

> **NEEDS YOU** comes from Claude Code's permission prompts. If you run Claude with `--permission-mode bypassPermissions`, it never asks, so that state never appears.

---

## Project structure

```
mission-control/
├── server/
│   ├── app.py         routes, startup, the 5-second tick
│   ├── hooks.py       hook intake and the status rules
│   ├── cards.py       builds each project card and pushes it to the browser
│   ├── ingest.py      reads changed transcripts into token rows
│   ├── chats.py       each project's chats and every folder Claude has run in
│   ├── launch.py      live-process checks and opening a chat in a terminal
│   ├── history.py     token history and the event log
│   └── tokens/        transcript (.jsonl) parser → tokens today + context %
├── web/               React + Vite dashboard
├── kit/               add_project.py, STATUS.md template, CLAUDE.md rule
├── docs/api.md        the contract: tables, endpoints, rules
└── multi claude/      shortcut to the local web app
```

## Tests
```powershell
.venv\Scripts\python.exe -m pytest -q
cd web; npm test
```

## Troubleshooting

| Problem | Fix |
|---|---|
| Page is empty | Is the server running? Did you register projects **before** starting it? (Restart after `add_project.py`.) |
| "Disconnected" pill | The server stopped. Start it again; the page reconnects by itself. |
| A card says RUNNING but nothing is running | Another window may have the same chat open (for example the Claude desktop app). Closing a terminal shows IDLE within about 5 seconds, because Mission Control checks every 5 s which chats have a live Claude process. |
| The dashboard link stopped working | The server isn't running. Start it (step 5) or set up auto-start at login. |
| An opened terminal asks you to `/login` | The server was started from inside another Claude Code session. Mission Control strips that session's variables before launching `claude`; update and restart the server. |
| A project never turns RUNNING | Check the hook block is in `~/.claude/settings.json` and that Claude was started inside the registered folder. |
| Tokens look low | "Tokens today" leaves out cache reads, which are shown separately as `cache_read_today` in the API. |

## Roadmap
- [x] Open session opens a terminal with the conversation resumed
- [x] Token usage view (per project, per day)
- [x] Event log view
- [x] Add projects from the UI
- [x] Detect a closed terminal within about 2 minutes
- [ ] macOS / Linux terminal launching

## How it was built
The whole thing was built with **Claude Code** itself. The main agent wrote the contract (`docs/api.md`), then four subagents built the backend, token reader, frontend and status kit **in parallel**, each in its own git worktree. A separate reviewer subagent that wrote no code audited the result, and the main agent fixed what it found.

---
Built with FastAPI · SQLite · watchdog · React · Vite · React Flow
