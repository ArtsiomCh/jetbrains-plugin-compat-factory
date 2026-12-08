Read README.md first; the docs map is there. Also docs/history.md (status and the dated decision log with its
incidents) and docs/open-items.md (open items and ideas).

- Tests: `.venv\Scripts\python.exe -m pytest` (Python 3.12 venv made with uv; the system Python is 3.9).
- A full `run.py start` or a CI run can push branches, tags and PRs to a plugin repo. Ask before starting one, and prefer `--verify-only` to check things.
- CI runs from this repo's hub workflow (`.github/workflows/compat-factory.yml`, `compat-plugin.yml`) since 2026-12-02. A hub dispatch, like a full run, can push branches, tags and PRs to plugin repos.
- Local runs need `JAVA_HOME` set to a JDK the plugin builds with.
- A change to how the factory behaves updates docs/design.md (and docs/architecture.md when a flow or module changes) in the same commit, and adds a dated entry to docs/history.md. design.md states current rules; history.md keeps why they changed.
- This repo's history is public, rewritten, as ArtsiomCh/jetbrains-plugin-compat-factory: every file except plugins.yml and export/ (export/README.md; export/manifest.txt says which files). Plugin repo names, their PR numbers, commits and run IDs may appear anywhere. No tracked file or commit message gives a plugin's private internals, the maintainer's time zone, a login's expiry time, this repo's own name, local paths, or personal or machine details. `.venv\Scripts\python.exe export/check.py --worktree` checks the files; commit messages are checked when they reach the public repository. A new file under factory/, tests/ or docs/ is public by default; a new file elsewhere needs a + or - line in the manifest. Until development moves to the public repository, public changes go there by cherry-pick.
