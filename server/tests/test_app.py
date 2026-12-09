import json
import os
import time
from datetime import datetime, timedelta, timezone

import pytest

from server import app as appmod
from server import cards

CARD_KEYS = {"id", "group", "path", "status", "session_id", "last_event_at", "waiting_on", "step", "editing",
             "subagents", "tokens_today", "cache_read_today", "context_pct", "resume_command", "task", "now"}


def hook(client, env, event, sid="s1", cwd=None, **extra):
    body = {"hook_event_name": event, "session_id": sid, "cwd": str(cwd or env["alpha"]),
            "transcript_path": None, **extra}
    r = client.post("/hook", json=body)
    assert r.status_code == 204
    return client.get("/api/projects/alpha").json()


def assistant_line(mid, cwd, sid="s1", usage=None, ts=None):
    return json.dumps({"type": "assistant", "sessionId": sid, "cwd": str(cwd), "isSidechain": False,
                       "timestamp": ts or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                       "message": {"id": mid, "model": "claude-x", "usage": usage or {
                           "input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 1000,
                           "cache_creation_input_tokens": 100}}}) + "\n"


def wait_for(fn, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.1)
    return False


@pytest.mark.parametrize("body", [b"not json", b"", b"[1,2]", b'{"x":1}', b'{"hook_event_name":"Stop"}',
                                  b'{"hook_event_name":"Stop","session_id":"s","cwd":"C:/elsewhere"}',
                                  b'{"hook_event_name":5,"session_id":["a"],"cwd":{}}'])
def test_hook_garbage_is_204(client, body):
    assert client.post("/hook", content=body, headers={"Content-Type": "application/json"}).status_code == 204
    assert client.get("/api/projects/alpha").json()["session_id"] is None


def test_card_shape_and_never_had_session(client, env):
    cards = client.get("/api/projects").json()
    assert [c["id"] for c in cards] == ["alpha", "beta"]
    c = cards[0]
    assert set(c) == CARD_KEYS
    assert c["status"] == "idle" and c["group"] == "personal" and c["path"] == str(env["alpha"])
    assert c["session_id"] is c["last_event_at"] is c["context_pct"] is c["task"] is c["now"] is None
    assert c["resume_command"] == "claude"  # no session anywhere: Open starts a fresh chat
    assert c["step"] == {"goal": None, "current": None, "next": [], "blockers": []}
    assert c["editing"] == [] and c["subagents"] == [] and c["tokens_today"] == 0 and c["cache_read_today"] == 0


def test_404_and_health(client):
    r = client.get("/api/projects/nope")
    assert r.status_code == 404 and r.json() == {"detail": "unknown project"}
    assert client.get("/api/health").json() == {"ok": True, "projects": 2, "db": "mc.db"}


@pytest.mark.parametrize("event", ["UserPromptSubmit", "PreToolUse", "PostToolUse", "SubagentStart", "SubagentStop"])
def test_running_events(client, env, event):
    c = hook(client, env, event)
    assert c["status"] == "running" and c["session_id"] == "s1" and c["resume_command"] == "claude --resume s1"
    assert c["last_event_at"].endswith("Z")


@pytest.mark.parametrize("event", ["SessionStart", "Stop", "SessionEnd"])
def test_idle_events(client, env, event):
    hook(client, env, "UserPromptSubmit")
    assert hook(client, env, event)["status"] == "idle"


def test_notification_needs_you_then_running(client, env):
    c = hook(client, env, "Notification", message="Claude needs your permission to use Bash",
             notification_type="permission_prompt")
    assert c["status"] == "needs_you" and c["waiting_on"] == "Claude needs your permission to use Bash"
    c = hook(client, env, "PreToolUse", tool_name="Bash")
    assert c["status"] == "running" and c["waiting_on"] is None


