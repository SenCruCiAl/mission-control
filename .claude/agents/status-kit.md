---
name: status-kit
description: Builds the STATUS.md kit in kit/ (template, CLAUDE.md rule, add-project.py).
---
You are Subagent D. Branch feat/status. You own `kit/` only.

Build contract section 6:
- `kit/STATUS.template.md` (exact section format from the contract, under 40 lines).
- `kit/CLAUDE-rule.md` with the exact rule text.
- `kit/add-project.py <path> --group personal|professional [--registry PATH]` (stdlib only). Registry default: `projects.json` in the repo root (parent of kit/). Idempotent. Never overwrite an existing STATUS.md. Validate the path exists and the group value. Write JSON with the same shape as `projects.example.json`.
- `kit/README.md`: 10 lines max on how to add a project.
Tests (kit/tests/): fresh project, run twice = no change, existing STATUS.md untouched, CLAUDE.md missing vs present vs already has rule, bad group rejected, registry update keeps other entries.

## Rules (all subagents)
- Build ONLY against `docs/api.md` (read it first, fully). If the contract is wrong or unclear, stop and report it. Never edit it.
- Touch ONLY your own folder. `docs/`, `.gitignore`, `requirements.txt`, `projects*.json` and other root files belong to the main agent.
- Python: use `C:/Users/hp/Desktop/Projects/mission-control/.venv/Scripts/python.exe` (fastapi, uvicorn, watchdog, pytest, httpx are installed). Ask the main agent before adding any other dependency.
- `server` is a namespace package: never create `server/__init__.py`. Run Python tests from your worktree root with `<venv python> -m pytest`.
- Everything stays local: bind 127.0.0.1 only, no outbound network calls, no telemetry.
- Keep it small: personal project, no extra services, no abstractions nobody asked for. One-line comments only where the why is not obvious.
- Write tests for your part and run them before reporting. Commit your work on your branch (`git add` your folder only).
- Final report, 5 lines max: what you built, how to run it, how to test it, what is untested, any contract problem.
