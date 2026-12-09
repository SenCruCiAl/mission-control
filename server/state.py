"""The server's shared state (filled in by app.lifespan) and the small path helpers every module uses."""

state: dict = {}


def _s(v):
    return v if isinstance(v, str) else None


def _norm(p: str) -> str:
    return p.replace("\\", "/").rstrip("/")


def _rel(file_path: str, project_path: str) -> str:
    f, p = file_path.replace("\\", "/"), _norm(project_path)
    return f[len(p) + 1:] if f.lower().startswith(p.lower() + "/") else f


def match_project(cwd) -> dict | None:
    """Project whose path equals cwd or contains it (case-insensitive, \\ == /). Deepest wins."""
    if not isinstance(cwd, str) or not cwd:
        return None
    c = _norm(cwd).lower()
    hits = [p for p in state["projects"] if c == _norm(p["path"]).lower() or c.startswith(_norm(p["path"]).lower() + "/")]
    return max(hits, key=lambda p: len(_norm(p["path"])), default=None)