def test_idle_reminder_after_stop_is_not_needs_you(client, env):
    hook(client, env, "UserPromptSubmit")
    hook(client, env, "Stop")
    c = hook(client, env, "Notification", message="Claude is waiting for your input")  # no type: inferred
    assert c["status"] == "idle" and c["waiting_on"] is None
    c = hook(client, env, "Notification", message="Claude is waiting for your input", notification_type="idle_prompt")
    assert c["status"] == "idle"


def test_permission_prompt_mid_turn_is_needs_you(client, env):
    hook(client, env, "PreToolUse", tool_name="Bash")
    c = hook(client, env, "Notification", message="Claude needs your permission to use Bash")  # no type: mid-turn
    assert c["status"] == "needs_you" and c["waiting_on"] == "Claude needs your permission to use Bash"


def test_first_event_notification_is_not_needs_you(client, env):
    c = hook(client, env, "Notification", message="Claude Code login successful")
    assert c["status"] == "idle"
    c = hook(client, env, "Notification", sid="s2", message="Login ok", notification_type="auth_success")
    assert c["status"] == "idle"


def test_unknown_event_keeps_status(client, env):
    hook(client, env, "UserPromptSubmit")
    assert hook(client, env, "SomeFutureEvent", extra_field={"a": 1})["status"] == "running"


def test_project_status_most_urgent(client, env):
    hook(client, env, "Stop", sid="a")
    hook(client, env, "UserPromptSubmit", sid="b")
    assert client.get("/api/projects/alpha").json()["status"] == "running"
    c = hook(client, env, "Notification", sid="c", message="waiting", notification_type="permission_prompt")
    assert c["status"] == "needs_you" and c["waiting_on"] == "waiting"
    assert client.get("/api/projects/beta").json()["status"] == "idle"


def test_idle_after_30_minutes_and_tick_pushes(client, env):
    hook(client, env, "UserPromptSubmit")
    last = {"alpha": "running", "beta": "idle"}
    assert client.portal.call(appmod.tick, last) == []
    old = (datetime.now(timezone.utc) - timedelta(minutes=31)).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn = appmod.state["conn"]  # sqlite enforces the single-writer rule: write on the loop thread
    client.portal.call(lambda: (conn.execute("UPDATE sessions SET last_event_at=?", (old,)), conn.commit()))
    with client.websocket_connect("/ws") as ws:
        ws.receive_json()  # snapshot
        assert client.portal.call(appmod.tick, last) == ["alpha"]
        msg = ws.receive_json()
        assert msg["type"] == "project" and msg["project"]["id"] == "alpha" and msg["project"]["status"] == "idle"
    assert last["alpha"] == "idle"


def test_editing(client, env):
    a = env["alpha"]
    win = str(a).upper().replace("/", "\\")  # other case + backslashes still inside the project
    hook(client, env, "UserPromptSubmit")
    hook(client, env, "PreToolUse", tool_name="Edit", tool_input={"file_path": str(a / "src" / "x.py")})
    hook(client, env, "PreToolUse", tool_name="Write", tool_input={"file_path": win + "\\tests\\t.py"})
    hook(client, env, "PreToolUse", tool_name="Edit", tool_input={"file_path": str(a / "src" / "x.py")})
    hook(client, env, "PreToolUse", tool_name="Read", tool_input={"file_path": str(a / "r.py")})
    hook(client, env, "PreToolUse", tool_name="NotebookEdit", tool_input={"file_path": "D:/other/n.ipynb"})
    c = hook(client, env, "PostToolUse", tool_name="Edit", tool_input={"file_path": str(a / "post.py")})
    assert c["editing"] == ["src/x.py", "tests/t.py", "D:/other/n.ipynb"]
    assert hook(client, env, "UserPromptSubmit")["editing"] == []
    hook(client, env, "PreToolUse", tool_name="MultiEdit", tool_input={"file_path": str(a / "m.py")})
    assert hook(client, env, "Stop")["editing"] == []  # hidden while idle


