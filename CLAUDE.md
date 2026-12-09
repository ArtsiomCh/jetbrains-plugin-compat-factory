Read README.md first; the docs map is there. docs/history.md (the dated decision log with its incidents) and
docs/open-items.md (open items and ideas) are the original maintainer's; the plugins they name aren't the user's.

- Tests: `pip install -e ".[dev]"`, then `pytest` (Python 3.11+).
- A full `run.py start` or a hub dispatch can push branches, tags and PRs to a plugin repo. Ask before starting one, and prefer `--verify-only` to check things.
- The hub workflow (`.github/workflows/compat-factory.yml`, `compat-plugin.yml`) runs only where `FACTORY_HUB_ENABLED` is `true`, and refuses to run in a repository that isn't private. A hub is a separate private repository holding only a copy of `compat-factory.yml` and its `plugins.yml`; it calls this repository's `compat-plugin.yml` pinned by commit. Never this repository, a fork or a copy of it.
- Setting up a hub for the user: follow docs/operations.md in this order: "What you need first", "Set up the hub" steps 1-7, "Add a plugin repo" steps 1-4 (each dispatch with `FACTORY_HUB_ENABLED` set only for it), then "Set up the hub" step 8. The user creates and installs the GitHub App in the browser, and runs `claude setup-token` and `codex login` themselves; never ask for those values in chat, never print or log them, and pass them to `gh secret set` only from a file, never with `--body`. Ask before each write: creating the repository, environments, secrets, variables, pushes and workflow runs. If the step 5 check lets a job run, stop and tell the user.
- Local runs need `JAVA_HOME` set to a JDK the plugin builds with.
- A change to how the factory behaves updates docs/design.md (and docs/architecture.md when a flow or module changes) in the same commit, and adds a dated entry to docs/history.md. design.md states current rules; history.md keeps why they changed.
- Docs written before the history was rewritten speak from the private hub's side and quote old commit IDs; docs/commit-map.txt maps them.
