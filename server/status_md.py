from pathlib import Path


def parse(path: Path) -> dict:
    """STATUS.md -> {"goal","current","next","blockers"} (contract §6). Never raises."""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    sections: dict[str, list[str]] = {}
    cur = None
    for line in text.splitlines():
        if line.startswith("## "):
            cur = sections.setdefault(line[3:].strip().lower(), [])
        elif cur is not None:
            cur.append(line.strip())

    def first(name):
        return next((l for l in sections.get(name, []) if l), None)

    def bullets(name):
        items = [l[2:].strip() for l in sections.get(name, []) if l.startswith("- ")]
        return [i for i in items if i and i.lower() != "none"]

    return {"goal": first("goal"), "current": first("current step"),
            "next": bullets("next steps"), "blockers": bullets("blockers")}
