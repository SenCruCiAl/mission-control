"""Which Claude Code chats have a live process, and opening a chat in a new terminal window (Windows)."""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

CMD_SPECIAL = set("&|^<>%\"")  # cmd.exe metacharacters, refused only on the cmd fallback
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def _pid_alive(pid: int) -> bool:
    if sys.platform == "win32":
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION; os.kill(pid, 0) would KILL it on Windows
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k.GetExitCodeProcess(h, ctypes.byref(code))
        k.CloseHandle(h)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def live_session_ids(sessions_dir: Path) -> set[str] | None:
    """Session ids of running Claude Code processes, from ~/.claude/sessions/<pid>.json.
    None when the folder doesn't exist (older Claude Code): callers then keep the 30-minute rule.
    Reads only pid + sessionId; the *.key files next to them hold tokens and are never opened."""
    if not sessions_dir.is_dir():
        return None
    live = set()
    for f in sessions_dir.glob("*.json"):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            pid, sid = int(d["pid"]), d["sessionId"]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        # shortcut: a reused pid from a crashed session counts as alive; the 30-minute rule still catches it
        if isinstance(sid, str) and _pid_alive(pid):
            live.add(sid)
    return live


def open_session(path: str, session_id: str | None) -> None:
    """Open a new terminal window in `path` running `claude --resume <id>`, or a fresh `claude` when there is
    no session yet. Fixed argv, never a shell string."""
    if session_id is not None and not UUID.fullmatch(session_id):
        raise ValueError("bad session id")
    if ";" in path or not Path(path).is_dir():  # ';' would split a Windows Terminal command line
        raise ValueError("bad project path")
    if sys.platform != "win32":
        raise RuntimeError("opening a terminal is only implemented for Windows")
    cmd = [shutil.which("claude") or "claude"] + (["--resume", session_id] if session_id else [])
    env = clean_env()
    wt = shutil.which("wt")
    if wt:
        subprocess.Popen([wt, "-w", "new", "-d", path, *cmd], env=env)
        return
    # cmd re-parses its command line, so these characters in a folder name would run as commands
    if any(ch in path for ch in CMD_SPECIAL):
        raise ValueError("unsupported characters in project path; rename the folder or install Windows Terminal")
    subprocess.Popen(["cmd", "/c", "start", "", "/D", path, "cmd", "/k", *cmd], env=env)


def clean_env(base: dict | None = None) -> dict:
    """Environment for a launched `claude`: drop every CLAUDE*/ANTHROPIC_* variable so a server started from
    inside another Claude Code session (desktop app, IDE) can't leak its host-auth, proxy or child-session
    markers. Those made the new terminal ask for /login and turned transcript saving off."""
    env = {k: v for k, v in (os.environ if base is None else base).items()
           if not k.upper().startswith(("CLAUDE", "ANTHROPIC_"))}
    env["CLAUDE_CODE_FORCE_SESSION_PERSISTENCE"] = "1"  # always save the transcript
    return env
