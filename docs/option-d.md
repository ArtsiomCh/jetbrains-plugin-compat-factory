# Option D implementation plan

Keep this checklist current during implementation. At each batch boundary compare the
diff to the acceptance checks, report progress and any deviation, update design and
architecture documentation and record the decision in history. Check off a batch only
after its tests and independent review. Track workflow pins separately from permission to run the hub.

## 1. Replace the execution engine (complete)

- [x] Record the scope and recovery contract here.
- [x] Capture routing, retry, append-only history and timeline, CLI output and gate behavior.
- [x] Run the existing nodes and routes in Python. Preserve detect, prepare, seed from the
  prepared bundle, verify-only, local approval and resume, unattended runs, publication
  and read-only retro. Remove LangGraph, Studio, their configuration and dependencies.
- [x] Persist the snapshot described below. Exercise stale approval, interrupted workers,
  charges and refunds, post-push recovery and a controlled pause.
- [x] Update the operator, architecture and design documentation and decision history.
- [x] Pass the full offline suite on the combined changes. All 1,241 tests passed on
  2026-12-23 after the bare repository and interrupted rejection fixes.
- [x] Address first review findings on checkout exclusion, verifier leftovers, pinned
  comparisons, interrupted cleanup, paused PR ownership and file preservation.
- [x] Restore the verified commit after completed prepared builds leave edits, preserve
  local files and verdicts, and test the worker and published branch against a bare remote.
- [x] Pin local checkout identity, guard successive same-commit pauses, recognize
  checked first-pause reruns and isolate nested fixture cleanup to prepared CI.
- [x] Check for pre-existing repositories once per prepared checkout. Exercise
  ignored and build fixtures through a worker commit, re-verification and publication,
  and discard unignored fixtures from a stopped worker.
- [x] Preserve nested repositories under ignored build output on repeat local
  preparation. Allow explicit rejection of a pending gate after worktree loss and
  keep checkout checks for other actions.
- [x] Protect bare repositories in both scans, recover an interrupted rejection
  without a checkout and document manual inspection after a first-pause label failure.
- [x] Fresh Claude and Codex focused rechecks passed on the combined fixes.

### Recovery contract

Keep one versioned SQLite snapshot per thread and replace it atomically. Include the
next step, state, expected checkout identity and commit, budgets, gate and outstanding
publication details. Save after preparation and each completed worker commit (verification
pending), verification, review, at approval and pause, and around publication. Reserve
an attempt durably before launching a worker. Apply existing charge and refund rules
when it returns. An interrupted attempt stays reserved.

Resume only from a known boundary. Preserve unknown edits and unexpected HEADs and
stop for inspection. Never carry verification, review or approval across a changed
commit. Before retrying a write reconcile the remote branch, PR or tag with the intent.
Continue controlled CI pauses through the existing paused draft and metadata. Losing
an ephemeral runner abruptly loses unpublished work. Ordinary logs and transcripts
support retro. There is no action journal, session table, exact replay, partial worktree
reconstruction or database conversion. Finish legacy local threads before cutover
or preserve their checkpoints and worktrees for manual inspection. Start new
threads in a fresh database.

## Remaining batches

- [x] **2. Provider sessions (complete).** Add `FACTORY_ORCHESTRATOR=vendor:model:effort`. Inherit
  the native coder by default, require an explicit selection for a custom coder and use
  the same default in the hub. Implement schema-constrained resumed Claude and Codex CLI
  sessions. Pinned two-turn Windows probes passed. Keep optional IDs local and rebuild
  from compact state on loss. Test inheritance, invalid settings and lost sessions.
  - [x] Reserve the spec separately from active roles, with local and hub overrides.
  - [x] Add isolated structured turns, continuity checks and one bounded recovery.
  - [x] Exercise both CLI adapters offline and verify the wheel contains the session module.
  - [x] Pass the full offline suite (1,277 tests on 2026-12-23).
  - [x] Cover the pinned Codex 0.166.0 missing-rollout stderr diagnostic in offline tests.
  - [x] Both independent recovery rechecks passed. Committed as `0779dd5`.
- [x] **3. Bounded decisions (complete).** Validate JSON for inspect, consult, grill, implement,
  review, revise, finish and escalate in Python. Automatically verify changes. Isolate
  the coordinator from shell and publication authority. Test invalid actions and attempts
  to bypass verification, guards or publication checks.
  - [x] Stage a single offline turn with fixed inspect views and Python authorization.
    The standalone turn has no consultation or worker adapter.
  - [x] Exercise the route matrix, stale evidence and hostile responses offline.
  - [x] Pass the full offline suite (1,346 tests on 2026-12-24).
  - [x] Both independent offline reviews passed. Committed as `6578847`.
  - [x] Integrate with the injected `Runner` path, preserving attempt reservation,
    mandatory verification after worker commits and the existing maintainer gate.
  - See Batch 7 for command and write isolation checks and their limits.
- [x] **4. Consultation and implementation (complete).** Use independent blind consultants, grill
  when the coordinator requests it and dispatch fresh workers with scoped tasks. Test isolation
  and that workers receive the approved scope and relevant evidence.
  - [x] Reuse resolved reviewer roles in the offline contract. Label one valid
    proposal partial. With no valid proposals, allow only escalation or the eligible
    fix without optional advice. Required consultation still blocks the handoff.
  - [x] Exercise fresh blind critique, stale evidence, unanimous grill acceptance and scoped
    worker handoff with fake adapters. Keep formal review separate.
  - [x] Pass the offline suite (1,386 tests on 2026-12-24) and two additional
    focused checks for session reuse and the existing gate revision route.
  - [x] Both independent offline reviews passed. Committed as `0d0b0a6`.
  - See Batch 7 for the limits of live isolation testing.
