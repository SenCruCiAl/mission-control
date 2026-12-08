import json
from pathlib import Path

import pytest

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
    monkeypatch.setenv("MC_SESSIONS_DIR", str(tmp_path / "sessions"))  # absent unless a test creates it
    return {"alpha": alpha, "beta": beta, "claude": claude, "tmp": tmp_path}


@pytest.fixture
def client(env):
    from fastapi.testclient import TestClient
    from server.app import app
    with TestClient(app) as c:
        yield c