def test_subagents(client, env):
    hook(client, env, "UserPromptSubmit", prompt="Fix the login bug\nmore detail")
    hook(client, env, "PreToolUse", tool_name="Agent", tool_input={"subagent_type": "Explore", "description": "Find the router"})
    hook(client, env, "SubagentStart", agent_id="a2", agent_type="Explore")
    hook(client, env, "PreToolUse", tool_name="Agent", tool_input={"subagent_type": "test-runner", "description": "Run tests"})
    hook(client, env, "SubagentStart", agent_id="a1", agent_type="test-runner")
    hook(client, env, "PreToolUse", agent_id="a2", agent_type="Explore", tool_name="Grep", tool_input={"pattern": "router"})
    sub = env["claude"] / "proj" / "s1" / "subagents"
    sub.mkdir(parents=True)
    (sub / "agent-a1.jsonl").write_text(assistant_line("x1", env["alpha"]))
    c = hook(client, env, "SubagentStop", agent_id="a1", agent_type="test-runner")
    assert c["task"] == "Fix the login bug"                      # first line of the prompt only
    assert c["now"]["text"] == "test-runner: Run tests"          # main agent's latest action: starting a subagent
    by = {a["agent_id"]: a for a in c["subagents"]}
    assert by["a2"] == {"agent_id": "a2", "agent_type": "Explore", "job": "Find the router", "state": "running",
                        "doing": "Grep · router", "tokens": 0}
    assert by["a1"]["state"] == "done" and by["a1"]["job"] == "Run tests" and by["a1"]["tokens"] == 115
    hook(client, env, "Stop")
    c = client.get("/api/projects/alpha").json()
    assert all(a["state"] == "done" for a in c["subagents"]) and c["now"] is None   # last turn, shown as finished
    assert hook(client, env, "UserPromptSubmit", prompt="next")["subagents"] == []  # a new turn starts clean


def test_subagent_tokens_found_next_to_transcript(client, env):
    t = env["tmp"] / "elsewhere" / "s9.jsonl"  # outside claude_dir: only the direct path can find it
    sub = t.with_suffix("") / "subagents"
    sub.mkdir(parents=True)
    (sub / "agent-b1.jsonl").write_text(assistant_line("y1", env["alpha"]))
    assert cards._agent_tokens("s9", "b1", str(t)) == 115
    assert cards._agent_tokens("s9", "b1") == 0          # no transcript path: glob fallback, nothing there
    assert cards._agent_tokens("s9", "missing", str(t)) == 0


def test_push_does_nothing_without_a_browser(client, env, monkeypatch):
    monkeypatch.setattr(cards, "card", lambda p: (_ for _ in ()).throw(AssertionError("card built")))
    client.portal.call(cards.push, appmod.state["by_id"]["alpha"])


def test_push_throttles_bursts(client, env, monkeypatch):
    built = []
    real = cards.card
    monkeypatch.setattr(cards, "card", lambda p: built.append(p["id"]) or real(p))
    with client.websocket_connect("/ws") as ws:
        ws.receive_json()  # snapshot
        for _ in range(5):  # a burst of tool calls
            hook(client, env, "PreToolUse", tool_name="Bash")
        pushes = [ws.receive_json() for _ in range(2)]  # one now, one delayed catch-up with the latest state
        assert all(m["type"] == "project" for m in pushes)
    assert built.count("alpha") <= 1 + 5 + 2  # snapshot + 5 hook() GETs + at most 2 pushes (unthrottled: 11)


def test_main_activity_summaries(client, env):
    hook(client, env, "UserPromptSubmit", prompt="Ship it")
    c = hook(client, env, "PreToolUse", tool_name="Edit", tool_input={"file_path": str(env["alpha"] / "src" / "a.py")})
    assert c["now"]["text"] == "Edit · src/a.py"
    c = hook(client, env, "PreToolUse", tool_name="Bash", tool_input={"command": "npm test\necho second line"})
    assert c["now"]["text"] == "Bash · npm test"
    c = hook(client, env, "PreToolUse", tool_name="mcp__github__create_issue", tool_input={})
    assert c["now"]["text"] == "create_issue"


