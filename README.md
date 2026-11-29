# plugin-compat-factory

A LangGraph "software factory" that keeps a JetBrains plugin compatible with each new IDE build.
When a new build ships, it widens `pluginUntilBuild`, builds, runs tests and the Plugin Verifier,
has a coding agent fix whatever broke, reviews the change independently, and opens a PR that you merge.

**Status (2026-11-27):** live in TerminaLinker's and ga_helper's CI, daily at 22:17 UTC; a day with no new build ends
after a ~30 s detect step. Claude codes and Codex reviews, on a ChatGPT login of CI's own. A manual
`also_fix=deprecated` run opened TerminaLinker PR 1, merged only after a human rework (c2aa83e): the
agent had swapped a deprecated API for the same behaviour under another name. Since then both agents read
the IntelliJ sources and are judged on the platform's intent; a CI replay of PR 1 with the Codex reviewer
matched the rework where earlier replays fell short, but escalated (item W). ga_helper's first full
run fixed its 2023.3 break in one attempt, then strayed into unrequested cleanup and escalated; since runs
stay on their task, its rerun opened ga_helper PR 2, a 6-line fix approved in 35 minutes (2026-11-27).
Runs log their token usage, and a new PR mentions the repo owner. Not yet exercised: CI's first login
refresh. Open items:
[docs/decisions.md](docs/decisions.md#open-items-2026-11-20).

```mermaid
flowchart LR
    S([new IDE build]) --> D[detect_target]
    D -->|build checked, PR exists or pending| X([done])
    D --> W[prepare_worktree] --> B[bump_versions] --> V[verify<br/>build · test · verifyPlugin]
    V -->|clean| R[review<br/>guards + reviewer model]
    V -->|clean, nothing committed| N[no_changes<br/>CI: push compat-checked tag]
    V -->|--also-fix: nothing to fix or no progress| G([cleanup_done])
    V -->|target build not verified| E
    V -->|problems, attempts left| F[fix<br/>coding agent]
    V -->|out of attempts| E[escalate<br/>draft PR]
    F --> V
    F -->|usage limit, nothing to ship| U([agent_unavailable])
    V -->|CI: coder at its usage limit| Z([pause<br/>labelled draft; a nightly run resumes it])
    R -->|concerns, attempts left| F
    R -->|CI: reviewer failed| E
    R -->|CI: reviewer at its usage limit| Z
    R --> H{{human_gate<br/>interrupt; CI skips it}}
    H -->|approve| P[open_pr]
    H -->|revise + note| F
    H -->|retry_review| R
    H -->|reject| X
```

## Architecture

- [factory/graph.py](factory/graph.py) wires the nodes; [factory/routes.py](factory/routes.py) holds the routing as pure functions.
- [factory/nodes.py](factory/nodes.py): the steps above. [factory/repo_ops.py](factory/repo_ops.py): deterministic parts (version bump, verifier parsing, guards, git, processes).
- [factory/agents.py](factory/agents.py): the coding agent and reviewer CLIs (`claude -p`, `codex exec`). [factory/quota.py](factory/quota.py): their usage-limit readings and the switch to cheaper models. [factory/pause.py](factory/pause.py): the state of work paused at a limit. [factory/platform_sources.py](factory/platform_sources.py): the IntelliJ sources both read. [factory/codex_login.py](factory/codex_login.py): CI's Codex login.
- [run.py](run.py): local runner with SQLite checkpoints. [templates/compat-factory.yml](templates/compat-factory.yml): the daily workflow each plugin repo copies.

## Key decisions

Deterministic work stays in plain Python; agents are wrapped CLIs on subscriptions; the reviewer and hard
guards are independent of the coder; every new build is checked and recorded per build; in CI Claude codes
and Codex reviews, on a login of its own that the workflow refreshes and saves back. Details and the why: [docs/decisions.md](docs/decisions.md).

## Docs

- [docs/decisions.md](docs/decisions.md): design choices, dated decision log, open items, ideas.
- [docs/operations.md](docs/operations.md): local runs, setting up a plugin repo, deploy options, setup checks.
- [docs/gotchas.md](docs/gotchas.md): problems found the hard way, with the fixes.

## Getting started

```bash
pip install -e ".[dev]" && pytest
python run.py start --repo ../terminalinker --base master --verify-only   # needs JAVA_HOME
```
