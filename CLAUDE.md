Read README.md first; the docs map is there.

- Tests: `.venv\Scripts\python.exe -m pytest` (Python 3.12 venv made with uv; the system Python is 3.9).
- A full `run.py start` or a CI run can push branches, tags and PRs to a plugin repo. Ask before starting one, and prefer `--verify-only` to check things.
- `templates/compat-factory.yml` has copies in plugin repos (`.github/workflows/compat-factory.yml`); when you change the template, update the copies too.
- Local runs need `JAVA_HOME` set to a JDK the plugin builds with.