@pytest.mark.parametrize("cwd,ok", [("{alpha}", True), ("{alpha}/sub/dir", True), ("{alpha}\\", True),
                                    ("{ALPHA}", True), ("{BS}", True), ("{BS}\\deep", True),
                                    ("{alpha}2", False), ("{parent}", False)])
def test_cwd_matching(client, env, cwd, ok):
    a = str(env["alpha"])
    cwd = cwd.format(alpha=a, ALPHA=a.upper(), BS=a.replace("/", "\\"), parent=str(env["alpha"].parent))
    client.post("/hook", json={"hook_event_name": "UserPromptSubmit", "session_id": "s", "cwd": cwd})
    assert (client.get("/api/projects/alpha").json()["status"] == "running") is ok


def test_websocket_snapshot_and_push(client, env):
    with client.websocket_connect("/ws") as ws:
        snap = ws.receive_json()
        assert snap["type"] == "snapshot" and [c["id"] for c in snap["projects"]] == ["alpha", "beta"]
        assert set(snap["projects"][0]) == CARD_KEYS
        hook(client, env, "Notification", message="hi", notification_type="permission_prompt")
        msg = ws.receive_json()
        assert msg["type"] == "project" and msg["project"]["status"] == "needs_you"
        (env["beta"] / "STATUS.md").write_text("## Current step\n1/2 — Go\n", encoding="utf-8")
        msg = ws.receive_json()  # pushed by the watcher
        assert msg["project"]["id"] == "beta" and msg["project"]["step"]["current"] == "1/2 — Go"


