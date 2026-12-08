Read README.md first; the docs map is there. Also docs/history.md (status and the dated decision log with its
incidents) and docs/open-items.md (open items and ideas).

- Tests: `pip install -e ".[dev]"`, then `pytest` (Python 3.11+).
- A full `run.py start` or a hub dispatch can push branches, tags and PRs to a plugin repo. Ask before starting one, and prefer `--verify-only` to check things.
- The hub workflow (`.github/workflows/compat-factory.yml`, `compat-plugin.yml`) is disabled in this repository and runs only where `FACTORY_HUB_ENABLED` is `true`; a hub runs from its own copy (docs/operations.md).
- Local runs need `JAVA_HOME` set to a JDK the plugin builds with.
- A change to how the factory behaves updates docs/design.md (and docs/architecture.md when a flow or module changes) in the same commit, and adds a dated entry to docs/history.md. design.md states current rules; history.md keeps why they changed.
- Docs written before the history was rewritten speak from the private hub's side and quote old commit IDs; docs/commit-map.txt maps them.
