from server.status_md import parse

EXAMPLE = """# STATUS
## Goal
Voice assistant that runs offline.
## Current step

2/5 — Wake-word listener
## Next steps
- Hook up speech-to-text
some prose that is not a bullet
- Intent router
## Blockers
- none
"""


def test_example(tmp_path):
    f = tmp_path / "STATUS.md"
    f.write_text(EXAMPLE, encoding="utf-8")
    assert parse(f) == {"goal": "Voice assistant that runs offline.", "current": "2/5 — Wake-word listener",
                        "next": ["Hook up speech-to-text", "Intent router"], "blockers": []}


def test_missing_file(tmp_path):
    assert parse(tmp_path / "nope.md") == {"goal": None, "current": None, "next": [], "blockers": []}


def test_missing_sections_and_case(tmp_path):
    f = tmp_path / "STATUS.md"
    f.write_text("## CURRENT STEP\n3/4 — Auto\n## blockers\n- Need samples\n- None\n", encoding="utf-8")
    assert parse(f) == {"goal": None, "current": "3/4 — Auto", "next": [], "blockers": ["Need samples"]}


def test_empty_and_non_utf8(tmp_path):
    f = tmp_path / "STATUS.md"
    f.write_bytes(b"")
    assert parse(f)["current"] is None
    f.write_bytes(b"## Goal\n\xff\xfe bad\n## Next steps\n")
    p = parse(f)
    assert p["goal"] and p["next"] == []