def test_jsonl_startup_ingest_live_updates_and_context(env):
    from fastapi.testclient import TestClient
    proj = env["claude"] / "C--alpha"
    proj.mkdir()
    main = proj / "s1.jsonl"
    old = (datetime.now(timezone.utc) - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    main.write_text(assistant_line("m1", env["alpha"]) * 3  # repeated lines, one message
                    + assistant_line("m0", env["alpha"], ts=old)  # not today
                    + assistant_line("x1", "C:/not/a/project") + "garbage\n", encoding="utf-8")
    with TestClient(appmod.app) as client:
        get = lambda: client.get("/api/projects/alpha").json()  # noqa: E731
        assert wait_for(lambda: get()["tokens_today"] == 115)
        assert get()["cache_read_today"] == 1000
        sub = proj / "s1" / "subagents"
        sub.mkdir(parents=True)
        (sub / "agent-1.jsonl").write_text(assistant_line("m2", env["alpha"] / "sub"), encoding="utf-8")
        assert wait_for(lambda: get()["tokens_today"] == 230)
        rows = client.portal.call(lambda: appmod.state["conn"].execute(
            "SELECT message_id, is_subagent FROM token_usage ORDER BY 1").fetchall())
        assert [tuple(r) for r in rows] == [("m0", 0), ("m1", 0), ("m2", 1)]
        c = hook(client, env, "UserPromptSubmit", transcript_path=str(main))
        assert c["context_pct"] in (0, 1)  # (10 + 1000 + 100) / 200k
        with main.open("a", encoding="utf-8") as f:
            f.write(assistant_line("m3", env["alpha"], usage={"input_tokens": 82000}))
        assert wait_for(lambda: get()["context_pct"] == 41)


# --- reviewer fixes -------------------------------------------------------------------------------------------

def test_ws_rejects_foreign_origin(client):
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws", headers={"Origin": "https://evil.example"}) as ws:
            ws.receive_json()
    with client.websocket_connect("/ws", headers={"Origin": "http://127.0.0.1:4820"}) as ws:
        assert ws.receive_json()["type"] == "snapshot"


def test_foreign_host_rejected(client):
    assert client.get("/api/projects", headers={"Host": "evil.example"}).status_code == 400


def test_hook_ignores_non_json_content_type(client, env):
    body = json.dumps({"hook_event_name": "Notification", "session_id": "s1", "cwd": str(env["alpha"]),
                       "message": "FORGED"})
    assert client.post("/hook", content=body, headers={"Content-Type": "text/plain"}).status_code == 204
    assert client.get("/api/projects/alpha").json()["session_id"] is None


def test_transcript_path_outside_claude_dir_ignored(client, env):
    for bad in (r"\host\share\x.jsonl", str(env["tmp"] / "x.jsonl"), str(env["claude"] / ".." / "x.jsonl")):
        hook(client, env, "PreToolUse", transcript_path=bad)
        import sqlite3  # own connection: the app's belongs to the server thread
        with sqlite3.connect(env["tmp"] / "mc.db") as db:
            assert db.execute("SELECT transcript_path FROM sessions").fetchone()[0] is None


def test_unreadable_transcript_does_not_break_card(client, env):
    folder = env["claude"] / "proj" / "s1.jsonl"
    folder.mkdir(parents=True)  # a directory where a file is expected
    c = hook(client, env, "PreToolUse", transcript_path=str(folder))
    assert c["status"] == "running" and c["context_pct"] is None


def test_notebook_edit_shows_in_editing(client, env):
    hook(client, env, "UserPromptSubmit")
    c = hook(client, env, "PreToolUse", tool_name="NotebookEdit",
             tool_input={"notebook_path": str(env["alpha"] / "nb.ipynb")})
    assert c["editing"] == ["nb.ipynb"]


def test_invalid_projects_entries_skipped(env, monkeypatch):
    reg = env["tmp"] / "bad.json"
    reg.write_text(json.dumps([{"id": "ok", "path": str(env["alpha"]), "group": "personal"},
                               {"id": "typo", "path": str(env["beta"]), "group": "work"}, "junk"]))
    monkeypatch.setenv("MC_PROJECTS", str(reg))
    from fastapi.testclient import TestClient
    from server.app import app
    with TestClient(app) as c:
        assert [p["id"] for p in c.get("/api/projects").json()] == ["ok"]


# --- discover / add project / tokens / events / open session --------------------------------------------------

def _transcript(env, folder, cwd, mid="m1", sid="11111111-2222-3333-4444-555555555555"):
    d = env["claude"] / folder
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{sid}.jsonl").write_text(assistant_line(mid, cwd, sid=sid))
    return d


def test_discover_lists_unregistered_and_registered(client, env):
    new = env["tmp"] / "Projects" / "gamma"
    new.mkdir()
    _transcript(env, "g", new)
    (env["alpha"] / "sub").mkdir()
    _transcript(env, "a", env["alpha"] / "sub", mid="m2")       # inside a registered project
    _transcript(env, "gone", env["tmp"] / "deleted", mid="m3")  # folder no longer exists -> hidden
    rows = {r["path"]: r for r in client.get("/api/discover").json()}
    assert rows[str(new)]["registered"] is False and rows[str(new)]["sessions"] == 1
    assert rows[str(env["alpha"] / "sub")]["project_id"] == "alpha"
    assert str(env["tmp"] / "deleted") not in rows


def test_add_project_goes_live_without_restart(client, env):
    new = env["tmp"] / "Projects" / "gamma"
    new.mkdir()
    _transcript(env, "g", new)
    with client.websocket_connect("/ws") as ws:
        ws.receive_json()
        r = client.post("/api/projects", json={"path": str(new), "group": "professional", "setup": True})
        assert r.status_code == 200 and r.json()["id"] == "gamma"
        assert [p["id"] for p in ws.receive_json()["projects"]] == ["alpha", "beta", "gamma"]
    assert (new / "STATUS.md").exists() and "STATUS.md" in (new / "CLAUDE.md").read_text()
    assert any(p["id"] == "gamma" for p in json.loads((env["tmp"] / "projects.json").read_text()))
    assert wait_for(lambda: client.get("/api/projects/gamma").json()["tokens_today"] == 115)  # backfilled
    c = hook(client, env, "PreToolUse", cwd=new)
    assert client.get("/api/projects/gamma").json()["status"] == "running"


def test_add_project_without_setup_writes_nothing_in_project(client, env):
    new = env["tmp"] / "Projects" / "delta"
    new.mkdir()
    assert client.post("/api/projects", json={"path": str(new), "group": "personal", "setup": False}).status_code == 200
    assert list(new.iterdir()) == []
    other = env["tmp"] / "Projects" / "epsilon"
    other.mkdir()
    assert client.post("/api/projects", json={"path": str(other), "group": "personal"}).status_code == 200
    assert list(other.iterdir()) == []  # setup defaults to false


@pytest.mark.parametrize("body,code", [({"path": "C:/nope/missing", "group": "personal"}, 400),
                                       ({"group": "personal"}, 400), ({"path": ".", "group": "work"}, 400)])
def test_add_project_rejects_bad_input(client, body, code):
    assert client.post("/api/projects", json=body).status_code == code


def test_post_guards(client, env):
    body = json.dumps({"path": str(env["alpha"]), "group": "personal"})
    assert client.post("/api/projects", content=body, headers={"Content-Type": "text/plain"}).status_code == 415
    assert client.post("/api/projects", content=body, headers={"Content-Type": "application/json",
                                                               "Origin": "https://evil.example"}).status_code == 403
    assert client.post("/api/projects/alpha/open", json={}, headers={"Origin": "https://evil.example"}).status_code == 403


def test_open_session_launches_latest_session(client, env, monkeypatch):
    calls = []
    monkeypatch.setattr(appmod.launch, "open_session", lambda path, sid: calls.append((path, sid)))
    assert client.post("/api/projects/alpha/open", json={}).json() == {"ok": True}  # no session: fresh chat
    assert calls.pop() == (str(env["alpha"]), None)
    sid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    hook(client, env, "Stop", sid=sid)
    assert client.post("/api/projects/alpha/open", json={}).json() == {"ok": True}
    assert calls == [(str(env["alpha"]), sid)]
    assert client.post("/api/projects/nope/open", json={}).status_code == 404


def test_chats_list_and_open_a_chosen_chat(client, env, monkeypatch):
    d = appmod.chats.transcript_dir(env["claude"], str(env["alpha"]))
    d.mkdir()
    a, b, c = ("11111111-1111-1111-1111-11111111111" + x for x in "abc")
    user = lambda t: json.dumps({"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": t}]}})
    (d / f"{a}.jsonl").write_text(user("[Image: x]") + "\n" + user("Build the CAD model\nmore") + "\n")  # terminal chat
    helper = json.dumps({"type": "user", "entrypoint": "claude-desktop", "message": {"content": "Summarise this log"}})
    (d / "11111111-1111-1111-1111-11111111111d.jsonl").write_text(helper + "\n")  # untitled desktop run: hidden
    (d / f"{b}.jsonl").write_text(user("hi") + "\n" + json.dumps({"type": "custom-title", "customTitle": "Old"}) + "\n"
                                  + json.dumps({"type": "custom-title", "customTitle": "Secondary research"}) + "\n")
    (d / f"{c}.jsonl").write_text(json.dumps({"type": "attachment"}) + "\n")  # no prompt, no title: hidden
    os.utime(d / f"{a}.jsonl", (1, 1))
    chats = client.get("/api/projects/alpha/chats").json()
    assert [(x["session_id"], x["title"], x["live"]) for x in chats] == [(b, "Secondary research", False),
                                                                        (a, "Build the CAD model", False)]
    assert client.get("/api/projects/nope/chats").status_code == 404
    calls = []
    monkeypatch.setattr(appmod.launch, "open_session", lambda path, sid: calls.append((path, sid)))
    assert client.post("/api/projects/alpha/open", json={"session_id": a}).json() == {"ok": True}
    assert calls == [(str(env["alpha"]), a)]
    for bad in ["not-a-uuid", "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", 5]:  # unknown or not this project's chat
        assert client.post("/api/projects/alpha/open", json={"session_id": bad}).status_code == 404
    assert client.post("/api/projects/beta/open", json={"session_id": a}).status_code == 404


