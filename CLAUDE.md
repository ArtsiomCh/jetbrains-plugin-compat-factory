Read README.md first; the docs map is there. Private docs, not linked from the public pages: docs/history.md
(status and the dated decision log with its incidents) and docs/open-items.md (open items and ideas).

- Tests: `.venv\Scripts\python.exe -m pytest` (Python 3.12 venv made with uv; the system Python is 3.9).
- A full `run.py start` or a CI run can push branches, tags and PRs to a plugin repo. Ask before starting one, and prefer `--verify-only` to check things.
- CI runs from this repo's hub workflow (`.github/workflows/compat-factory.yml`, `compat-plugin.yml`) since 2026-12-02. The plugin repos' copies of `templates/compat-factory.yml` are disabled and get deleted (docs/open-items.md, AE): leave them alone unless a rollback re-enables them. A hub dispatch, like a full run, can push branches, tags and PRs to plugin repos.
- Local runs need `JAVA_HOME` set to a JDK the plugin builds with.
- A change to how the factory behaves updates docs/design.md (and docs/architecture.md when a flow or module changes) in the same commit, and adds a dated entry to docs/history.md. design.md states current rules; history.md keeps why they changed.
- A public copy of this repo is exported later (export/README.md; export/manifest.txt says which files). Public files (code, tests, prompts, the public docs) give only generic reasons: no private plugin repo names, their PR numbers, commits or run IDs, and no personal or machine details. Those go to docs/history.md or docs/open-items.md. `.venv\Scripts\python.exe export/check.py --worktree` checks it. A new file under factory/ or tests/ is public by default; a new file elsewhere needs a + or - line in the manifest.
