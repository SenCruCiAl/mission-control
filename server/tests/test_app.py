import json
import time
from datetime import datetime, timedelta, timezone

import pytest

from server import app as appmod

CARD_KEYS = {"id", "group", "path", "status", "session_id", "last_event_at", "waiting_on", "step", "editing",
             "subagents", "tokens_today", "cache_read_today", "context_pct", "resume_command"}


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
    assert c["session_id"] is c["last_event_at"] is c["context_pct"] is c["resume_command"] is None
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
    c = hook(client, env, "Notification", message="Claude needs your permission to use Bash")
    assert c["status"] == "needs_you" and c["waiting_on"] == "Claude needs your permission to use Bash"
    c = hook(client, env, "PreToolUse", tool_name="Bash")
    assert c["status"] == "running" and c["waiting_on"] is None


def test_unknown_event_keeps_status(client, env):
    hook(client, env, "UserPromptSubmit")
    assert hook(client, env, "SomeFutureEvent", extra_field={"a": 1})["status"] == "running"


def test_project_status_most_urgent(client, env):
    hook(client, env, "Stop", sid="a")
    hook(client, env, "UserPromptSubmit", sid="b")
    assert client.get("/api/projects/alpha").json()["status"] == "running"
    c = hook(client, env, "Notification", sid="c", message="waiting")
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
    hook(client, env, "SubagentStart", agent_id="a1", agent_type="test-runner")
    hook(client, env, "SubagentStart", agent_id="a2", agent_type="Explore")
    c = hook(client, env, "SubagentStop", agent_id="a1", agent_type="test-runner")
    assert c["subagents"] == [{"agent_id": "a2", "agent_type": "Explore"}]
    hook(client, env, "Stop")
    assert hook(client, env, "UserPromptSubmit")["subagents"] == []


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
        hook(client, env, "Notification", message="hi")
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
