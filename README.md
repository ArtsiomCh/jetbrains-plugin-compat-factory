# jetbrains-plugin-compat-factory

[![tests](https://github.com/ArtsiomCh/jetbrains-plugin-compat-factory/actions/workflows/tests.yml/badge.svg)](https://github.com/ArtsiomCh/jetbrains-plugin-compat-factory/actions/workflows/tests.yml)

A Python runner that keeps a JetBrains plugin compatible with new IDE builds. For the newest
build on a channel, it widens `pluginUntilBuild` if needed, builds, runs the tests and the Plugin Verifier, and
when something breaks, has a coding agent fix it and reviewer agents review the fix, once. The result is a PR that a
human merges, or, when nothing needed changing, a tag that records the build as checked.

## See it work

The first public example is [paparazzi-plugin PR 1](https://github.com/ArtsiomCh/paparazzi-plugin/pull/1), "Compatibility
with 2026.3.1": open on the public fork, not merged. The fix is offered upstream as
[getyourguide/paparazzi-plugin PR 32](https://github.com/getyourguide/paparazzi-plugin/pull/32), not merged yet. A
local run widened `pluginUntilBuild` to `263.*` first; the code fix took three attempts, with the reviewer requesting
changes twice, and a fourth attempt removed a compiler artifact a human flagged at the gate, which changed how the factory stages
and reviews. The Plugin Verifier shows no compatibility errors on 2024.3 or 2026.3.1. One warning per build, about
the missing Kotlin plugin mode, and one deprecated call on 2026.3.1 remain, left alone as out of scope;
[the case study](docs/case-study.md#a-public-one-paparazzi-plugin-pr-1) has the story.

## Who is trusted with what

The design question is not "can an agent fix this" but "what is each party allowed to decide". On CI:

| Party | Decides | Limited by |
|---|---|---|
| **Coder** (Claude Code by default, or Codex) | the fix, in its own git worktree, with the IntelliJ Platform sources of the target and the oldest supported build | a job with no repository token (`permissions: {}`): it can't push or call GitHub's API. It still has network access, and the code it edits runs in that job |
| **Reviewers** (Claude Code or Codex, one required and one optional) | approve or raise concerns, in one round: each in its own fresh read-only session, blind to the other. The coder answers each concern, fixed or declined, and nobody reviews the answer | read-only tools in a clean checkout of the branch. The coder's commit messages reach them marked as data, not instructions; they can still argue, which is why a human merges |
| **Hard guards**, plain Python | reject the diff outright: since-build or `failureLevel` changes, CI or agent-config edits, removed or disabled tests | nothing a model says: when they fail, no model review runs, and publishing checks them again outside the agents' job. They are line checks, so they catch the obvious cases and the reviewer covers the rest |
| **Publish**, a separate job | push the recorded commit to a `compat/` or `compat-cleanup/` branch, open or update its PR, or push a `compat-checked/` tag | runs no plugin code, and refuses any other ref before any remote write. Its token could write more: that rule is the factory's, since private repos on GitHub Free have no branch protection |
| **The maintainer** | the merge; in a local run, also approve or send the fix back with a note | nothing: the factory never merges or pushes to the default branch |

The agents run on subscription logins, not API keys, and are judged on the platform's intent, not
only on a clean verifier run. [What that took](docs/case-study.md), on a real PR.

```mermaid
flowchart LR
    S([new IDE build]) --> D[detect_target]
    D -->|build checked, PR exists or pending| X([done])
    D --> W[prepare_worktree] --> B[bump_versions] --> V[verify<br/>build · test · verifyPlugin]
    V -->|clean, changes, not reviewed yet| R[review, one round<br/>guards + one or two reviewers]
    V -->|clean, nothing committed| N[no_changes<br/>CI: push compat-checked tag]
    V -->|problems or an unanswered round, attempts left| F[fix<br/>coding agent]
    V -->|out of attempts, or target not verified| E[escalate<br/>draft PR]
    F --> V
    R -->|concerns to answer, attempts left| F
    R -->|CI: nothing to answer| P[open_pr<br/>ready, or a held draft]
    V -->|CI: clean after the round| P
    R -->|CI: the reviewer failed| E
    R -->|local| H{{human_gate<br/>local only}}
    V -->|local: clean after the round| H
    H -->|approve| P
    H -->|revise + note| F
```

Simplified: cleanup runs, pausing at a usage limit or the CI job's clock, and handing a paused PR over are in
the [full graph](docs/architecture.md#the-graph).

On CI, one hub repository runs the factory on a nightly schedule for every plugin repo in its `plugins.yml`,
through a GitHub App, as three jobs per plugin: **prepare** (GitHub access, no plugin code), **compute**
(plugin code and agents, no repository token) and **publish** (checked writes only). A hub is a private
repository holding only the hub workflow and its `plugins.yml`; it calls this repository's workflow pinned by
commit, so every run uses code from this repository's main. Private, because its run artifacts hold the
coder's transcripts of private plugin code, and Codex's ChatGPT login is allowed only in private
repositories. In this repository the hub workflow is disabled, and it runs nowhere unless the
`FACTORY_HUB_ENABLED` variable is `true`.

## Docs

Read in this order; each page links to the next level of detail.

- [docs/case-study.md](docs/case-study.md): one real PR, what the first version of the factory got wrong, the rules that came of it, and a public example on a fork.
- [docs/architecture.md](docs/architecture.md): the graph, how a run flows through it, what each module does, where the tests are.
- [docs/option-d.md](docs/option-d.md) tracks the staged implementation and recovery contract.
- [docs/design.md](docs/design.md): how the factory behaves and why, by topic: scope, fixes, review, loops, pausing, CI security.
- [docs/prompts.md](docs/prompts.md): what the agents are told, where each prompt section lives, and how to change one safely.
- [docs/operations.md](docs/operations.md): local runs, setting up the hub, adding a plugin repo, replays, paused PRs, setup checks.
- [docs/gotchas.md](docs/gotchas.md): problems found the hard way, with the fixes.
- [docs/history.md](docs/history.md): the dated decision log, with the incidents behind each decision; [docs/open-items.md](docs/open-items.md): what's open.

The factory was built in a private hub repository, and this repository is its history, rewritten once when
it was published; development continues here since 2026-12-10. Docs written before then speak from the hub's side ("this repository's hub workflow") and
quote the old commit IDs; [docs/commit-map.txt](docs/commit-map.txt) maps them to the ones here.

## Getting started

```bash
pip install -e ".[dev]" && pytest
python run.py start --repo ../my-plugin --verify-only   # needs JAVA_HOME
```

The factory supports github.com repositories over HTTPS or SSH. It uses `origin` if present, otherwise
the only configured remote. With several remotes and no
`origin`, choose one with `--remote NAME`. The base defaults to that repository's GitHub default branch.
Use `--base BRANCH` to override it.

Choose the coder and reviewer independently. For example, to use only Codex with separate sessions:

```bash
python run.py start --repo ../my-plugin --agent codex:gpt-6.2-sol:high --reviewer codex:gpt-6-luna:high --reviewer-second none
```

Either role also accepts `claude:opus:medium`. The hub offers the same choices on manual runs and
through repository variables for scheduled runs. See [Choose agents](docs/operations.md#choose-agents)
for both mixed configurations, login requirements and the workflow pin needed to enable them.

During the [orchestration rollout](docs/option-d.md), `start --orchestrator` and
`FACTORY_ORCHESTRATOR` reserve a provider in the same format. They default to the native coder.
The factory records the choice without starting another agent or requiring another login.

To run it every night on your own plugins, set up a hub: a private repository with a copy of the hub
workflow, your `plugins.yml` and a GitHub App. [Set up the hub](docs/operations.md#set-up-the-hub) lists what
you need first and the steps; a coding agent opened in your clone of this repository can do most of them
with you.

## License

[MIT](LICENSE)
