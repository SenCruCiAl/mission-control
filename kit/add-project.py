"""Add a project to Mission Control: STATUS.md, CLAUDE.md rule, projects.json entry. Idempotent."""
import argparse
import json
import sys
from pathlib import Path

KIT = Path(__file__).resolve().parent


def norm(p):
    return str(p).replace("/", "\\").rstrip("\\").lower()


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("path")
    ap.add_argument("--group", required=True, choices=["personal", "professional"])
    ap.add_argument("--registry", default=str(KIT.parent / "projects.json"))
    a = ap.parse_args(argv)

    proj = Path(a.path).resolve()
    if not proj.is_dir():
        sys.exit(f"not a directory: {proj}")

    status = proj / "STATUS.md"
    if not status.exists():
        status.write_text((KIT / "STATUS.template.md").read_text(encoding="utf-8"), encoding="utf-8")

    rule = (KIT / "CLAUDE-rule.md").read_text(encoding="utf-8").strip()
    claude = proj / "CLAUDE.md"
    text = claude.read_text(encoding="utf-8") if claude.exists() else ""
    if rule not in text:
        sep = "" if not text or text.endswith("\n\n") else ("\n" if text.endswith("\n") else "\n\n")
        claude.write_text(text + sep + rule + "\n", encoding="utf-8")

    reg = Path(a.registry)
    projects = json.loads(reg.read_text(encoding="utf-8")) if reg.exists() else []
    entry = {"id": proj.name, "path": str(proj), "group": a.group}
    clash = next((p for p in projects if p.get("id") == entry["id"] and norm(p.get("path", "")) != norm(proj)), None)
    if clash:  # two folders with the same name: never silently replace the other project
        sys.exit(f"error: id '{entry['id']}' is already used by {clash['path']}; rename one of the folders")
    # same folder = same project; update it in place
    i = next((i for i, p in enumerate(projects) if norm(p.get("path", "")) == norm(proj)), None)
    if i is None:
        projects.append(entry)
    elif projects[i] != entry:
        projects[i] = entry
    else:
        return
    reg.write_text(json.dumps(projects, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
