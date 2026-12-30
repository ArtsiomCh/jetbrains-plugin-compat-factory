# Architecture

How the code is laid out and how a run moves through it. Why each rule exists: [design.md](design.md).
The graph's fields and edges are defined once, in [state.py](../factory/state.py) and
[graph.py](../factory/graph.py); this page doesn't copy them.

## Exception path

The hub's second matrix calls [exceptions.yml](../.github/workflows/exceptions.yml) after both
compatibility jobs finish. Its inventory job reads the default branch's package declarations,
tags, first-parent release history and all PR heads with a read-only App token. The hub maps
`MARKETPLACE_TOKEN` to the declared exception workflow secret. Only the retrieve job names
`factory-marketplace` and exposes the token to its collect step.
[marketplace.py](../factory/marketplace.py) follows the trace redirect, parses the
root cause and filters frames. [exceptions.py](../factory/exceptions.py) groups reports, updates
the private hub issue and selects one group. Its reusable call to `compat-plugin.yml` uses the
same commit and a distinct artifact key.

Inventory and preparation share release discovery in `exceptions.py`. Git batch reads peel tags
and inspect version metadata on both sides of first-parent changes without executing scripts.
Inventory lists ambiguous versions in its private summary and excludes them from selection.
[exception_sources.py](../factory/exception_sources.py) classifies paths for package discovery,
source matching and the publish guard. Retrieval normalizes the [direct empty-index 404](design.md#marketplace-exception-policy)
to an empty array. An empty Marketplace index skips resolved titles and
trace requests and returns a complete poll with no groups. Preparation rechecks
PR history and inferred commits against the fetched base, resolves IDEA release builds through
the release feed and includes bounded source excerpts from the release and current base. The extractor
looks for method and constructor declarations, including common Kotlin synthetic frame names,
and labels file excerpts when it cannot locate a declaration. A single named linkage frame
requires a unique declaration in the matching owner on both sides. The strict extractor and
release lookup mask comments and strings before checking scope. Early exits record a fixed
reason in run history and the private summary. Publish enforces draft status for inferred releases
using the trusted preparation record. The prepared
runner starts at verification. A clean baseline routes to investigation. Each staged change
becomes one fixed commit on the prepared base before verification, orchestration and review.
For confirmation, the private bundle can carry the reviewed sibling under a separate ref.
Only the final candidate is eligible for the PR. Compute and publish share a raw Git diff check
for source paths, modes and blob changes. Publication rechecks the exact commit object.
Other terminal routes become a private diagnosis. Confirmation and [regression.py](../factory/regression.py)
run separately from the same preparation and candidate artifacts. Publish validates both outcomes
and reconstructs the PR text. The compatibility evaluator recognizes only compatibility branches.

## The graph

[routes.py](../factory/routes.py) chooses the next node. The diagram groups equivalent
routes. Only eligible verify and review results pass through coordination.

`Runner.run` applies one node update at a time. History and timeline append in order.
Other fields replace their prior values. Preparation stops before the bump and compute
seeds a fresh runner with the prepared state. Verify-only ends after verification. In CI it
uses a read-only App token in prepare and skips the publish job.
A local gate returns control to the CLI. A saved decision continues through the same
routes as an interactive one. See [recovery boundaries](design.md#recovery-boundaries).

```mermaid
flowchart TD
    S([start]) --> D[detect_target]
    D -->|build handled, or nothing due| DONE([done])
    D -->|paused draft to give up| HO([hand_over])
    D --> W[prepare_worktree]
    W -->|resumed PR pushed to, or base conflicts| HO
    W --> B[bump_versions] --> V[verify]
    V -->|verify-only| DONE
    V -->|clean, nothing committed| NC([no_changes])
    V -->|cleanup: no progress| CD([cleanup_done])
    V -->|unverified target, or out of attempts| E([escalate])
    V & R -->|eligible| C[coordinate at saved HEAD]
    C <-->|inspect or request blind advice and critique| A[bounded evidence and proposals]
    C -->|authorized or safe fallback| T[Python route]
    C -->|incomplete or rejected critique: CI| E
    C -->|incomplete or rejected critique: local| G{{human_gate}}
    V & R -->|other continuing routes| T
    T -->|clean changes, no round yet| R[review]
    T -->|fix or answer| F[fix] --> V
    F -->|coder at its limit, nothing to ship| AU([agent_unavailable])
    T -->|finish locally| G
    T -->|finish on CI| P([open_pr])
    R -->|CI: reviewer failed, or guards and out of attempts| E
    G -->|approve| P
    G -->|revise + note: fix, verify, back here| F
    G -->|retry_review: a new round| R
    G -->|reject| DONE
    P -->|local: commit or destination refused| G
    V & R -.->|CI: usage limit or job time, work on the branch| PA([pause])
    F -.->|CI: job time, or usage limit without a new commit| PA
    V & F & R -.->|job time, nothing worth a PR| OT([out_of_time])
    V & F & R -.->|resumed run ending without a PR| HO
    P & E & NC & PA & HO -.->|split compute intent| K[confirm eligible claims once]
    K --> J[publish validates intent and any receipt]
```

Terminal nodes set `status` and, where something is published, `pr_url`; with `--intent`, the publishing ones
set `publish_pending` and `run.py publish` reports the final status and URL. `run.py` maps statuses to exit
codes (0 done, 1 `goal_not_met` / `agent_unavailable` / `out_of_time` / `verify_problems`, 2
`setup_error` / `publish_refused`).

## Flows

**Detect.** `detect_target` accepts only github.com over HTTPS or SSH. It checks a hosted URL before cloning
and saves the remote name, repository identity and base branch in the checkpoint. Hosted threads keep the
URL so detection can rebuild a missing cache with the saved remote name. A local thread keeps its explicit checkout path.
It asks GitHub for the default branch when the caller omits the base. It picks the latest build on the channel (or `--target-build`), skipped
when its tag or a PR from its branch exists or a same-version compat PR is open ([Targets](design.md#targets-every-new-build-recorded-per-build)).
A cleanup run (`also_fix`) uses its own branch prefix and skips only an open cleanup PR. With nothing new and
`resume_mode` set, it picks a paused draft instead (`_pick_paused`).
`run.py detect` runs the same node alone: a preview of what a run would pick.

**Prepare and bump.** `run.py` holds a per-repository OS lock across preparation and
execution. Resume reloads the snapshot under the lock and checks the worktree root,
Git directory and common repository against the local paths and file IDs saved by
`Runner.prepared`. CI captures them after materialization on each machine.
`prepare_worktree` checks for conflicting local tracking refs before fetching
the base and, if present, the factory branch without pruning unrelated tracking refs.
An empty worktree directory can be reused. Before removing a previous checkout, preparation
checks ignored files too. `remove_worktree` uses the same nested repository scan as
prepared CI, then leaves the final removal check to Git without forcing it.
The scan checks for `.git` files and directories and for bare repositories by
their `HEAD`, `objects` and `refs` layout regardless of the directory name.
It makes a fresh git worktree next to the plugin repo
(`.compat-worktrees/<repo>-[cleanup-]<build>`) from `refs/remotes/<remote>/<base>`, or, when resuming, from the paused PR's
head, merging a moved base in. `bump_versions` can widen a finite `pluginUntilBuild` in
`gradle.properties` or a supported literal `untilBuild` in the root `build.gradle.kts`.
An explicit platform override updates `platformVersion`. The runner commits changes in the worktree.
[gradle_bound.py](../factory/gradle_bound.py) recognizes a direct Kotlin assignment or literal
setter and checks the committed upper bound against the base and target branch. Before
recording or executing a write, `publish_intent` makes an unverified increase a
`[needs human]` draft. A retry checks that a matching PR still carries the warning and is a draft.

**The fix loop.** `verify` runs `./gradlew buildPlugin test verifyPlugin` (or `verify_cmd`) with the target
in `compatFactoryTargetIde`, parses the verifier reports into `problems`, and for a cleanup run counts the
goal usages (`goal_baseline`, `goal_prev`, `goal_count`).
[gradle_target.py](../factory/gradle_target.py) supplies a temporary Gradle init script outside
the worktree for explicit IDEA verifier lists with literal or provider versions. The runner checks checkout identity
across verification and matches the verdict to the saved HEAD. After a completed build
leaves edits, `Runner.after_verification` restores and rechecks the disposable prepared
worktree before routing. The runner saves a successful scan for existing nested
repositories with the checkout identity before the first verify or fix. Only this
prepared checkout can clean new nested repositories after a build or on worker
discard. Both paths recheck identity before cleanup and leave ignored files and
build output alone. Local runs save the next step and stop with the files intact.
Verify-only ends with its verdict. `fix` calls `coder_spec`, which uses the state
and the `FACTORY_AGENT` and `FACTORY_AGENT_RETRY` settings without side effects. It selects
`FACTORY_AGENT_RETRY` when configured and an earlier attempt exists, after a failed build or verify or
a revise. Otherwise it selects `FACTORY_AGENT`. `fix` reads the coder's quota, downloads platform sources,
builds the prompt (`agents.build_fix_prompt`) and runs the coder (`agents.run_coding_agent`).
It then reads the message, notes, leftovers and answers files the coder wrote, and commits one attempt or
discards it; it counts the attempt launched, and charged unless a usage limit stopped it and its edits were
discarded. `verify` adds the guards' findings (`branch_guards`) as blocking problems, so the loop repairs them
too.

**The review round.** Once the loop is clean, `review` checks the guards again and runs one round: the
required reviewer (`_pick_reviewer`: `FACTORY_REVIEWER`, or its fallback near a quota limit) and, when
`_pick_second` finds room in its quota, `FACTORY_REVIEWER_SECOND`, in parallel threads
(`agents.run_reviewer`), each in its own clean checkout. It numbers the concerns across both reviews and
keeps the round in `review` and `reviewed_sha`. When concerns remain and budget permits, the routes send one attempt to answer them
(`routes.owes_answer`; `fix` stores `answers`), verify again, repair within the attempts left, and finish:
`open_pr` on CI, `human_gate` locally. `routes.removal_round` ends a cleanup's removal attempts at the round.

**Gate and publish.** Locally, `human_gate` interrupts with the diffstat, the round's list (`_review_lines`)
and why CI would hold the PR (`held_reason`); `run.py resume` answers it. An explicit
rejection at that gate goes straight to `done` without checking the remote or worktree.
Plain resume can finish that saved rejection at `done` if no write is pending.
On CI (`auto_gate`) a
finished run goes straight to `open_pr`, which opens it ready or, with a `held_reason`, as a draft
(`held_as_draft`). A local ready PR whose commit fails the guards goes from `open_pr` back to `human_gate`,
unpublished. `open_pr` and `escalate` push the branch with a lease and open a PR (escalations as drafts); the
body comes from `_pr_body` (the round with each concern's reviewer, kind and answer, the commits after it,
usages removed and left, the factory log). `no_changes` pushes the `compat-checked/<build>` tag on CI. Each of
these nodes, `pause` and `hand_over` describe their GitHub write as a `publish.Intent`, which `_publish`
carries out ([publish.py](../factory/publish.py)) or, in a run continued from `prepare` with `--intent`, records for `run.py publish`.
Each invocation reconciles the checked intent with GitHub before writing, including the
first attempt in a fresh publish job.

**Trusted confirmation.** In split CI, `open_pr` records a proposed write. Between
compute and publish, `confirm` uses the pinned factory and the reviewer login, with
no plugin execution or publisher credentials. A fresh reviewer checks eligible
reported fixes once against the exact revision. [confirmation.py](../factory/confirmation.py)
requires a complete answer for each claim and confirmation of every holding claim.
The receipt travels as a job output, outside compute's artifacts. The publisher
independently recomputes the digest from the run context, preparation record, intent,
full branch diff and revision diff before clearing a review hold. Missing,
truncated, incomplete or ineligible evidence cannot clear it. This boundary cannot
detect findings omitted by compute. The ordinary publication guards still apply.

A run can also be split at the other end: `run.py prepare` runs the graph up to `bump_versions` and leaves
a record and a bundle. `start --from-prep` restores the prepared state with the new checkout paths
and starts at the bump ([prep.py](../factory/prep.py)).

**Agent selection.** [providers.py](../factory/providers.py) validates the hub dispatch and repository
settings in `plugins`. The reusable workflows read the caller's event and variables in `roles` and
`gather`, keeping the pinned call interface stable. Their JSON outputs control CLI setup, login access
and evaluation. When selected, `codex-login` follows `roles` independently of `prepare`, even if preparation fails, and reports login
availability. Compute resolves the remaining login-dependent defaults before starting the graph.
Local `start` probes the opposite CLI only when the required reviewer is unspecified. Both paths prefer that vendor when available and announce same-vendor review. SQLite stores the resolved role specs and
evaluator so `resume` can restore them without storing custom shell commands. Standalone `retro`
loads those roles and applies evaluator overrides before collecting secrets for redaction.
For custom commands or missing role data it collects all known credentials.

**Provider sessions.** The hub passes a separate `orchestrator` spec to compute.
Agent runs use the session factory on start and resume. Verify-only bypasses it.
Tests can inject a session factory into `Runner`.
[sessions.py](../factory/orchestration/sessions.py) provides the session interface.
Its context manager binds one provider, model, effort and response schema to an isolated temporary
directory. The CLI gets a prompt on stdin and a small environment with its own login. Claude uses
safe mode with an empty tool list. Codex gets a new schema and answer path each turn, ignores user
config and rules, and requests a read-only sandbox with shell, plugins, hooks and delegation disabled.
Read-only still allows commands. The pinned Windows CLI reports `shell_tool` off but `unified_exec`
on even with both disable flags. Command isolation remains unproven.

Only the live session object holds the optional resume ID. Provider CLIs can retain local history.
The caller gets a validated response or a bounded error category, token counts and elapsed time.
A confirmed missing ID allows one fresh start with the caller's compact state within the same
timeout. A changed ID, invalid output or other failure ends the turn without replay.

**Decision turn.** [decisions.py](../factory/orchestration/decisions.py) takes an injected
session and a trusted reader that checks the checkout and returns the completed node, HEAD and state.
It snapshots that boundary, recomputes the existing verify or review route and sends only the phase,
eligible actions and build and blocking flags on every turn. It checks the checkout again, rejects
changed evidence and authorizes against fresh state. Inspect returns fixed verification or review
counts and flags. The required reason stays out of the intent. The standalone turn cannot
consult, grill or execute an intent.

**Fix handoff.** [consultation.py](../factory/orchestration/consultation.py) adds an
injected session factory and worker callback at a fix boundary. The resolved reviewer roles
supply the lineup without another login or setting. Consultants get identical counts, flags
and recognized categories. Critics also get the selected proposal, without attribution,
other proposals or coordinator rationale. Python checks the entire boundary after each
turn and again before dispatch. Proposal IDs expire when the call returns. A grill narrows
the available IDs to the one critiqued. The worker prompt carries that design, consultation
coverage and all objections and checks. Only counts and outcomes survive in the trace. A requested critique needs acceptance
from every critic. Rejection or missing responses stop the handoff at the local gate
or escalate on CI.
The runner passes advice transiently to `nodes.fix`, which owns quota, reservation,
output files and launch. Verification and gate routing stay in Python.

**Formal review.** [review.py](../factory/orchestration/review.py) models one round
with injected read-only sessions and a trusted checkout reader. The reader checks identity,
cleanliness and branch guards, supplies the verified boundary and computes the diff to HEAD
from the base for review and from the reviewed commit for recheck. When model review
is required, `ReviewRound.start` returns review unavailable before building a prompt
if the branch diff exceeds `MAX_DIFF_CHARS`. Every turn ends with a
fresh comparison of the evidence. The review uses the existing round and failure state
formats and routes. It keeps dispositions and confirmation in memory, separate from answers.
The caller must reserve the single recheck atomically before dispatch, even if it fails.
Only an exact set of answers to the focused questions can supply confirmation. The assessment
lists holds and escalations and grants no permission to publish.

`Runner` still calls `nodes.review`, which owns quota, retries, parallel calls and audit
events. Model review requires a complete branch diff within the prompt cap.
[runtime.py](../factory/orchestration/runtime.py) checkpoints an eligible boundary after
verification or review. It opens a fresh coordinator session for that boundary, feeds
inspection results into the next choice and reserves decisions and panels in SQLite
before calling. Each turn checks the checkout and evidence and leaves time for the
remaining worker, verification, review and publication phases.

The runtime appends authorized choices, consultation outcomes and Python fallback to checkpoint
history and the structured timeline. The runner logs only the lines added during that coordination step.
Advice stays in memory until the fix call. The runner logs whether it supplies
advice there, including after a resume that lost the in-memory handoff, and records that fact
in the timeline. `selfeval.py` validates coordinator actions and their allowed details before
rendering the evaluator's timeline and the public report. An explicit escalation triggers the
usual evaluation gates independently of the final PR status.
Neither the action trace nor the escalation code changes the publication intent.

The local checkpoint binds dispositions to the original round. A clean revision can
spend one focused check with the required reviewer, even if the call fails. Only the
matching local evidence can clear a hold. Versioned limits travel independently of
optional review prose in both pending and final pause blocks. Checked publishing
compares them to preparation and refuses inconsistent progress or readiness. Session IDs,
advice and confirmation never travel with the pause. Retro reports bounded counts and the validated action trace.

**Pause and resume.** When a usage limit or the job's clock stops work that is worth keeping, `pause` opens
(or updates) a draft labelled `compat-factory-paused` whose body ends in a hidden state block
([pause.py](../factory/pause.py)). A later run's `detect_target` restores the run state from that block,
`prepare_worktree` checks the head is the factory's last push and drops the restored round when its commit
left the branch or a base merge came in (`_drop_round`), and the normal flow continues. Publishing a
resumed PR goes through `publish._publish_resumed`, ordered so a crash at any step leaves it resumable.
`publish.checked` takes the original body from preparation. Retries compare the live
body against that version and the pending and final updates derived from it. A resumed
draft the factory can't continue goes to `hand_over`.

**Run retrospective.** After the graph stops, `run.py retro` reads the thread's SQLite checkpoint
and available transcripts. The compute job publishes the private Markdown to its job summary and
keeps it with the transcripts. Its publish artifact can also carry a small stats file: the run's facts,
the findings and their public fields (observed, cause, proposal). The notify step validates that file
against the factory tree and cleans the public fields again (`selfeval.Guard`: secrets and the plugin's and
hub's `owner/name` redacted in place, long texts shortened) before constructing the public issue-form link
and its title (`fit_link`, which also puts mentions and cross-references in model text in code spans).
The publisher renders the PR's provenance from the prepared base, pushed commit and run id, plus the
review rounds and stop reason it reads, checked, from the stats file beside the intent (`publish.load`).

**Closed PR evaluation.** After `run`, `compat-factory.yml` calls `compat-evaluate.yml` for each plugin
([pr_eval.py](../factory/pr_eval.py)): `gather` (read-only App token + hub `actions: read`) finds up to 3
unlabelled factory PRs closed in the last 14 days, verifies each provenance marker against the hub's runs,
compares the recorded factory head against the PR's final head (excluding base-only merges), and collects
bounded follow-up commit messages and PR comments (and, for an older marker, the review rounds from the App's
run-end comment link); `evaluate` (AI logins, no GitHub token) explains non-trivial
cases, with Claude instead of Codex while the Codex login is due for a refresh; `comment` (`issues: write`,
`pull-requests: write`, no AI login, no checkout) cleans public text with `selfeval.Guard` (secrets, the plugin's
and the private hub's `owner/name`), skips a comment its App already marked, rechecks the PR right before writing,
posts one comment with the explanation made inert and the report link when applicable, and adds
`compat-factory-evaluated` ([design](design.md#evaluating-closed-prs), with the accepted limits).

## Modules

`nodes.fix` snapshots the reasons for each launch with its timeline event. `selfeval` reads that private
record for the retrospective and removes it before validating public timeline events. For closed PRs,
`pr_eval` uses the commit list and body already fetched by gather. It walks back from the recorded push
separately from comparing the final head, excluding human descendants and merge side branches. No diff,
bundle or extra permission is needed. Both evaluators check citations against the evidence in their prompt.

| File | Responsibility | Side effects |
|---|---|---|
| [graph.py](../factory/graph.py) | Sequential runner, retries, checkout checks and attempt reservations | git reads, prepared worktree cleanup and snapshots |
| [providers.py](../factory/providers.py) | Resolve role settings, coordinator and login requirements | CLI login probes, environment |
| [limits.py](../factory/limits.py) | Versioned coordination budgets and holds | none |
| [orchestration/runtime.py](../factory/orchestration/runtime.py) | Schedule checkpoints, reserve calls, record fallback and reconcile holds | snapshots, git checks, provider calls |
| [sessions.py](../factory/orchestration/sessions.py) | Structured provider turns and recovery | temporary files, CLI sessions |
| [decisions.py](../factory/orchestration/decisions.py) | Restrict inspection and authorize choices | injected evidence and session |
| [consultation.py](../factory/orchestration/consultation.py) | Blind proposals, critique and scoped advice | injected sessions and worker callback |
| [review.py](../factory/orchestration/review.py) | Dispositions, evidence identity and focused recheck | injected sessions and checkout reader |
| [confirmation.py](../factory/confirmation.py) | Export eligible claims, confirm them and validate the receipt | git, reviewer CLI, job output |
| [snapshots.py](../factory/snapshots.py) | Checkout lock and versioned JSON snapshot per thread with a revision check | disk, SQLite |
| [routes.py](../factory/routes.py) | Edge routing as pure functions of state; attempt budget, the round's answer and held concerns | none |
| [state.py](../factory/state.py) | `FactoryState`: inputs, working state, `history` (append-only) | none |
| [nodes.py](../factory/nodes.py) | The graph's nodes, in flow order; PR bodies, titles and the publish intents | git, gh, Gradle, agents |
| [prep.py](../factory/prep.py) | A run split after `prepare_worktree`: the record and bundle `prepare` writes, the repository `start --from-prep` rebuilds | git, disk |
| [publish.py](../factory/publish.py) | The run's GitHub write as data: record, load, carry out (push, PR, labels, pause block, hand-over, tag); `checked` rebuilds a prepared run's write from prepare's record | git, gh |
| [agents.py](../factory/agents.py) | Coder and reviewer CLI commands, prompt assembly, commit-message handling, the review verdict | runs `claude` / `codex` |
| [prompts/](../factory/prompts/) | The prompts' long sections as text files ([prompts.md](prompts.md)) | none |
| [repo_ops.py](../factory/repo_ops.py) | Deterministic helpers: version bump, verifier report parsing, guards, git and gh wrappers, `untrusted_env` | git, gh |
| [quota.py](../factory/quota.py) | Reads each CLI's usage windows; the coder's fallback switch, the required reviewer's tier (main, fallback), the second reviewer's room | one Haiku turn (claude), app-server call (codex) |
| [budget.py](../factory/budget.py) | The CI job's remaining time and per-phase reserves | none |
| [pause.py](../factory/pause.py) | The paused PR's state block: render, parse, restore, eligibility | none |
| [platform_sources.py](../factory/platform_sources.py) | Downloads and caches IntelliJ sources per branch, read-only | network, disk cache |
| [transcripts.py](../factory/transcripts.py) | Copies coder transcripts, edits patches and reviewer events to the artifact, redacted; tool counts | artifact directory |
| [selfeval.py](../factory/selfeval.py) | Gates and runs the read-only retrospective, reads checkpoint evidence, checks what may become public and builds report links | evaluator CLI, private reports |
| [pr_eval.py](../factory/pr_eval.py) | Post-merge / post-close PR evaluation: `gather`, `evaluate`, `comment` | gh, evaluator CLI |
| [codex_login.py](../factory/codex_login.py) | CI's Codex login: restore, probe, refresh, save (and copies to other environments), upload | GitHub secrets |
| [hub.py](../factory/hub.py) | The hub workflow's plugin list (`plugins.yml` to a matrix) and its notify comment | gh |
| [jetbrains.py](../factory/jetbrains.py) | Latest build and release version from JetBrains' releases feed | network |
| [run.py](../run.py) | CLI: `start` (also `--from-prep`), `resume`, `detect`, `prepare`, `publish`, `retro`; SQLite checkpoints; exit codes; step outputs for CI | |
| [.github/workflows/compat-factory.yml](../.github/workflows/compat-factory.yml) | The hub (off until `FACTORY_HUB_ENABLED`): reads `plugins.yml`, runs each plugin through the public repository's `compat-plugin.yml` pinned by commit, whose jobs fetch the factory at that file's commit | |
| [.github/workflows/compat-plugin.yml](../.github/workflows/compat-plugin.yml) | One plugin in the hub: `prepare` (App token), optional `codex-login`, then `compute`, `confirm` (AI only) and `publish` (App token) | |
| [.github/workflows/compat-evaluate.yml](../.github/workflows/compat-evaluate.yml) | Closed PR evaluation for one plugin: `gather` (read-only App token + hub `actions: read`), `evaluate` (AI logins, no GitHub access), `comment` (`issues: write`, `pull-requests: write`, no AI login) | |
| [requirements.lock](../requirements.lock), [requirements-dev.lock](../requirements-dev.lock) | CI's Python packages and the public test job's extra dependencies, pinned with hashes ([operations](operations.md#bump-pinned-versions)) | |
| [.github/cli](../.github/cli) | Separate npm manifests and locks for Claude Code and Codex | |

## Files the coder writes

The coder isn't asked to commit. If it does, the factory folds its commits back into staged changes.
The coder writes, in the worktree root, files the factory reads and deletes before
staging: the commit message (`.factory-commit-msg-<hex>`) and working notes (`.factory-notes-<hex>.md`),
named per call so a tracked or stale file is never read, the answers to the review round
(`.factory-answers-<hex>.json`, only in the attempt that owes them), and in a cleanup run the reasons for
usages it leaves (`.cleanup-leftovers.json`, a fixed name, read only when the prompt asked for it).

## Tests

`pytest` runs without agents or network: [conftest.py](../tests/conftest.py) puts failing `claude` and
`codex` stubs first on `PATH`. Real git with local bare remotes stands in for GitHub; `gh` and the agents are
faked.

| Test file | Covers |
|---|---|
| test_repo_ops.py | bump, verifier parsing, routes |
| test_branch_steps.py | verify, fix and the review round on a real branch: both reviewers, the answer, held drafts |
| test_cleanup.py | `--also-fix` runs end to end, their prompts |
| test_agents_codex.py | agent commands, reviewer prompts and verdicts |
| test_prompt_golden.py, test_solution_selection.py | fixed coder and reviewer examples, scope and comparison of viable fixes |
| test_runner.py, test_cutover.py, test_cutover_recovery.py | checkpoints, interrupted work, routing comparisons and forward recovery |
| test_providers.py, test_sessions.py | role selection, CLI adapters, continuity and session loss |
| test_decisions.py, test_consultation.py, test_runtime.py | action authorization, blind advice, critique, budgets, trace and fallback |
| test_orchestration_review.py, test_confirmation.py | dispositions, recheck and trusted receipt validation |
| test_pause_limits.py, test_retro_limits.py | persistent budgets and holds, retrospective reporting |
| test_pause.py | state block, routes, pick-up, resumed worktree, publishing |
| test_publish.py | publish intents: record, load, status, `run.py publish` |
| test_gh_repo.py | Remote selection, pinned gh calls and refusal of changed destinations |
| test_prep.py | `prepare` then `start --from-prep` then checked `publish`: record, bundles, rebuilt repositories, hand-over in prepare, refused writes |
| test_budget.py, test_quota.py | job time guard, quota readings and fallback |
| test_platform_sources.py | source roles, download, cache |
| test_transcripts.py | transcript copy and redaction |
| test_selfeval.py | retrospective gate, evaluator command and failure handling, timeline, the check on public texts and fields, report schema, title and URL, provenance |
| test_pr_eval.py | closed PR evaluation: provenance verification, run-end comment fallback, window and cap, head comparison, human commits and comments, cleaning and inert comment text, report link, labelling |
| test_codex_login.py | CI login restore, refresh, save, copies |
| test_hub.py, test_hub_workflow.py | `plugins.yml` parsing, notify; the hub workflows' trust rules, read from the YAML |
| test_infra.py | detect, worktree, verify setup errors, coder runs and wrap-up, guards, process/git/gh plumbing |
| test_run.py | the CLI |