- [x] **5. Review (complete).** Use fresh reviewers and track accepted, rejected, duplicate, defer
  and escalate dispositions. Allow one focused recheck. Exercise cleanup progress,
  unresolved concerns, draft guards and escalation.
  - [x] Exercise the offline round with blind reviewers, exact numbered dispositions,
    one reserved recheck and the existing cleanup routes.
  - [x] Test CI draft holds for unconfirmed correctness and compatibility claims.
    Escalation alone leaves tests and other findings visible without a hold.
  - [x] Test both reviewers at the diff cap and route larger diffs to a human
    before dispatch. Keep the full revision in the focused recheck.
  - [x] Both independent offline reviews passed with 1,497 tests. Committed as `6e448cb`.
  - [x] Integrate with the injected runner. Preserve reservations and holds across
    runners. Keep proof local to the exact reviewed evidence.
- [x] **6. Operational limits (complete).**
  - [x] Reserve 15 decisions, two consult panels and one optional grill. Count one
    correction per run inside the decision cap. Fall back to Python after two turns
    without progress, escalation or a limit when safe. Keep worker attempt caps.
  - [x] Exercise quota and time exits, bounded retrospective counts, interruption,
    stale evidence and pause handoffs through a bare remote, including pending pushes.
  - [x] Repeat pinned probes on Linux against loopback mocks. See [history](history.md)
    for the synthetic model catalog and limitations.
  - [x] Pass the combined offline suite (1,566 tests on 2026-12-24) and a subsequent
    focused run of 190 tests including the late regression case.
  - [x] Complete both independent reviews, five fixes and a focused independent
    recheck. Committed as `8f69d2a`.
- [ ] **7. Validate and cut over once (hub enabled, production verification pending).**
  - [x] Compare 13 paired scripted scenarios (26 tests). Both paths agree on cleanup
    pause/resume, a narrow fix, human revision and approval or rejection, a checked
    tag and missing verification. With orchestration, unconfirmed correctness and
    compatibility fixes stay in draft. Fresh confirmation clears the direct hold,
    while exported compute intents retain it. These comparisons measure routing
    only. Quality, cost and live readiness remain unverified.
  - [x] Rehearse [forward recovery](operations.md#recover-after-a-one-way-cutover)
    offline with a bare remote and mocked GitHub. Cover legacy handover, re-pause
    with scripted sessions and label-only manual takeover. A separate nine-case
    probe found the older parser drops holds and spent budgets even after a
    pending push lands.
  - [x] Run isolated local checks with the pinned Windows CLIs. Claude passed
    structured fresh and resumed turns with the same session ID. Codex exited
    zero on the first turn, but the adapter rejected the invalid response.
    The failure did not recur. Strict Codex fresh and resumed turns passed with
    the same ID on repeat. No command or marker was observed. Enforcement remains
    unproven.
  - [x] Exercise authenticated fresh and resumed turns on Linux under WSL.
    Claude reported tools unavailable. Codex passed four strict turns across
    two layouts, including one matching CI, with no unexpected items. A separate
    Codex sandbox denied a write that succeeded in the writable control.
  - [x] Enable orchestration permanently on start and resume, except verify-only.
    Default to the native coder and require an explicit provider for custom coder
    commands. Continue on the existing Python route
    when safe. Stop for human attention if a mandatory critique or safety check
    cannot be satisfied.
  - [x] Add a separate trusted AI-only confirmation job between compute and publish.
    Run no plugin code and provide no publisher credentials. Only unresolved correctness or
    compatibility findings hold a draft for review. Require a fresh reviewer to
    confirm eligible reported fixes once on the exact commit. Publish checks the
    job output receipt independently before automatic readiness. Keep the draft on
    failed, unavailable or unresolved checks and incomplete, truncated or ineligible
    evidence. Findings omitted by compute remain undetectable.
  - [x] Validate the combined runner, workflow and publication changes. Both
    independent reviews and focused rechecks passed after fixes. All 1,633
    tests passed on the same tree.
  - [x] Run a supervised local cleanup smoke test without publishing on 2026-12-24 against
    `263.8311.190`. Codex coordinated and coded, with Claude as the sole configured
    reviewer. The run used five decisions, one consultation, one critique and two
    worker attempts. A Windows Gradle cache cleanup interruption required a resume
    with a disposable workaround. Coordination stalled and Python took over.
    The run ended in `goal_not_met` with no changes, formal review or confirmation.
    Local configuration influenced the worker. Local runs are for smoke testing only.
  - [x] Test shell and direct-write denials in synthetic fresh and resumed WSL sessions
    with enabled controls. The owner accepted the [remaining risks](history.md#2026-12-25--enable-the-maintainers-hub).
    The checks leave live isolation and the earlier authenticated Codex error unresolved.
  - [x] Verify the schedule, recovery state and matching pins in the maintainer's hub
    and [public caller](../.github/workflows/compat-factory.yml) (`FACTORY_SHA` and
    the `run` and `evaluate` jobs' `uses:` references).
  - [x] Enable the hub with owner approval on 2026-12-25. Verified
    `FACTORY_HUB_ENABLED=true` without dispatching a run.
  - [ ] Verify the revision and plugin selection on the first production run.
    Confirm actual compute execution separately if no work is selected.
  - [x] Validate the historical compatibility case in a supervised private CI replay
    on 2026-12-25. Plugin base `9ad4118`, target `263.8311.190`, factory `73b8bc8`.
    Codex Astra medium coordinated and coded. Python continued after explicit
    escalation. All 73 tests passed. Claude Opus and Codex approved with no
    concerns, so no confirmation was needed. The PR was ready at `a88f455`.
    This replay did not exercise the answer or confirmation paths or validate later revisions.