def test_launch_env_drops_host_claude_variables():
    from server.launch import clean_env
    env = clean_env({"PATH": "p", "CLAUDE_CODE_CHILD_SESSION": "1", "ANTHROPIC_BASE_URL": "x", "CLAUDECODE": "1"})
    assert env == {"PATH": "p", "CLAUDE_CODE_FORCE_SESSION_PERSISTENCE": "1"}


def test_open_session_validates_inputs(tmp_path):
    from server.launch import open_session
    for path, sid in [(str(tmp_path), "not-a-uuid"), (str(tmp_path), "x; calc"), (str(tmp_path / "missing"),
                      "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"), ("C:/a;b", "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")]:
        with pytest.raises(ValueError):
            open_session(path, sid)


def test_cmd_fallback_refuses_shell_characters(tmp_path, monkeypatch):
    from server import launch as extra
    launched = []
    monkeypatch.setattr(extra.sys, "platform", "win32")
    monkeypatch.setattr(extra.subprocess, "Popen", lambda argv, env=None: launched.append(argv))
    monkeypatch.setattr(extra.shutil, "which", lambda name: None)  # no Windows Terminal: cmd fallback
    rnd = tmp_path / "R&D"
    rnd.mkdir()
    with pytest.raises(ValueError, match="unsupported characters"):
        extra.open_session(str(rnd), None)
    assert launched == []
    extra.open_session(str(tmp_path), None)  # a normal folder still launches
    assert launched[0][:2] == ["cmd", "/c"] and str(tmp_path) in launched[0]
    monkeypatch.setattr(extra.shutil, "which", lambda name: name)  # Windows Terminal never re-parses the path
    extra.open_session(str(rnd), None)
    assert launched[1][0] == "wt" and str(rnd) in launched[1]


