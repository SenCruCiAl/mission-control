import json
import sys
import types
from pathlib import Path

import pytest

try:
    import server.tokens.reader  # noqa: F401  (real module, once feat/tokens is merged)
except ImportError:
    # Minimal stand-in for contract §5 so the backend can be tested on its own branch.
    def _assistant_lines(path):
        try:
            lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []
        out = []
        for line in lines:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if d.get("type") == "assistant":
                out.append(d)
        return out

    def read_usage(jsonl_path):
        rows = {}
        for d in _assistant_lines(jsonl_path):
            m, u = d["message"], d["message"].get("usage", {})
            rows[m["id"]] = {
                "message_id": m["id"], "session_id": d.get("sessionId"), "cwd": d.get("cwd"),
                "model": m.get("model"), "ts": d.get("timestamp"),
                "input": u.get("input_tokens", 0), "output": u.get("output_tokens", 0),
                "cache_read": u.get("cache_read_input_tokens", 0),
                "cache_creation": u.get("cache_creation_input_tokens", 0),
                "is_subagent": "subagents" in Path(jsonl_path).parts,
            }
        return list(rows.values())

    def context_used(jsonl_path):
        lines = _assistant_lines(jsonl_path)
        if not lines:
            return None
        u = lines[-1]["message"].get("usage", {})
        used = u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0) + u.get("cache_creation_input_tokens", 0)
        window = 1_000_000 if used > 200_000 else 200_000
        return {"used": used, "window": window, "pct": min(100, round(used * 100 / window))}

    tokens = types.ModuleType("server.tokens")
    tokens.__path__ = []
    reader = types.ModuleType("server.tokens.reader")
    reader.read_usage, reader.context_used = read_usage, context_used
    tokens.reader = reader
    sys.modules["server.tokens"], sys.modules["server.tokens.reader"] = tokens, reader


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Two projects + empty claude dir + tmp DB; returns a dict of paths."""
    alpha = tmp_path / "Projects" / "alpha"
    beta = tmp_path / "Projects" / "beta"
    alpha.mkdir(parents=True)
    beta.mkdir(parents=True)
    claude = tmp_path / "claude-projects"
    claude.mkdir()
    projects = [{"id": "alpha", "path": str(alpha), "group": "personal"},
                {"id": "beta", "path": str(beta), "group": "professional"}]
    pj = tmp_path / "projects.json"
    pj.write_text(json.dumps(projects), encoding="utf-8")
    monkeypatch.setenv("MC_PROJECTS", str(pj))
    monkeypatch.setenv("MC_DB", str(tmp_path / "mc.db"))
    monkeypatch.setenv("MC_CLAUDE_DIR", str(claude))
    return {"alpha": alpha, "beta": beta, "claude": claude, "tmp": tmp_path}


@pytest.fixture
def client(env):
    from fastapi.testclient import TestClient
    from server.app import app
    with TestClient(app) as c:
        yield c
