import asyncio
from pathlib import Path

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer


class _Handler(FileSystemEventHandler):
    def __init__(self, loop: asyncio.AbstractEventLoop, queue: asyncio.Queue):
        self.loop, self.queue = loop, queue

    def on_any_event(self, event):
        if event.is_directory:
            return
        for p in (event.src_path, getattr(event, "dest_path", "")):
            if p and (p.endswith(".jsonl") or Path(p).name == "STATUS.md"):
                # no parsing, no DB here: only hand the path to the event loop
                self.loop.call_soon_threadsafe(self.queue.put_nowait, p)


def watch(obs: Observer, path: str) -> None:
    """Start watching one more project folder (STATUS.md) on a running observer."""
    if Path(path).is_dir():
        obs.schedule(obs.mc_handler, path, recursive=False)


def start(loop, queue, project_paths: list[str], claude_dir: Path) -> Observer:
    obs = Observer()
    handler = obs.mc_handler = _Handler(loop, queue)
    for p in project_paths:
        if Path(p).is_dir():
            obs.schedule(handler, p, recursive=False)
    if claude_dir.is_dir():
        obs.schedule(handler, str(claude_dir), recursive=True)
    obs.start()
    return obs
