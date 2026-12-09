import json
import subprocess
import sys
from pathlib import Path

import pytest

KIT = Path(__file__).resolve().parents[1]
SCRIPT = KIT / "add-project.py"
RULE = (KIT / "CLAUDE-rule.md").read_text(encoding="utf-8").strip()


def run(proj, reg, group="personal", *flags):
    return subprocess.run([sys.executable, str(SCRIPT), str(proj), "--group", group, "--registry", str(reg), *flags],
                          capture_output=True, text=True)


def snapshot(*paths):
    return {p: p.read_bytes() if p.exists() else None for p in paths}


@pytest.fixture
def env(tmp_path):
    proj = tmp_path / "my-proj"
    proj.mkdir()
    return proj, tmp_path / "projects.json"


def test_fresh_project(env):
    proj, reg = env
    assert run(proj, reg).returncode == 0
    assert (proj / "STATUS.md").read_text(encoding="utf-8") == (KIT / "STATUS.template.md").read_text(encoding="utf-8")
    assert (proj / "CLAUDE.md").read_text(encoding="utf-8") == RULE + "\n"
    assert json.loads(reg.read_text()) == [{"id": "my-proj", "path": str(proj.resolve()), "group": "personal"}]


def test_no_setup_only_registers(env):
    proj, reg = env
    assert run(proj, reg, "personal", "--no-setup").returncode == 0
    assert list(proj.iterdir()) == []
    assert json.loads(reg.read_text())[0]["id"] == "my-proj"


def test_run_twice_no_change(env):
    proj, reg = env
    run(proj, reg)
    files = (proj / "STATUS.md", proj / "CLAUDE.md", reg)
    before = snapshot(*files)
    mtimes = [f.stat().st_mtime_ns for f in files]
    assert run(proj, reg).returncode == 0
    assert snapshot(*files) == before
    assert [f.stat().st_mtime_ns for f in files] == mtimes


def test_existing_status_untouched(env):
    proj, reg = env
    (proj / "STATUS.md").write_text("# STATUS\nmine\n", encoding="utf-8")
    run(proj, reg)
    assert (proj / "STATUS.md").read_text(encoding="utf-8") == "# STATUS\nmine\n"


def test_claude_md_present_without_rule(env):
    proj, reg = env
    (proj / "CLAUDE.md").write_text("# Rules\nBe nice.", encoding="utf-8")
    run(proj, reg)
    assert (proj / "CLAUDE.md").read_text(encoding="utf-8") == "# Rules\nBe nice.\n\n" + RULE + "\n"


def test_claude_md_already_has_rule(env):
    proj, reg = env
    text = "# Rules\n" + RULE + "\nmore\n"
    (proj / "CLAUDE.md").write_text(text, encoding="utf-8")
    run(proj, reg)
    assert (proj / "CLAUDE.md").read_text(encoding="utf-8") == text


def test_bad_group_rejected(env):
    proj, reg = env
    r = run(proj, reg, group="hobby")
    assert r.returncode != 0
    assert not (proj / "STATUS.md").exists() and not reg.exists()


def test_missing_path_rejected(tmp_path):
    reg = tmp_path / "projects.json"
    assert run(tmp_path / "nope", reg).returncode != 0
    assert not reg.exists()


def test_registry_keeps_other_entries_and_updates_group(env):
    proj, reg = env
    other = {"id": "other", "path": r"C:\x\other", "group": "professional"}
    reg.write_text(json.dumps([other]), encoding="utf-8")
    run(proj, reg)
    run(proj, reg, group="professional")
    assert json.loads(reg.read_text()) == [other, {"id": "my-proj", "path": str(proj.resolve()), "group": "professional"}]


def test_same_folder_name_elsewhere_is_refused(env, tmp_path):
    proj, reg = env
    other = tmp_path / "elsewhere" / "my-proj"
    other.mkdir(parents=True)
    assert run(proj, reg).returncode == 0
    r = run(other, reg)
    assert r.returncode != 0 and "already used" in r.stderr
    assert [p["path"] for p in json.loads(reg.read_text())] == [str(proj)]
