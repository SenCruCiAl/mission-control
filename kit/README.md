# STATUS kit

Add a project to Mission Control (safe to run again, changes nothing the second time):

    python kit/add_project.py C:\path\to\project --group personal|professional

It creates `STATUS.md` from `STATUS.template.md` if missing (never overwrites),
appends the rule in `CLAUDE-rule.md` to the project's `CLAUDE.md` if not there,
and adds/updates the entry in `projects.json` (repo root; `--registry PATH` to override).
Then fill in the project's STATUS.md. Tests: `python -m pytest kit/tests`.
