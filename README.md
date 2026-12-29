# jetbrains-plugin-compat-factory

[![tests](https://github.com/ArtsiomCh/jetbrains-plugin-compat-factory/actions/workflows/tests.yml/badge.svg)](https://github.com/ArtsiomCh/jetbrains-plugin-compat-factory/actions/workflows/tests.yml)

A Python runner that keeps a JetBrains plugin compatible with new IDE builds. For the newest
build on a channel, it widens a supported finite upper build bound if needed, builds, runs the tests and the Plugin Verifier, and
when something breaks, has a coding agent fix it. Reviewers run one full round and can check reported fixes once. The result is a PR that a
human merges, or, when nothing needed changing, a tag that records the build as checked.
If a proposed Kotlin `untilBuild` increase lacks successful verification, the factory
opens or keeps a `[needs human]` draft. Verify that commit before marking it ready.

To run both checks, put `repo` and `exceptions.marketplace_id` in the same entry in the private hub's
[plugin list](plugins.example.yml). A repo alone gets compatibility checks only. The hub
[checks Marketplace exceptions](docs/operations.md#marketplace-exceptions)
after the nightly compatibility runs. It keeps inconclusive diagnoses private.
A reviewed fix needs independent reproduction before the factory can open it ready for human review.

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
| **Coordinator** | suggest the next action, request advice and assess findings | Python enforces the allowed actions, budgets, verification and approval gates |
| **Reviewers** (Claude Code or Codex, one required and one optional) | approve or raise concerns in independent, blind sessions. The coder answers each concern | read-only tools in a clean checkout of the branch |
| **Confirm**, a separate job | ask a fresh reviewer once whether the reported fixes resolve the findings on the exact commit | AI credentials only, no plugin execution. Findings omitted by compute remain undetectable |
| **Hard guards**, plain Python | reject the diff outright: since-build or `failureLevel` changes, CI or agent-config edits, removed or disabled tests | nothing a model says: when they fail, no model review runs, and publishing checks them again outside the agents' job. They are line checks, so they catch the obvious cases and the reviewer covers the rest |
| **Publish**, a separate job | push the recorded commit to a `compat/`, `compat-cleanup/` or opted-in `exception/` branch, open or update its PR, or push a `compat-checked/` tag | runs no plugin code, and refuses any other ref before any remote write. Its token could write more: that rule is the factory's, since private repos on GitHub Free have no branch protection |
| **The maintainer** | the merge; in a local run, also approve or send the fix back with a note | nothing: the factory never merges or pushes to the default branch |

The agents run on subscription logins, not API keys, and are judged on the platform's intent, not
only on a clean verifier run. [What that took](docs/case-study.md), on a real PR.

```mermaid
flowchart LR
    S([new IDE build]) --> D[detect_target]
    D -->|build checked, PR exists or pending| X([done])
    D --> W[prepare_worktree] --> B[bump_versions] --> V[verify<br/>build · test · verifyPlugin]
    V -->|verify-only| X
    V -->|clean, no change| N[no_changes]
    V -->|eligible| C[checkpoint and coordinate]
    C <-->|optional advice and critique| A[blind sessions]
    C --> T[Python checks or safe fallback]
    T -->|fix or answer| F[coder] --> V
    T -->|clean changes| R[guards and one full review] -->|eligible| C
    T -->|local| H{{human_gate}}
    H -->|revise| F
    H -->|approve| P[open_pr]
    T -->|CI| P
    V & R -->|cannot finish on CI| E[escalate]
    C -->|critique incomplete or rejected on CI| E
    C -->|critique incomplete or rejected locally| H
    P & E & N -->|split CI intent| K[confirm eligible fixes once]
    K --> J[publish checks intent and receipt]
```

Simplified: cleanup runs, pausing at a usage limit or the CI job's clock, and handing a paused PR over are in
the [full graph](docs/architecture.md#the-graph).

When enabled, a private hub runs the factory on a nightly schedule for every plugin repo in its `plugins.yml`,
through a GitHub App. **Prepare** selects work, **compute** runs plugin code and agents without a
repository token, **confirm** checks eligible claims and **publish** independently checks the receipt
before clearing a review hold. Unresolved correctness or compatibility findings keep the PR in draft.
A hub is a private
repository holding only the hub workflow and its `plugins.yml`; it pins the plugin, exception and closed PR evaluation workflows
to the same commit as `FACTORY_SHA` on this repository's main. Private, because its run artifacts hold the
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
for both mixed configurations, login requirements and the required workflow pins.

Orchestration runs on `start` and `resume` except for verify-only runs. It defaults to the native
coder. With a custom coder command, select a logged-in provider using `start --orchestrator` or
`FACTORY_ORCHESTRATOR` in the same format. There is no off switch.
The maintainer [enabled the private hub](docs/option-d.md#remaining-batches) on 2026-12-25.
For the public caller's revision, see `FACTORY_SHA` and the `run`, `evaluate` and `exceptions` jobs'
`uses:` references in the [hub workflow](.github/workflows/compat-factory.yml).

To run it every night on your own plugins, set up a hub: a private repository with a copy of the hub
workflow, your `plugins.yml` and a GitHub App. [Set up the hub](docs/operations.md#set-up-the-hub) lists what
you need first and the steps; a coding agent opened in your clone of this repository can do most of them
with you.

## License

[MIT](LICENSE)
