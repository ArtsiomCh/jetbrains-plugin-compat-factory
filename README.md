# plugin-compat-factory

A LangGraph "software factory" that keeps a JetBrains plugin compatible with each new IDE build.
When a new build ships, it widens `pluginUntilBuild`, builds, runs tests and the Plugin Verifier,
has a coding agent fix whatever broke, reviews the change independently, and opens a PR that you merge.
It runs nightly from this repository's GitHub Actions for every plugin repo listed in `plugins.yml`, with a
GitHub App installed on them, or locally with a checkpointed human gate.

```mermaid
flowchart LR
    S([new IDE build]) --> D[detect_target]
    D -->|build checked, PR exists or pending| X([done])
    D --> W[prepare_worktree] --> B[bump_versions] --> V[verify<br/>build · test · verifyPlugin]
    V -->|clean| R[review<br/>guards + reviewer model]
    V -->|clean, nothing committed| N[no_changes<br/>CI: push compat-checked tag]
    V -->|problems, attempts left| F[fix<br/>coding agent]
    V -->|out of attempts, or target not verified| E[escalate<br/>draft PR]
    F --> V
    R -->|concerns, attempts left, not stalled| F
    R -->|CI: approved| P[open_pr]
    R -->|CI: out of attempts, stalled, or the reviewer failed| E
    R --> H{{human_gate<br/>local only}}
    H -->|approve| P
    H -->|revise + note| F
```

Simplified: cleanup runs, pausing at a usage limit or the CI job's clock, and handing a paused PR over are in
the [full graph](docs/architecture.md#the-graph).

Claude Code codes and Codex reviews (both on their own subscription logins), with hard guards the coder
can't argue with. Both agents read the IntelliJ Platform sources of the target and the oldest supported build,
so fixes follow the platform's intent, not just a clean verifier run.

## Docs

Read in this order; each page links to the next level of detail.

- [docs/architecture.md](docs/architecture.md): the graph, how a run flows through it, what each module does, where the tests are.
- [docs/design.md](docs/design.md): how the factory behaves and why, by topic: scope, fixes, review, loops, pausing, CI security.
- [docs/prompts.md](docs/prompts.md): what the agents are told, where each prompt section lives, and how to change one safely.
- [docs/operations.md](docs/operations.md): local runs, setting up the hub, adding a plugin repo, replays, paused PRs, setup checks.
- [docs/gotchas.md](docs/gotchas.md): problems found the hard way, with the fixes.

## Getting started

```bash
pip install -e ".[dev]" && pytest
python run.py start --repo ../my-plugin --base main --verify-only   # needs JAVA_HOME
```