def test_tokens_and_events_endpoints(client, env):
    (env["claude"] / "a").mkdir()
    (env["claude"] / "a" / "s1.jsonl").write_text(assistant_line("t1", env["alpha"]))
    assert wait_for(lambda: client.get("/api/tokens").json() != [])
    rows = client.get("/api/tokens?days=7").json()
    assert rows[0]["project_id"] == "alpha" and rows[0]["tokens"] == 115 and rows[0]["cache_read"] == 1000
    hook(client, env, "PreToolUse", tool_name="Edit", tool_input={"file_path": str(env["alpha"] / "x.py")})
    hook(client, env, "Stop", sid="s2", cwd=env["beta"])
    ev = client.get("/api/events").json()
    assert [e["event"] for e in ev[:2]] == ["Stop", "PreToolUse"]          # newest first
    assert [e["project_id"] for e in client.get("/api/events?project=alpha").json()] == ["alpha"]
    assert len(client.get("/api/events?limit=1").json()) == 1


# --- closed terminal -> idle within ~2 minutes -----------------------------------------------------------------

def _age_sessions(client, seconds):
    ts = (datetime.now(timezone.utc) - timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn = appmod.state["conn"]
    client.portal.call(lambda: (conn.execute("UPDATE sessions SET last_event_at=?", (ts,)), conn.commit()))


def test_closed_process_goes_idle_alive_stays_running(client, env):
    import subprocess, sys
    sessions = env["tmp"] / "sessions"
    sessions.mkdir()
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        (sessions / f"{proc.pid}.json").write_text(json.dumps({"pid": proc.pid, "sessionId": "alive"}))
        (sessions / "123.key").write_text("not json, must be ignored")
        (sessions / "999.json").write_text("{broken")
        hook(client, env, "PreToolUse", sid="alive")
        hook(client, env, "PreToolUse", sid="closed", cwd=env["beta"])
        _age_sessions(client, 120)
        last = {"alpha": "running", "beta": "running"}
        assert client.portal.call(appmod.tick, last) == ["beta"]
        assert client.get("/api/projects/alpha").json()["status"] == "running"
        assert client.get("/api/projects/beta").json()["status"] == "idle"
        proc.kill()
        proc.wait()
        assert client.portal.call(appmod.tick, last) == ["alpha"]
    finally:
        proc.kill()
    hook(client, env, "UserPromptSubmit", sid="closed", cwd=env["beta"])  # a new event revives it
    assert client.get("/api/projects/beta").json()["status"] == "running"


def test_grace_period_and_missing_sessions_dir(client, env):
    hook(client, env, "PreToolUse", sid="fresh")
    last = {"alpha": "running", "beta": "idle"}
    _age_sessions(client, 120)
    assert client.portal.call(appmod.tick, last) == []                # no sessions dir: only the 30-minute rule
    (env["tmp"] / "sessions").mkdir()
    _age_sessions(client, 5)
    assert client.portal.call(appmod.tick, last) == []                # inside the 10 s grace period
    _age_sessions(client, 120)
    assert client.portal.call(appmod.tick, last) == ["alpha"]


def test_open_terminal_without_a_task_is_opened(client, env):
    import subprocess, sys
    sessions = env["tmp"] / "sessions"
    sessions.mkdir()
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        (sessions / f"{proc.pid}.json").write_text(json.dumps({"pid": proc.pid, "sessionId": "s1"}))
        appmod.state.pop("live_cache", None)  # skip the 2 s cache
        hook(client, env, "SessionStart", sid="s1")
        assert client.get("/api/projects/alpha").json()["status"] == "opened"
        hook(client, env, "UserPromptSubmit", sid="s1")
        assert client.get("/api/projects/alpha").json()["status"] == "running"
        hook(client, env, "Stop", sid="s1")
        card = client.get("/api/projects/alpha").json()
        assert (card["status"], card["now"]) == ("opened", None)
    finally:
        proc.kill()
        proc.wait()
    _age_sessions(client, 20)
    last = {"alpha": "opened", "beta": "idle"}
    assert client.portal.call(appmod.tick, last) == ["alpha"]        # terminal closed: idle
    assert client.get("/api/projects/alpha").json()["status"] == "idle"


def test_pid_alive_never_kills():
    import os
    from server.launch import _pid_alive
    assert _pid_alive(os.getpid()) is True
    assert _pid_alive(os.getpid()) is True  # still here: the check did not terminate us
    assert _pid_alive(2_000_000_000) is False


def test_prune_keeps_tables_bounded(tmp_path):
    from server import db
    conn = db.connect(str(tmp_path / "p.db"), [{"id": "a", "path": "C:/a", "group": "personal"}])
    ago = lambda days: db.iso(datetime.now(timezone.utc) - timedelta(days=days))  # noqa: E731
    for sid, days in (("old", 31), ("new", 1)):
        conn.execute("INSERT INTO sessions (session_id, project_id, status, started_at, last_event_at) "
                     "VALUES (?, 'a', 'idle', ?, ?)", (sid, ago(days), ago(days)))
    for mid, days in (("m-old", 91), ("m-new", 89)):
        conn.execute("INSERT INTO token_usage VALUES (?, 's', 'a', 'x', ?, 1, 1, 1, 1, 0)", (mid, ago(days)))
    conn.commit()
    db.prune(conn)
    assert [r[0] for r in conn.execute("SELECT session_id FROM sessions")] == ["new"]
    assert [r[0] for r in conn.execute("SELECT message_id FROM token_usage")] == ["m-new"]
    conn.close()
