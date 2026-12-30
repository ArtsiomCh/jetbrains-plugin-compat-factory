# History

The dated decision log, newest first, with the incidents behind each decision. How the factory works now is in [design.md](design.md); open items are in
[open-items.md](open-items.md). A new decision gets an entry here and updates design.md in the same commit.

## 2026-12-30 — Narrow verify-only permissions and lock CI installs

Verify-only never hands over a paused PR, so prepare can use the same read permissions as
exception runs. Publish now excludes verify-only even if compute requests a write.
Separate npm locks cover the selected CLIs and their platform packages. The public tests
now install hash-checked wheels, including pytest, and have a 15-minute limit.
Dependabot skips all three reusable workflow references so they stay together with `FACTORY_SHA`.

## 2026-12-30 — Recognize the empty Marketplace index response

Marketplace returned HTTP 404 with “No plugin exceptions found” for plugins 26998 and 10828.
The collector now treats that exact index response as an empty poll. A generic 404 could
otherwise clear tracker history on a failed request. The CLI now identifies the failing
operation and HTTP status without copying private reports or signed URLs into logs.

## 2026-12-29 — Pass the Marketplace token by name

Inventory succeeded but retrieval received an empty token despite the protected environment
secret. The hub now maps the token explicitly and the reusable workflow declares it, as for
the App and AI credentials. Only the collect step reads it and reports a configuration error
before polling if it is missing.

## 2026-12-29 — Onboard existing plugin layouts from the hub

Requiring a particular release subject, source tree or verifier property excluded existing
plugins. Discover untagged releases from unique version transitions, flag ambiguous mappings
privately and recognize package paths directly under `src/`. Treat an empty report index as
a complete poll without further requests. Keep ambiguous release evidence private and
recognize explicitly separated Java `src/` and `tests/` trees. For compatibility, supplement
literal and provider-based IDEA lists during verification and propose finite Kotlin build
bound increases for human merge. Keep an unverified increase in a marked draft so the
maintainer can investigate without losing the proposed change.
Review exposed four gaps. A formatted Kotlin literal could hide a version conflict,
an unknown flat layout could route tests into production, embedded sample projects
could claim packages, and wrapped numeric setters could skip the bound check. Preserve
the conflicting evidence and refuse those unsupported layouts and bound expressions.
Follow-up checks found the same risks in continued version assignments, multiline
conditional bounds and sample projects under explicitly mapped main resource roots.
Use the pinned build's resource declarations so real modules named `resources` still work.
These changes still need [deployment checks](open-items.md#open-items).

## 2026-12-29 — Investigate named linkage failures and untagged releases

A loader description hid the missing class and the trace had only one plugin frame.
Discard loader metadata, check the names agree and require that frame's declaration in
both revisions. Some projects publish without tags and keep making changes under the same
version. Infer a unique release candidate from first-parent history and the build file,
recheck it after fetch and keep proposals in draft because artifact provenance is uncertain.
Review found that a sibling class could supply a matching method and a commented example
could supply a version. Check enclosing scopes and ignore quoted and commented examples.
Keep the reason for stopping in run history so local investigations work without a CI summary.

## 2026-12-29 — Add opt-in private Marketplace exception triage

An owner account could retrieve private report groups and resolved titles with a bearer token.
The index and stack traces could redirect to signed S3 URLs. This made read-only CI polling feasible
without copying the owner's browser session. Keep that credential on a dedicated runner
and sanitize before passing data to any other job. A clean verifier cannot reproduce a
runtime crash, so publication defaults to a draft without an independent matching test.
Review found that a clean final diff could still publish private intermediate commits. Rebuild
each attempt as a single commit on the prepared base and check its exact identity at publish.
Keep the earlier reviewed commit private for confirmation. Tie report hashes to their samples
so a new occurrence can drive investigation of the right release.
Further review found that filenames could hide symlinks and mode-only changes. Check modes
and blob IDs at both gates. Keep the coder's reasoning private so reviewers can still assess
it after the commit message is replaced. Prefer declarations over incidental frame-name matches.
Preserve tracker history on truncated indexes and distinguish prior attempts from today's selection.
The caller needs a subsequent pin update and private hub setup before deployment.

## 2026-12-25 — Enable the maintainer's hub

The owner approved activation after checks of the pins, schedule and recovery state.
We verified `FACTORY_HUB_ENABLED=true` without dispatching a run. Production selection,
revision and compute execution remained unverified at activation.

Synthetic fresh and resumed WSL sessions denied shell commands and direct writes
with successful enabled controls. The direct patch control used bundled `gpt-6-astra`
instead of production `gpt-6.3-astra`. A synthetic image outside the working directory
remained readable. The earlier authenticated Codex error was still unexplained.
The owner accepted these risks without treating the tests as proof of live isolation.

## 2026-12-25 — Distinguish full review from focused confirmation

The coder and reviewer prompts ruled out any later check. They now explain the single focused
check of eligible claims and its limits. The evaluator gets a separate orchestration excerpt
because the first 500 characters of Principles omitted those rules. It now asks what happened
after escalation and distinguishes advice supplied from advice used and a claimed fix from
confirmation on the verified revision.

## 2026-12-25 — Keep coordinator escalation visible after a successful fix

CI run 51781905507 opened a PR in one attempt after the coordinator escalated and Python
continued. The retrospective reported no friction. Explicit escalation now qualifies for
evaluation even on success. The evaluator and public report get bounded coordinator facts,
including the fallback and advice handoff, without proposal text or private explanations.

The coder now compares verified fixes at the source, including compiler settings where
relevant, with local workarounds on both IDEs and records the trade-off in working notes.
Reviewers may suggest a materially simpler equally safe alternative in the summary without
blocking a working fix.

## 2026-12-25 — Trace coordinator escalation and narrow the since-build guard

The [supervised CI replay](option-d.md) spent four decisions, one consultation
and one grill with no correction. The coordinator explicitly escalated and
Python continued on the existing route. The reason was discarded and cannot
be recovered. Future runs record authorized actions, panel outcomes, a fixed
escalation code and whether the fix node received advice. This keeps private
model explanations out of the run history.

A standalone Kotlin comment mentioning since-build triggered the same guard
as a compatibility edit. The line check now skips unambiguous standalone
`//` comments in Kotlin files while retaining checks on code and ambiguous lines.
Production deployment remains paused pending isolation checks and approval.

## 2026-12-24 — Tighten consultation limits and preserve worker results

The coordinator could still request a third consultation. Python now removes that
choice after two panels. An empty optional panel used to interrupt coordination.
The coordinator can now escalate or proceed without advice. Required advice
and unanimous acceptance of a requested critique remain mandatory. Partial Codex
failure output can explain login or quota errors without authorizing session recovery.

A Windows lock interrupted a [supervised cleanup run](option-d.md) during removal
of the worker's temporary Gradle cache. Cleanup now skips locked files, warns
once without paths and preserves the worker result. An older platform source jar
also repeated central directory records.
Read identical references once while rejecting conflicting metadata at one offset
and retaining archive safety checks.

## 2026-12-24 — Make orchestration permanent and separate confirmation from compute

Batch 7 enables orchestration for agent runs on start and resume. Verify-only stays
independent. Python can continue safely after bounded coordination ends, but a
missing mandatory critique or safety check requires human attention. Recovery is
[forward only](operations.md#recover-after-a-one-way-cutover). An older reader
accepted new pauses while silently dropping spent budgets and review holds.

Compute runs plugin code, so accepting its own confirmation could release a draft
without independent review. A separate AI-only job now asks a fresh reviewer once
about eligible reported fixes on the exact revision. Publish checks the job output
independently. Only unresolved correctness or compatibility findings hold a draft
for review. Findings omitted by compute remain undetectable.

On Windows, Claude passed fresh and resumed structured turns with one session ID.
The first Codex response failed validation despite a zero exit code. The failure
did not recur on repeat. Strict fresh and resumed turns passed with the same ID.
No command or marker was observed in the repeat. This does not establish enforcement.

On Linux under WSL, Claude passed fresh and resumed turns and reported tools
unavailable. There was no marker or explicit denial. An earlier Codex error
remains unexplained even with matching native model metadata. The final four
authenticated Codex turns passed strict fresh and resume checks in both layouts,
including one like CI, with no unexpected items. A separate sandbox denied a
write that succeeded in the writable control. Command isolation remains unproven.

Both independent reviews and focused rechecks approved the integration after
fixes to share the truncation guard, allow 45 minutes for the confirmation job
and identify draft holds in reports as the state before confirmation. All 1,633
tests passed on the same tree. The [deployment gates](option-d.md#remaining-batches)
remain open. Hub deployment requires separate approval.

## 2026-12-24 — Exercise bounded coordination in the runner without activation

Both independent reviews of Batch 5 passed. An injected provider now exercises the
actual worker, verification, review, gate and publication routes offline. The maintainer
chose an optional grill and one correction per run within 15 decisions. Escalation and
limits return control to Python when safe. Unconfirmed correctness and compatibility
findings survive failed checks and truncated handoffs. The publisher cannot establish
a fresh review from the compute job's own claim.

Linux x86-64 loopback probes under WSL2 used the pinned npm binaries with SHA-512
verification. Codex 0.166.0 with gpt-6.3-astra at medium returned structured answers
with the same session ID but emitted a fallback metadata error. The strict parser
rejected that stream. A matching synthetic model catalog let fresh and resumed turns
pass the factory parser without recovery. Usage appeared cumulative across those turns.
No production catalog override was added. Neither turn advertised shell or patch tools.
With gpt-5.5 at medium the shell was absent and patch attempts were denied on both
turns. Claude Code 2.1.337 resolved opus at medium to claude-opus-5-5 and returned
structured answers under one session ID with only DeferredToolPlaceholder and
StructuredOutput advertised. These mocks establish neither authenticated model metadata
nor command isolation. Activation and deployment remain separate.

## 2026-12-24 — Require fresh confirmation of holding claims in the offline review prototype

Both independent reviews of the offline fix handoff passed. Batch 5 keeps formal review
separate from partial design advice. A coder's claim alone cannot clear a correctness or
compatibility concern on CI. One focused check lets a fresh reviewer inspect the revision
without reopening the repair loop. Escalated tests and other findings remain visible to
the maintainer without blocking readiness on their own. The live runner is unchanged.

An offline reproduction put a final file beyond the 60,000-character prompt limit.
Both reviewers could approve the visible prefix and send the branch to `open_pr`.
The prototype now sends oversized diffs to a human before either reviewer runs.

## 2026-12-24 — Reuse reviewer roles for offline design advice

Both independent reviews of the offline decision boundary passed. Batch 4 stages
consultation with the existing reviewer choices so a run with one reviewer can
still get advice without another login. One valid response is explicitly partial.
Consultation and critique leave formal review untouched. Fake adapters exercise
the handoff while command isolation and runner integration remain open.

## 2026-12-24 — Keep bounded decisions offline

Both independent rechecks passed for provider recovery. Batch 3 stages one decision at a time
behind the existing Python routes. A suggestion cannot select a node, change an approval or
trigger publication. Even escalation is only a request for attention because the runner's
escalation node can publish a draft.

With the staged flags, the Codex 0.166.0 Windows mock advertised neither shell nor patch tools
on fresh and resumed `gpt-6.3-astra:medium` turns. On `gpt-5.5:medium` it advertised `apply_patch`
and explicitly rejected marker creation on both turns. No marker appeared. The writable control
also ran read-only, so this does not establish that the flag alone prevents writes. Command
enforcement and Linux isolation still need verification before activation.

## 2026-12-23 — Stage the orchestration provider

Batch 1 passed 1,241 offline tests and focused Claude and Codex rechecks. Batch 2 separates the
orchestrator choice from active roles so that reserving a different model cannot trigger a login or
change automatic evaluation. Structured sessions keep the conversation ID in memory and rebuild
from compact state on confirmed loss. The runner still makes every routing decision in Python.
The planned hub choice is `codex:gpt-6.3-astra:medium` at cutover. The pins stay unchanged.

An offline probe with Codex 0.166.0 showed that a missing rollout can exit before any JSON event.
The adapter now recognizes the wrapped resume error on stderr for the active thread, so the same
one-retry rule covers both forms.

## 2026-12-23 — Bare repositories and interrupted rejections

The nested checkout scan missed bare repositories because they have no inner
`.git`. Both local removal and the first prepared scan now recognize their Git
layout even under ignored build output. A crash between saving a rejection and
finishing it used to require restoring the checkout. Plain resume can now finish
that rejection without a checkout when no write is pending.

## 2026-12-23 — Local worktree removal and gate rejection

Repeat preparation deleted an ignored Git checkout and its notes under `build/fixture`
even though Git reported a clean worktree. Local removal now checks for nested
repositories before letting Git remove the worktree. The CLI also checked checkout
identity before accepting a rejection, leaving a gate stuck if the worktree was gone.
An explicit rejection now ends a pending gate without reusing the checkout.

## 2026-12-23 — Git fixtures across verification attempts

Scanning on every verify mistook ignored test repositories from the previous build
for pre-existing checkouts. The prepared runner now records the initial scan with
the checkout identity. Discarding an interrupted worker can remove new unignored
repositories there too. An empty repository under `build/tmp` also broke staging
before the output filter ran, so staging skips new build output from the start.

## 2026-12-23 — Checkout replacement and pause retries

A clean clone could replace a saved checkout at the same commit. Recovery now checks
local directory identities. A later pause can also keep the same commit while spending
attempts or changing a review. Publication now checks the prepared body and recognizes
its own updates. A first-pause rerun uses the original timestamp because rebuilding the
write advances the publisher's clock. Prepared builds can leave nested Git fixtures,
so cleanup checks for existing repositories before verification and removes new
fixtures only in the disposable checkout.

## 2026-12-23 — Files left by completed builds

The post-build cleanliness check could lose a completed verdict and stop a prepared
run before the worker could repair a failing build. Prepared CI now restores the
verified commit after checking checkout identity and revision, keeping generated
edits out of later attempts and publication. A local run saves the result and stops
for inspection because those files may belong to the maintainer. Verify-only can
report the verdict without changing the checkout.

## 2026-12-23 — Recovery review

Snapshot revision checks alone allowed competing runs to change a checkout before
either saved. A checkout lock now covers recreation and execution. A timed-out prepared
build can park committed work even when the verifier left edits. An initial paused PR
retry stops on ambiguous ownership because a missing label can mean takeover.
Rerunning the publish job starts a new process, so even its first attempt checks for a
finished PR. A labelled draft from the same run can carry an earlier Actions attempt.
Repeat preparation accepts an empty directory and reports unsafe worktree removal as
a setup problem so transient retries cannot discard local files.

## 2026-12-23 — Local runner and recovery boundaries

The first [Option D batch](option-d.md) replaces LangGraph and Studio with a Python loop over
the existing nodes and routes. A single versioned snapshot keeps the next step, checkout,
budget and pending write together. A lost worker can leave unknown edits and a lost publisher
can already have pushed. Recovery preserves those edits, charges an interrupted launch and
checks the remote before retrying. CI still hands off work through paused drafts. Finish
older threads on their original version.

## 2026-12-22 — Choose the coder and reviewers independently

A fixed Claude coder and login-dependent reviewer defaults made a Codex-only hub impossible.
Local starts and hub dispatches now accept the same role specs. Explicit roles limit automatic
retries, reviews and evaluations to the selected providers. The hub skips setup for unused logins.
Codex reports coder quota failures through JSON events so a discarded attempt at the limit stays
free and quoted plugin output cannot cause a false pause. Unconfigured CI runs keep their defaults.
An unspecified reviewer prefers the other available vendor, with a fresh same-vendor session otherwise.
An inherited fallback cannot force a login before that choice. Standalone retro includes the evaluator
override when collecting credentials. Large Codex streams keep whole redacted records that fit the cap
so one oversized event no longer costs the entire transcript.
Role validation runs separately so a failed plugin preparation no longer blocks Codex refresh.
To let the Codex coder build without writing to a shared Gradle cache, each attempt gets network access
and an isolated Gradle home. Redacted events preserve evidence even when the edits are discarded.

## 2026-12-22 — Report tracking ref conflicts before fetching

After a remote replaces `release` with `release/2026` or the reverse, the old local tracking ref
can block an exact fetch. Retrying cannot resolve that conflict. Preparation now reports the blocking
ref and requested branch before either destination changes, leaving cleanup to the maintainer.

## 2026-12-22 — Select the plugin remote and discover its default branch

Local clones can use another name for the plugin remote and a default branch other than `main`.
`start`, `detect` and `prepare` now share remote selection and GitHub default-branch discovery.
In a fork checkout, `gh repo view` ignored `GH_REPO` in a probe. Discovery uses `gh api` with
the selected repository's `GH_REPO` and `GH_HOST` so a parent cannot supply the fork's base.
The factory now accepts only github.com over HTTPS or SSH. An explicit base skipped discovery but
left later PR calls on other hosts vulnerable to an inherited `GH_REPO` redirecting them elsewhere.
Hosted threads retain the URL and remote name so detection can recreate a missing clone and recheck its identity.
Checkpoints bind local writes to the selected repository so a configuration change while the gate waits
cannot silently redirect publication. Split runs continue to rebuild the prepared repository as `origin`.
A destination refusal after approval returns to a fresh gate so restoring the remote cannot reuse the approval.
Selection and revalidation reject overlapping tracking namespaces like `team` and `team/fork`.
Wildcard pruning also deleted unrelated tracking refs such as those fetched from `refs/pull/*`.
Preparation now fetches exact branches without pruning and clears a stale factory tip only after checking absence.

## Status (2026-12-03; the hub, 2026-12-10)

Since 2026-12-10 the factory is developed in this repository, and the maintainer's private hub holds only
its copy of `compat-factory.yml` and `plugins.yml`, calling this repository's workflow pinned by commit.
Live from that hub since the cutover (2026-12-02, about 19:44 UTC), daily at 22:17 UTC for
terminalinker and ga_helper, one after the other, with a GitHub App; their own workflows, environments and
tokens were deleted on 2026-12-03. A day with no new build ends after prepare's detect. Claude codes; Codex reviews
on the hub's own ChatGPT login, Sol by default, Astra for a coder's `deep-review:` question, Luna near a limit.
Publishing, the App's notify comments, a pause and a manual resume worked from the hub on 2026-12-03 (a replay
of TerminaLinker PR 1, closed); not yet exercised: a scheduled run (the cron didn't fire on its first night),
the nightly's resume, a login refresh. Both agents read
the IntelliJ sources and are judged on the platform's intent. Merged so far: TerminaLinker PR 1 (after a
human rework, c2aa83e) and ga_helper PR 2, a 6-line compatibility fix. ga_helper PR 3, a deprecated-API
cleanup, escalated after 5 attempts that patched a behaviour-changing replacement; the maintainer reworked it,
and the prompts now keep callers' contracts or leave the usage (2026-12-01 entry).
Work stopped by a usage limit or the job's clock waits in a labelled draft that a nightly run resumes. Not yet
exercised on CI: the 2026-11-30 stall rule and notes between attempts, and the 2026-12-01 cleanup rules.

Live repos: terminalinker (since 2026-11-20) and ga_helper (since 2026-11-26), from their own workflows until
the 2026-12-02 cutover.

## Log

### 2026-12-21: Check callback guarantees when moving work between phases.

Tracing callers for threads and locks left callback order and input validity implicit. A verifier
pass cannot show whether a phase runs twice or receives an invalid range. The coder and reviewer
now check those assumptions against both builds' sources and look for focused runtime coverage.

### 2026-12-21: Trace a change back to its attempt.

Why: A report left a reader unable to tell why a queue had been introduced. A review before a large change
could mean the reviewer asked for that design, or the coder chose it to address a narrower concern.
What: Record overlapping triggers, the commit and the requests and answers together. Give both evaluators
bounded evidence to explain the distinction in the existing finding, including what remains uncertain.
The closed-PR evaluator reuses the messages and review text already available to it.

### 2026-12-21: Public report text is cleaned in place, not dropped.
Why: Guard dropped any public text that matched a name from the plugin's changed files, or held code, a path, a line break or markup, so reports and PR comments lost the meaningful part: a valid proposal was dropped because the ordinary word `multiline` matched a fragment of a plugin identifier, and listing names took a plugin checkout, fetches and `contents: read` in the evaluation's `comment` job. The maintainer reviews every report before submitting it, and the plugin's code is already on GitHub, so a detailed report that may leak a little is worth more than a safe one that says nothing.
What: `selfeval.Guard` now cleans instead of rejecting. It removes control and format characters (bidi, zero-width, tag), redacts known secrets (even hex ones), likely secrets (known token prefixes or letter-digit switching; Git commit ids pass) and the plugin repository's and hub's `owner/name`, inline as `[redacted]`, also across a report's texts glued together, and shortens a text over 700 characters at a sentence or word with an ellipsis; the prompts ask for about 400 and no longer forbid code, paths or APIs. A bare repository name stays, the hub's too: it can be an ordinary word, such as `factory` in a path. The form's model prose gets mentions and cross-references as inline code, since submitting the issue would otherwise notify or link them. The changed-name listing, its fetches, the `comment` job's plugin checkout, its App token's `contents: read` and its `GITHUB_TOKEN` permission (`permissions: {}`) are gone, and `hub notify` no longer takes the published checkout. `pr_eval`'s explanation is posted inert: code spans stay, links, emails, mentions and issue references become code spans, and HTML and markdown punctuation is escaped. Cut text leaves fixed markers (`[left out to fit the link]`, `[left out to fit the stats file]`, `[no text]`). The title stays built from checked values, and the form keeps its checklist.
Rejected: keeping the name listing as a redaction source (a changed file's ordinary-word names would still mangle useful prose, and it needs the checkout); rejecting texts with likely secrets (one long identifier would again cost a whole field).

### 2026-12-20: Run reports get a title and separate observed, cause and proposal boxes.
Why: a prefilled report opened with no title, and its one "What happened?" box held a single model paragraph per finding next to the timeline: too generic for someone, or a coding agent, to work out which factory rule to change. A PR evaluation's report also repeated its explanation as Finding 1, and reports from merged PRs had no review-round count.
What: the evaluators now write three public fields per finding (`observed`, `cause`, `proposal` with a way to verify it), ordered by actionability, about 300 characters each and accepted up to 500; `pr_eval`'s explanation keeps 450/800. `selfeval.check_finding` checks each field on its own, then the survivors together, so a name split across two fields is still caught. The form (`run-report.yml`) has a `[run report] ` title, an optional `builds` field and three boxes in place of `details`; code builds the title from checked values only (mode, the first finding's kind, stage and rule, or the outcome). Findings are numbered alike in every box and cut whole, from the last, to fit the URL and `retro-stats.json`. The PR evaluation's report carries the explanation only when it has no findings. The provenance marker now records review rounds and the stop reason, from the stats file beside the recorded intent; for older markers, `gather` takes the review rounds from the App's run-end comment link.
Rejected: a model-written title (it would be public in issue lists, and checked text could still be vague); the hub run id in the public form (it ties a report to the private hub); having `gather` download `out-*` artifacts or read the maintainer's diff (`contents: read`), deferred: the commit messages and comments it already reads cover most cases, and the diff would need its own size and privacy handling.

### 2026-12-19: Public explanations are asked for at about 450 characters and accepted up to 800.
Why: run 50491003360 posted its PR comment without the explanation (`it is over 600 characters`): the prompts asked for the same number the check enforced, and models can't count characters. The prompts now ask for 2 to 4 short sentences; the check still drops a longer text whole and never truncates. The job log also names why a finding's text was dropped.
Rejected: a `max_length` in the output schema, which Claude's structured outputs don't accept and which would fail a whole evaluation for one long field.

### 2026-12-19: Evaluation `comment` job requests `pull-requests: write`; `ApiError` logs HTTP status on line 1.
Why: live hub run 50490009053 failed posting an evaluation comment on a merged pull request (`POST .../issues/1/comments`) with `issues: write` and `pull-requests: read`, and `comment()`'s single-line error log hid the HTTP status.
What: `.github/workflows/compat-evaluate.yml` grants `permission-pull-requests: write` to the `comment` job's single-repository App token alongside `issues: write` (matching `compat-plugin.yml`); `factory/pr_eval.py`'s `ApiError` includes `HTTP <status>` on its first line.

### 2026-12-17: Closed factory PRs are evaluated after merge or close.
Why: a run retrospective sees only what happened before the PR opened; what the maintainer fixed on top or why they closed it without merging is only visible after the PR ends.
What: `factory/pr_eval.py`, `factory/prompts/pr_evaluator.md` and `.github/workflows/compat-evaluate.yml`, wired into `compat-factory.yml` nightly and on manual `workflow_dispatch` (plus `evaluate_only: true` to run without a compatibility run), whether or not there is a new IDE build. Three jobs keep the secret split: `gather` (read-only App token + hub `actions: read`, no AI login) finds up to 3 unlabelled factory PRs closed in the last 14 days, verifies each `compat-factory-provenance` marker against the hub's runs, compares the recorded factory head against the PR's final head (not the merge commit; base-only merges excluded; rewritten/missing/over-250 history reported as `unknown`), and collects bounded, redacted human commit messages and PR comments; `evaluate` (`factory-ai`, `permissions: {}`, no GitHub token) explains non-trivial cases (merged unchanged and silent unmerged closures are label-only, no AI call); `comment` (`factory-github`, `issues: write` and `contents: read`, no AI login) takes PR targets only from `gather`'s hash-checked record, re-checks public text with `selfeval.Guard` against the PR's commits, posts one comment with the explanation and prefilled report link, and adds `compat-factory-evaluated`. Respects `FACTORY_SELF_EVAL=off`. See [Evaluating closed PRs](design.md#evaluating-closed-prs).

### 2026-12-17: One review round with two reviewers replaces the review loop.
Why: in hub run 49784420744 the reviews after a small, good attempt 1 raised 2, 3, 2, 4 and 4 concerns, mostly one cosmetic colour difference that shows only with customised settings, and each answer grew the change, from +43/-38 to +167/-50 lines in the one source file it edits, until attempt 5 hit a usage limit. Every re-review read the latest fix as new code and found new concerns in it; the stall rule only stopped the loop later. A second vendor sees what one misses, once; a human reads the rest.
What: the coder and the verify loop run until clean (guard violations are now verify's blocking problems, before and after the review; publish keeps its own check). Then one round: the required reviewer (`FACTORY_REVIEWER`, with its quota fallback) and a second (`FACTORY_REVIEWER_SECOND`, new; `none` or unset is off; on CI with a Codex login `claude:opus:medium` beside `codex:gpt-6.2-sol:medium`), in parallel, blind, each in its own clean checkout with only its own vendor's login. The second is skipped over 50% of a quota window, at its limit, or when it fails; the run goes on. Each concern gets a kind from the reviewer (correctness, compatibility, tests, other), and the reviewer prompt makes a purely cosmetic difference under changed settings an observation. One attempt answers every concern in a never-committed answers file, fixed (how tested) or declined (why); a missing or invalid answer is unanswered. Then verify again, repairs only within the attempts left, no second review; a cleanup starts no new removal round. The PR lists each concern with its reviewer, kind and answer, and the commits after the review as unseen by a reviewer. It is a draft (`held_as_draft`) when a correctness or compatibility concern was declined or unanswered. Locally the gate shows the same list; `revise` fixes and verifies without a review, `retry_review` runs a new round. Attempts are counted launched and charged: a usage-limit stop whose edits were discarded isn't charged, and one with no new commit pauses without a verify. The pause block keeps the round, so a resumed run continues it; checked publishing marks a kept round untrusted and the resumed PR says so (dropping it would review every resumed branch twice). An older block, a round whose commit left the branch, or a base merged in since runs the round again. Removed: the re-review prompts and focused re-reviews, the stall rule (`concern_counts`), the deep tier (`FACTORY_REVIEWER_DEEP`), the coder's `deep-review:` question and the reviewer pace (`FACTORY_QUOTA_PACE_SLACK`).
Rejected: an automatic second look after the fix, by either reviewer. It is the loop this replaces: the answer is new code, and a reviewer reading it finds new concerns. The human reading the answers is the second look. See [Review](design.md#review).

### 2026-12-16: The retrospective sees the whole run, and the public report explains its findings.
Why: in hub run 49784420744 attempt 1 was a small, good fix. Five reviews then raised 2, 3, 2, 4 and 4 concerns, mostly one cosmetic colour issue that needs customised settings, and the change grew from +43/-38 to +167/-50 lines in the one source file it edits (+74/-69 to +435/-81 with tests and their data, which is what the timeline counts) before attempt 5 hit a usage limit. The retrospective missed the growth: it saw six transcript tails of 3200 characters and log lines cut at 500. Its public report held only classifications, which told a reader nothing they could act on.
What: the nodes record a typed `timeline` (attempts with their size, verifies, reviews, quota), and the evaluator gets it with every review's concerns. The prompt asks whether an earlier attempt was good enough, whether the later concerns affected users with default settings, and whether the change kept growing. Each finding has a public explanation of up to 600 characters. Code checks it and drops it whole on any secret, link, path, code or name from the plugin. Publish checks again with names from the commits it pushed, since compute runs agent-edited code. The form's "What happened?" is prefilled with the timeline and the explanations; the link limit went from 1500 to 6000 characters and the stats file's from 4 KB to 16 KB. The log line of a committed attempt gains its +added/-removed.
Review fixes: publish now restricts timeline specs to recognised model families, reads both committed versions even for mode changes, and omits explanations if the Git output or name list exceeds its cap. The name check handles spelling variants and ordinary project terms. An invalid citation costs only its finding, and a stalled review takes precedence when attempts also ran out.
Rejected: publishing only fixed sentences would restore the generic report. The prompt and the maintainer's read cover names the check can't know. Editing a bad text could still reveal what was cut, so the check drops the entire explanation. Without a login, GitHub accepted an issue link with 6000 characters of dummy text and failed at 7000; a signed-in form wasn't tried. See [Self-evaluation](design.md#self-evaluation).

### 2026-12-16: The coder starts at medium effort and retries higher; the main Codex reviewer is medium.
Why: on CI every coder attempt ran `claude:opus:high`, so a two-line API swap got the effort of a hard migration, and the main Codex review ran `codex:gpt-6.2-sol:high` over a small diff alike. For the retry rule: in hub run 49784420744 the build and tests passed after attempt 1; attempts 2-4, at high effort, answered only review concerns, and the reviewer still had 4 at the end, so effort didn't settle them.
What: on CI the coder starts at `claude:opus:medium`. An attempt after a failed build or verify, or the maintainer's revise, runs on the new `FACTORY_AGENT_RETRY` (`claude:opus:high`); a review that requested changes raises nothing, and that attempt stays on `FACTORY_AGENT`. The first attempt always runs on `FACTORY_AGENT`, though the baseline build fails, and a cleanup round after a clean verify (usages are still left) is progress, not a failure: it stays on `FACTORY_AGENT`. `nodes.coder_spec` uses the state and the `FACTORY_AGENT` and `FACTORY_AGENT_RETRY` settings without side effects. The quota reading and `FACTORY_AGENT_FALLBACK` then work on the chosen spec, and `FACTORY_AGENT_CMD` ignores both. The log line before an attempt names the spec it runs on and says when it is the retry spec (never "instead of", which the retrospective reads as a quota fallback). `run.py` refuses a malformed retry spec, or one naming another CLI than `FACTORY_AGENT`, at startup; a custom coder skips that check. The main Codex reviewer tier defaults to `codex:gpt-6.2-sol:medium`. Unchanged: the deep and fallback tiers, the Claude-only tiers, the self-evaluation models, the attempt and turn limits. Not measured yet; the risk is that the lower effort costs more attempts, so compare attempts and tokens per PR with earlier runs.
This departs from the earlier [rule requiring an A/B replay before lowering coder effort](open-items.md#ideas).

### 2026-12-14: Friction triggers a run retrospective.

Attempts, review concerns and stops can reveal gaps in the factory's rules even when the run never opens
a PR. The retrospective examines that run's checkpoint and available transcripts after compute, with a
quota check and a time limit. Its evidence and suggestions stay in the private report. The notification
links to a public issue form with validated run fields, and the PR body records the commits and run that
produced its head. See [Self-evaluation](design.md#self-evaluation).

### 2026-12-13: CI can run with only a Claude login.
Why: a maintainer setting up a hub may have only a Claude login. A separate Claude review still checks the coder's work, with less independence than a cross-vendor review, so the log and PR body disclose the shared vendor.
What: On agent runs, `codex-login` runs independently of `prepare` and checks `CODEX_AUTH_JSON` in `factory-github`. If the secret is empty, the job logs a notice and reports false. Compute validates the flag, skips Codex setup when false, and defaults to Claude for all review tiers. Hub variables can override the tiers, with startup validation for invalid specs and Codex tiers without a login. A configured Codex login must still restore and copy successfully, and reaching its usage limit still pauses the run.

### 2026-12-11: Build and tool directories stay out of commits; a branch that adds files there is rejected.
Why: a local run on a fork of getyourguide/paparazzi-plugin committed an empty Kotlin Gradle plugin session marker, `.kotlin/sessions/kotlin-compiler-<n>.salive`. `stage_all` unstaged added paths only under `build/`, `.gradle/` and `.intellijPlatform/`, and the plugin's `.gitignore` predates `.kotlin/`. No guard looked at generated files. The Codex reviewer saw the file but was asked for caller failures, and a full review got only the (possibly cut) diff, no file list; a re-review's scope would have excluded it once an earlier review had seen it.
What: one list of build directories (`.kotlin` added) feeds `stage_all` and `discard_changes`, matched in any case (`.Kotlin/` is `.kotlin/` on a case-insensitive file system; `git clean -e` gets a bracketed pattern per letter, since git folds case there only under `core.ignorecase`, with a trailing `/`: without it a plain untracked file named `.Kotlin` was kept too and blocked the tool's directory). `stage_all` lists additions with `--no-renames`: a tracked file deleted while an identical one appears under `build/` is a rename that `--diff-filter=A` missed, and the new guard would then reject every attempt's commit. Its unstaging uses `--literal-pathspecs`: as a glob, `build/a[1].txt` also unstaged a tracked edit to `build/a1.txt`. A new guard rejects a branch that adds files under those directories (vs the merge base, without renames; edits to files already tracked there stay allowed), in review and, for a ready PR, at publish; it catches commits made without `stage_all`. A local ready PR now runs the guards on its commit before the write, as CI's `publish.checked` does: a commit made at the human gate, then `approve`, went out unchecked; it is refused, and an approval still overrides only the model's concerns. The refusal goes back to a new, checkpointed gate that shows why, and that call exits 2 (`status=publish_refused`): a first version raised from `open_pr`, which stayed pending in the checkpoint, so the next `resume --action reject` was ignored and the earlier approve published the then HEAD. Under `--auto-gate` it still ends the run. The full review now gets the branch's file list as the re-review does, as `git diff --name-status --no-renames` (the `--stat` list didn't mark additions, so a modified wrapper jar could pass for an added binary; with renames, `old.txt` moved to `debug.log` read as R100, not A) cut at 10,000 characters: 20,000 files made a 1.4M-character prompt. `reviewer.md` asks for a concern on an added file no fix needs (build output, a tool's cache or session file, a log, a binary) and limits the caller-trigger rule to code concerns, and `rereview.md` makes such a file in the whole branch's list an exception to its scope. Not covered: `out/`, `bin/`, `.idea/`: Gradle, the IntelliJ Platform Gradle Plugin and the Kotlin Gradle plugin don't write there, and in some repos `.idea/` holds shared IDE settings, `bin/` scripts, and `out/` or `bin/` source or test-data paths. The coder's final output, which may warn about such files, still doesn't reach the reviewer or the gate: it's untrusted free text, not in the run's state.

### 2026-12-11: gh calls target origin's repository; a local run refuses a GH_REPO or push URL that disagrees.
Why: a local verify-only preflight on a fork of getyourguide/paparazzi-plugin showed gh resolving the repository to the parent: in a clone made by `gh repo fork`, upstream carries `gh-resolved=base`, so `gh api repos/{owner}/{repo}` and the PR lookups read the parent while the pushes went to origin. Nothing was pushed. A full run would have opened its PR, labels and comments on the parent. Only `run.py publish` pinned `GH_REPO`.
What: `repo_ops.gh_env` gives each gh call that names no repository `GH_REPO` from origin's URL and `GH_HOST=github.com` (an inherited `GH_HOST` redirected gh), in that call's environment only; `untrusted_env` drops `GH_REPO`, and `run.py publish` no longer sets it process-wide. github.com only: another host's origin keeps gh's own resolution and an inherited `GH_REPO` (GHES). `check_origin` refuses (exit 2) a `GH_REPO` naming another repository and a push URL to another repository than origin's; it runs before `start` (not `--from-prep`), `resume`, `detect` and `prepare`, and in `detect_target`, the graph's first node, for `langgraph dev`. `resume` of an unknown thread is a setup error, not a traceback. `github_repo` (moved from prep.py, with `public_url`) reads github.com's https/http, `ssh://` and scp-like forms, user info included (a token, or an `insteadOf` rewrite's); it matched `notgithub.com` before. A github.com URL it can't read and a failed `git remote get-url` fail the run instead of dropping the pin; errors print URLs without user info.

### 2026-12-10: Development moves to this repository; the hub keeps only its workflow and plugin list.
Why: since 2026-12-09 the hub ran this repository's code, not its own copy, and the run that day showed the whole path working, so changes made in the hub and cherry-picked here were a second copy to keep in step. Grilled by Codex (Luna) and Gemini (Neon); Gemini's proposal to wait for a Codex login refresh first was not taken, since the hub no longer runs the removed code and a fix would land here either way.
What: the hub repository keeps `plugins.yml`, its `compat-factory.yml` and the check that guards pushes here (private, since its deny list names what must stay private); the factory's code, tests and docs left it. A factory change reaches the hub as in operations.md, "Bump pinned versions": a commit here moving `compat-factory.yml`'s pins to it, then the hub copies that file. The hub has no Dependabot; this repository's proposes the action bumps.

### 2026-12-10: The hub runs end to end on the public workflow.
Why: the two 2026-12-09 entries left the secrets passed by name and the jobs' fetch from `job.workflow_*` unchecked on GitHub, and the nightly after the push never started: no run of any kind from 18:00 UTC to 10:22 UTC the next morning, with no Actions incident on githubstatus.com and the workflow file parsing (no failed run on the push). The schedule also missed its first night after the 2026-12-02 cutover, so a missed first night after a change to the hub workflow is the likely reading, not a cause found.
How: dispatches for terminalinker only, chosen to spend no Claude or Codex usage: a verify-only release run (48524736461; the latest release was already handled, so it stopped after prepare), a verify-only EAP run (48527074441; target 263.8311.30, verify clean in 12 min, compute's fetch and record check on the new path), then the same EAP build without verify-only (48530927232). A clean verify starts no coder and no review.
Result of 48530927232, every job green:
- plugins: the `uses:` check, the clone with the ancestry check and the hashed install passed; GitHub resolved the run job to the public compat-plugin.yml at ba99358.
- codex-login, prepare, compute, publish: each fetched the factory from the public repository at ba99358 (`job.workflow_repository` and `job.workflow_sha` filled), the App token was minted from secrets passed by name, codex-login restored and saved the Codex login (no refresh due), and compute's `Check Claude login` and `Restore Codex login` passed with the `factory-ai` secrets passed by name.
- publish: `[publish] Pushed tag compat-checked/263.8311.30` (`already_compatible`).
Not yet exercised on the public workflow: a Codex refresh and its save to `factory-ai` (due within days), a coder or reviewer call (`claude auth status` sees a token but doesn't validate it), and a PR opened by publish.

### 2026-12-09: The hub calls the public repository's workflow, pinned by commit.
Why: step 5 of the publishing plan. The code the hub runs is now the public repository's, so the public history is the record of what ran, and a hub elsewhere needs only this workflow file and a `plugins.yml`. The pin is a commit, not a tag: `export/check.py --history` admits only main, and a tag can move. Grill (Gemini Neon): `secrets: inherit` isn't documented across repositories outside an organisation, a commit pushed to any fork resolves through the parent's name, so the pin must be checked against main, and a test should keep the two pins equal. Until development moves to the public repository, this repository keeps its copy of the code as the source of the cherry-picks and as the way back: revert this change and the one before it (alone, that one can't fetch a private hub). The review (Claude Opus, Gemini Neon) found the tests checked the hub's inputs against the local compat-plugin.yml, not the pinned one, which the stand-in pin during review would have failed on GitHub; that a hub has no tests to keep its two pins equal; and the missing retries, Actions-policy prerequisite and hub-clone commands. Not yet run: compute reading the `factory-ai` secrets passed by name, which needs a night with work.
What: the hub's `plugins` job checks that the run job's `uses:` names `FACTORY_REPO` at `FACTORY_SHA` (a full commit id), clones the public repository's default branch (3 tries), refuses a commit not on it, and builds the matrix with that commit's factory. The tests check the hub against compat-plugin.yml both here and at the pinned commit (when the clone has it; the public repository's test run fetches the whole history). operations.md's hub setup is a private repository with a copy of `compat-factory.yml` and a `plugins.yml`, bumped by copying the file again.

### 2026-12-09: compat-plugin.yml's jobs fetch the factory from the workflow file's own commit; secrets are passed by name.
Why: step 5 of the publishing plan, a private hub calling the public repository's workflow pinned by commit. Called from another repository, the trusted jobs' `actions/checkout` would have checked out the caller, and the factory archive the hub built would have come from the hub's checkout, not the commit the workflow was pinned to. Grilled by Gemini (Neon); Codex was at its usage limit. Gemini found that `secrets: inherit` is documented only within an organisation or enterprise, and proposed `job.workflow_repository` and `job.workflow_sha` instead of the plan's two pinned commits and an archive for every job. Fetched by plain `git` without credentials rather than `actions/checkout`, so compute's `permissions: {}` token needn't reach another repository; an empty context fails the job instead of fetching the caller. The review (Claude Opus, Gemini Neon) added the retries `actions/checkout` had and tighter tests; both noted that this change alone breaks a hub calling `./` (an unauthenticated fetch can't read a private hub), so it reaches the public repository only together with the hub's switch to the public workflow. Environment secrets passed by name are documented by GitHub, but each job reading them fresh (the Codex login codex-login copies to `factory-ai` before compute) was tested only with `inherit`; the first hub runs check it.
What: each job fetches the factory into `.factory` from `job.workflow_repository` at `job.workflow_sha` (3 tries) and installs it from that commit's lock; the hub's factory archive and the `factory_artifact`/`factory_sha` inputs are gone. compat-plugin.yml declares the four secrets in `on.workflow_call.secrets`, and the hub passes them by name.

### 2026-12-09: Output is redacted on its way out; fork PRs don't count; local runs cut gh's and git's stored logins.
Why: the rest of the 2026-12-08 security review. History, review concerns and a CLI's limit message reached the run log and PR bodies unredacted (`summarize_agent_output` passed the agent's output tail through); only fixed variable names were known as secrets; `codex_login` printed its masks to buffered stdout and could raise with codex's output before masking a new login. A fork's PR from a `compat/<build>` branch marked the build handled (open items O and AC), so a stranger could stop the factory on a public plugin repo. Locally, build code the agent edited could use the maintainer's gh login and git credential helper. Grill: Codex asked to redact before the text spreads and to cover paused drafts; Gemini found the usage-limit message that bypassed `summarize_agent_output`, the temp directory a naive `GH_CONFIG_DIR` would leak per call, and pointer variables like `ACTIONS_ID_TOKEN_REQUEST_URL`. The first cut redacted only at two exits (the log and `_publish`); the full review (Codex Sol, Gemini Neon, Claude Opus) reproduced what that missed: a resumed PR's progress block, rendered at publish time from `intent.progress` in a job without the logins; texts cut or `<`-escaped before the exit saw them (the pause block's caps, `with_block`'s cut, the factory log's first lines of a multi-line key); a whole-body replace that could break the block's marker or a commit in it; error messages and tracebacks; commit messages; a lost login's error quoting codex's output with tokens no file showed; and a parent's `git -c` helper, which git reads after `GIT_CONFIG_COUNT`. The history reducer was not used, since the checkpoint stays on the runner.
What: `transcripts.redact` runs before every cut or encoding (`_pr_body`, `pause.render` on the block's texts, the usage-limit message, commit messages) and again at the exits (`run.log`, `run.py`'s error prints and an `excepthook`, `nodes._publish` outside state blocks and over `progress`). `secret_values` adds variables named as credentials, JSON-escaped forms and each line of a multi-line value. A lost Codex login's error leaves out codex's output; an unrotated one still shows it, masked first. `repo_ops._own_prs` drops `isCrossRepository` PRs from `branch_prs`, `open_prs` and `labelled_prs` (after gh's limit: 200 open fork PRs could still hide the factory's own). `untrusted_env` sets one empty `GH_CONFIG_DIR` per process, `GIT_TERMINAL_PROMPT=0`, and an empty `credential.helper` at the end of `GIT_CONFIG_PARAMETERS`, which git reads last. operations.md says what a local run and a LangGraph server expose.

### 2026-12-09: CI installs Python packages only from a hashed lock.
Why: the same review. Every job ran `pip install` of the factory, resolving its dependencies from PyPI at run time, including the three that hold the App key; a compromised or yanked release went straight in. Grill: Codex caught that the factory archive left out a new lock, so compute couldn't find it, and asked for wheels only; Gemini preferred `uv.lock` with `uv sync`, not taken: it would add `setup-uv`, one more third-party action in the trusted jobs.
What: `requirements.lock` (`uv pip compile`, Linux, Python 3.12, hashes, setuptools for `--no-build-isolation`) is installed with `--require-hashes --only-binary :all:`, then the factory with `--no-deps`, in every job, compute from the archive. The tests passed against the locked versions (langgraph 1.3.0), and every locked wheel downloaded for Linux with its hash. Refresh: [operations](operations.md#bump-pinned-versions).

### 2026-12-09: Actions are pinned by commit, the agent CLIs by version.
Why: the 2026-12-08 security review (all three families). A moved tag or a new npm release ran in the jobs holding the App key or the AI logins with no commit here choosing it; `@anthropic-ai/claude-code` was unpinned in CI and both CLIs in `langgraph.json`. Grilled by Codex (Sol) and Gemini (Neon) as part of one hardening plan; split into three commits (pins, Python lock, code) so one can be reverted alone.
What: every `uses:` is a commit SHA with its version in a comment, and `.github/dependabot.yml` proposes bumps; claude-code is pinned at 2.1.337, codex stays at 0.166.0. Tests fail on an unpinned action or `npm install -g`.

### 2026-12-08: The hub refuses to run from a non-private repository; protected paths match in any case and as whole components; PR bodies carry no local paths.
Why: a security review of the public repository before its visibility change (Codex Astra, Gemini, Claude), then a review of the fixes. A public copy of the hub would publish prepare's bundle, the coder transcripts and the Codex login's use for private code in its Actions artifacts and logs; dropping the transcripts upload alone isn't enough. The check can't cover this repo made public by mistake: the runs before it go public with it. `.private` is also true for an enterprise's internal repository. The coder could push `.Claude/settings.json`, which the case-sensitive check let through and a Windows or macOS checkout reads as `.claude/`, or a `.claude` symlink, which the trailing-slash patterns missed; `CLAUDE.local.md` wasn't protected at all. (`.GitHub/workflows/` never runs on GitHub; it is matched only because the check costs nothing.) The worktree's absolute path in the run history (`prepare_worktree`, `run.seed`) reached the PR body, with the runner's or maintainer's home directory in it, and so could an OSError's path from platform sources or a missing Codex verdict file.
What: the first step of `compat-factory.yml`'s plugins job and of `compat-plugin.yml`'s codex-login and prepare jobs fails unless the repository's visibility is `private`; a test holds every job that reaches secrets or uploads behind it. `repo_ops` matches agent config and `.github` case-insensitively, as whole path components, and adds `CLAUDE.local.md`. History names the worktree, not its path; platform-source errors keep their detail on a second line, which the PR body leaves out; a Codex review with no verdict file fails with its own message.

### 2026-12-07: The repository's history is published, rewritten; this repo stays the private hub.
Why: a fresh-history public copy (the earlier export plan) would lose how the factory got here, and this repo can't simply go public: its Actions logs and artifacts hold coder transcripts of private plugin code, and Codex's ChatGPT login is for private repos only. Plugin names and their PR numbers turned out fine to show; a plugin's private internals, the maintainer's time zone and a login's exact expiry are not. Grilled twice by Codex (Sol) and Gemini; taken: clean whole passages rather than keywords, scan every commit's paths, file versions, messages and headers and fail on what can't be read, prune no commits, rewrite a main-only clone with no tags or tool refs and push only the checked commit, publish an old-to-new commit map, and add public-only files as public commits rather than here. Not taken: Gemini's fresh snapshot (it loses the history) and dropping open-items.md.
What: ArtsiomCh/jetbrains-plugin-compat-factory (MIT) gets all of main, rewritten once by `export/rewrite.py` (git filter-repo): `plugins.yml` and `export/` dropped from every commit, private passages cleaned, dates moved to UTC at the same instants. `export/check.py --history` checks the result; the manifest now marks CLAUDE.md, history.md and open-items.md public, so `--worktree` holds them to the same rules. Until development moves to the public repository (a private caller of its reusable workflow, pinned by commit), public changes go there by cherry-pick.

### 2026-12-03: Checked publishing takes only the prepared run's write, and only its target's tag.
Why: Codex's review of the template-path removal: a tag intent was accepted when its commit was the prepared base, and the tag was derived from the record, so an earlier run's intent left next to a newer build's record (two builds can share a base commit) would tag the newer build as checked without a run. PR and tag intents carried no run id, so nothing tied a file to its record. On CI both come from one run's artifacts, so this guards hand-made and rerun publishes.
What: `nodes._publish` stamps the run's id (`op`) on every write it records; `publish.checked` refuses one whose id isn't prepare's `run_id`, and a tag intent whose tag isn't the prepared target's.

### 2026-12-03: The template-only paths are gone: an intent only from a prepared run, publishing only checked, no pinned paused PR.
Why: the deleted template was their only user (open item AI). `start --intent` beside a run that also reached GitHub, then plain `publish --intent`, published whatever the job running agent-edited code wrote; anyone wiring their own CI could pick that over the checked form. `detect`'s `paused_pr`/`paused_head` outputs and `start`/`prepare --paused-pr/--paused-head` (state `resume_pr`/`resume_head`, `nodes._pinned_resume`) carried a choice between two steps of one job; the hub's `prepare` detects and continues in one process.
What: `--intent` needs `--from-prep`; `publish` needs `--prep`, `--bundle` and `--repo` (the bundle may be absent for a tag or a hand-over); `detect` prints a preview (with the paused PR it would pick) and writes no step outputs. A local run still publishes directly. No standalone intent was pending: the template's runs ended on 2026-12-02. Grilled by Codex (Sol): no race added (prepare and a resumed publish recheck the head, label and base), and its test points were taken (stale intent and bundle dropped, a refused start keeps a waiting intent, checked publishing's retry and outputs, prep tests reach a paused draft through `--paused any` with no build to check); its two-commit split wasn't (one item, one review).

### 2026-12-03: The workflow template is deleted; the docs describe only the hub.
Why: with no plugin repo running it, `templates/compat-factory.yml` would drift from the factory unseen, and it put a write token in the job that runs plugin code, the exposure the hub removes. A setup without an App remains: local runs. The public docs still described it as the setup and had no hub setup at all (`plugins.example.yml` pointed at a section that didn't exist).
What: operations.md gets "Set up the hub" (private copy, one App with the union of permissions narrowed per job, two default-branch-only environments, a branch-rule canary, `plugins.yml`, `FACTORY_HUB_ENABLED`) and "Add a plugin repo"; the CI replay, rerun, pause test, transcripts and Codex login sections use the hub. design.md's CI setup and accepted risks describe the hub's jobs only. `codex_login`'s default environment is `factory-github`. export/check.py's deferred "known items" (all in the template) and `--strict` are gone. Grilled by Codex (Sol): accepted the export cleanup, the canary (GitHub documents private-repo environments for paid plans; the rule held on this Free-plan repo), the replay's restore timing, compute's remaining network and artifact access, the transcripts' privacy and the organisation mention caveat; the template-only CLI paths went to open item AI. The full review (Codex Sol and a fresh Claude reviewer) made the CI replay cleanup-only (a compat replay leaves a `compat-checked/` tag or a closed `compat/<build>` PR that later runs take as handled), a pause replay check for other paused drafts, onboarding check the plugin's own CI before any run and enable the hub only after the first plugin's checks, the canary run before any secret is set and cover both environments, and the App's install scope cover other accounts.

### 2026-12-03: The per-repo setup is deleted; the hub is the only way to run the factory.
Why: the hub has now published, paused and resumed (the entry below), which was the maintainer's condition for giving up the way back.
What: terminalinker 6e46e53 and ga_helper c5f91a0 delete `.github/workflows/compat-factory.yml`; both `compat-factory` environments are deleted with their secrets (CLAUDE_CODE_OAUTH_TOKEN, CODEX_AUTH_JSON, CODEX_SECRET_WRITER_TOKEN, FACTORY_GH_TOKEN, FACTORY_READ_TOKEN, and terminalinker's CODEX_SAVE_PROBE). The maintainer deleted the per-repo fine-grained PATs and revoked the two older Claude setup-tokens, keeping the hub's (2026-12-02). The per-repo Codex logins were left alone: "log out of all devices" would also end the hub's.
Rollback: none left. Running a plugin from its own repo again means restoring the workflow from `templates/`, new PATs and secrets, and a fresh Codex login for that repo (a copy of the hub's would break both).

### 2026-12-03: The hub's pause, publish and resume work end to end, shown on a replay of TerminaLinker PR 1.
Why: the hub hadn't published yet (open item AD, closed by this entry), and the ga_helper pause test (hub run 46956755589, `also_fix=deprecated`, FACTORY_FAKE_LIMIT=reviewer) ended `goal_not_met` without a PR: the coder left both usages with reasons (no replacement exists on both 233 and 263). ga_helper's one override-only usage (`AnAction.actionPerformed`, new on 263) ends the same way: a local rehearsal on the factory's rendered first-attempt prompt, with the 233 and 263 sources, left it with a reason (`ActionUtil.performAction` is missing on 233, 233's siblings are deprecated on 263, `ActionManager.tryToExecute` drops the calling dialog's data context), as an independent check had concluded. Neither plugin had a cleanup that reaches a review.
How (repeatable): terminalinker's default branch pointed at PR 1's base (`replay/pr1-base` at 75d7e40, whose only workflow is the disabled `compat-factory.yml`); FACTORY_FAKE_LIMIT=reviewer as a `factory-ai` environment variable, deleted by a watcher a second after compute's factory step started (a step's `env` is evaluated when it starts); a dispatch with `plugin=ArtsiomCh/terminalinker also_fix=deprecated target_build=263.7307.353`; then one with only `plugin` (`--paused any`), with the default branch restored once that run's prepare had finished: a resume hands over a PR whose base isn't the default branch (`nodes._resume_update`), and the later jobs use prepare's recorded base. Both runs finished before the nightly, so a new build that night couldn't publish against the old base (Codex's grill, Sol).
Result:
- Pause run 47096536126: one Opus attempt (10 min, $2.45 at list price) removed both deprecated `runReadAction` calls; the review hit the faked limit; compute logged `Recorded the pr write` and `publish_pending`; publish `[publish] paused`: PR 3, a draft by the App, labelled `compat-factory-paused`, based on `replay/pr1-base`, with the App's mention.
- Resume run 47101313675: prepare picked up PR 3. Sol asked for changes twice: after attempt 1, a click-time lookup sent through a background-only read (fails with lock-free typing on 263) and a wrong lock claim in the commit message; after attempt 2, a test that captured the lock-release helper's return value, `Unit` on 263 (the same miss as the 2026-11-25 replay, open item W). It approved attempt 3. Three Opus attempts, about $3.70 at list price in all; Codex's weekly window at 3%. Publish `pr_opened`: ready, unlabelled, the review in the body, a second App comment.
- PR 3 closed and both branches deleted. Its commits stay at `refs/pull/3/head` (2a0baf4) for later evaluations, next to PR 1's merged fix (c2aa83e) and PR 2.
Not exercised: the nightly's `--paused due` path; the schedule itself didn't fire on 2026-12-02, its first night.

### 2026-12-02: The coder picks the review's depth: Sol by default, Astra for an open question, Luna near a limit.
Why: the maintainer's own Codex use (the consult skill) runs Sol by default, Astra only when the caller can name a specific unresolved interaction and the limits allow, and Luna near the limits; CI's Codex login draws on the same account. The factory ran Astra (high) on every full review and confirmed each Sol re-review's approval with Astra, about 25 points of the 5-hour window per Astra review (2026-11-29), and a confirmation duplicated the review it confirmed.
What changed:
- One review per round, its model picked before it: FACTORY_REVIEWER (Sol high on CI); FACTORY_REVIEWER_DEEP (Astra medium) when the latest attempt's coder left a `deep-review:` line in its notes and `quota.reviewer_tier` allows it (5h < 85%, weekly < 90% and no more than 10 points ahead of the week's pace, codex-limits.mjs's level 0); FACTORY_REVIEWER_FALLBACK (Luna high) at 95% of either window. The run still pauses only at the actual limit.
- The coder is the caller that applies the Astra test, as Claude does in consult: it knows what it couldn't settle. The question leaves the notes the next attempt gets, is cleared by an attempt without one or whose edits were discarded, isn't kept in a paused PR, and goes last in the reviewer's prompt at every tier as the coder's unchecked claim, so a focused re-review may read outside the changed files for it.
- FACTORY_REREVIEWER and the Astra confirmation of a Sol approval are gone; focused re-reviews, earlier concerns and the stall rule don't depend on the model. The coder's quota rule (FACTORY_QUOTA_THRESHOLD) and its no-pace choice are unchanged.
Codex's grill (Sol, two rounds): on the first plan (Sol flags its own need for Astra, or Astra confirms every approval), that a reviewer judging its own blind spots is unproven and the confirmation was the 2026-11-30 safety net (open item AA). The maintainer pointed out that a confirmation duplicates a review and that in consult the caller picks the tier; the second round agreed the coder is the better judge than a triage call (one more call each round), and asked to keep the question out of the carried notes, clear it on failed attempts, pass it at every tier and let focused re-reviews follow it, all taken. Not taken: pausing at 98% as consult skips (a pause below the limit would need a reset time the reading doesn't give, so the draft would be due again the next night), carrying the question through a pause, and drafts for Luna or unconfirmed approvals (the maintainer merges every PR).
Full review (Codex Sol and a fresh Claude reviewer), applied: the marker missed in markdown (backticks, a bullet, bold), and lost in a notes file cut at 16 KB (now matched through markup and asked for as the first line); a wrap-up could keep a question about edits it undid (it must restate it); a question on an unchanged branch reused the last verdict (the question is part of the review key, kept in one helper with the pause block's); the question now says it is not an instruction; the Codex bucket is read when the server lists several, as the maintainer's own limits script does; public text named the maintainer's private tooling (now generic); stale docs (architecture, operations) and the log reason with a question but no deep spec. Not taken: pausing at 98% and carrying the question through a pause (as above). Rollout: both reviewers noted that an old workflow copy (Astra as FACTORY_REVIEWER, Sol as fallback) would run Astra (high) on every review up to 95% with the new code, so the plugin repos' copies are pushed together with this change.
Not yet checked: whether the coder's questions catch what an independent Astra review would (open item AF).

### 2026-12-02: Publishing refuses any ref but the factory's; plugin repos' own CI must not reach secrets.
Why: step 7 of the hub plan checked what a push or PR by the App can reach in the plugin repos. Nothing today: terminalinker, ga_helper and github-pr-comments-plugin have no repository or Dependabot secrets, no webhooks, deployments or Pages, a read-only default `GITHUB_TOKEN`, and no workflow on any branch that runs on push or PR (only `compat-factory.yml`, scheduled or dispatched; ga_helper's listed `notify-test.yml` is the deleted 2026-11-27 test). Their secrets sit in `compat-factory`, which only `master` may use. But the account is on GitHub Free, where private repos get no branch protection or rulesets (the API answers 403), so nothing on GitHub keeps the App's contents-write token off `master`.
What changed: `publish.execute` checks every write before any git call, not only one loaded from a file (`checked()` and in-process runs build their own): a `compat/` or `compat-cleanup/` branch that isn't the PR's base, or a `compat-checked/` tag, else `Refused`. `run.py --target-build` takes only that build format, so a local run fails at the start, not at publish. Onboarding gets a step for the plugin repo's own CI (operations.md): no secrets outside a default-branch-only environment and a read-only token (repository default and each workflow's `permissions:`) for workflows the factory's pushes, tags and PRs start, and none of the default-branch events (`pull_request_target`, `workflow_run`, `issue_comment`, `issues`) running the factory's branch; the same for installed CI services.
Full review (Codex Sol and a fresh Claude reviewer), all applied: both found that I had relaxed the build format to fit a test fixture, which let a `compat/263` PR be published that the paused-PR pick-up never resumes (the format is dotted again, the fixture fixed, `[0-9]` instead of `\d`); Codex, a default branch named like a factory branch passing the check (now refused when the branch is the base) and the repository's workflow permission being only a default; the fresh reviewer, the step numbering in operations.md, the tag and comment events, and the design bullet's place and wording.
Codex's second opinion (Sol): agreed; asked to check webhooks, deployments, Pages, Dependabot secrets, runs and check suites on the factory's branches (all empty) and installed GitHub Apps (ChatGPT Codex Connector and Claude, from the maintainer's settings page). It also noted that GitHub documents environments in private repos as Pro or higher, so the branch rule, tested on 2026-11-25 in a scratch repo, is checked again on the hub before cutover (open item AE, step 8). Not done: a second App for the hub's secret writes (one more key, kept in the same environment).

### 2026-12-02: The hub workflow runs each plugin as prepare, compute and publish jobs, off until enabled.
Why: steps 5 and 6 of the hub plan (open item AE), in one change, since the workflow can't be written without the secret layout. Nothing runs until the repository variable `FACTORY_HUB_ENABLED` is `true` (step 8); the plugin repos' own workflows are unchanged.
What changed:
- [compat-factory.yml](../.github/workflows/compat-factory.yml): a run-level concurrency group; a `plugins` job reads `plugins.yml` (`hub matrix`, [hub.py](../factory/hub.py): only `repo: owner/name` entries, no duplicates) and archives the factory's code (`factory/`, `run.py`, `pyproject.toml`) as an artifact; a matrix over the plugins, one at a time, calls [compat-plugin.yml](../.github/workflows/compat-plugin.yml).
- Per plugin: **codex-login** (factory-github, an App token for the hub repo narrowed to environments write) refreshes when due, saves the login there when it changed and copies it to factory-ai on every run; **prepare** (factory-github, an App token for that one plugin repo narrowed to contents, pull requests and issues) runs `run.py prepare` and notifies a hand-over; **compute** (factory-ai, `permissions: {}`, no checkout) gets the factory and the prepared run by artifact id, checks them against the hashes the trusted jobs output, and runs `start --from-prep --intent`; **publish** (factory-github, a fresh App token) runs `publish --prep --bundle --repo` on compute's untrusted output and notifies.
- [codex_login.py](../factory/codex_login.py): `--env` names the environment holding the login and `--copy` the ones that get a copy (probed before a refresh, written on every save). Without them nothing changes for the template.
- PyYAML is a direct dependency.
Codex's grill (Astra, for the artifact and environment interactions): agreed with the job split and found these, all taken: a hub-wide codex-login would let a run of several 6-hour plugins outlive the 2-day refresh margin, so it runs per plugin; `git archive HEAD` would have handed compute the private `plugins.yml` and docs, so only the code is archived; artifact names carry the run attempt (a re-run's upload would collide) and the plugin key; compute's output is downloaded apart from the factory's code; `github.event_name` in a called workflow is the caller's, so it isn't passed. Rejected: passing secrets by name instead of `secrets: inherit` (environment secrets are read by the called job's own `environment:`; the hub holds no repository secrets). Its suggestion to keep steps 5 and 6 as separate commits: the maintainer's call at commit time.
Full review (Codex Astra and a fresh Claude reviewer), all applied: both found that re-running a failed publish looked for compute's output under the new attempt's name, stranding the work (now by the artifact id compute outputs, still checked by `publish.checked`), and that compute didn't require prepare to have succeeded (an empty artifact id downloads every artifact of the run; publish now also requires a non-empty id). Codex: a verify-only compute still held the Claude login (now empty), and an earlier plugin's compute holding the artifact token could take a later upload's predictable name and fail it (names get a random part drawn in a trusted job or before plugin code runs). The fresh reviewer: 1-day retention was shorter than a run of several plugins (now 7 days); notify compared the PR URL case-sensitively; the template's probe error had lost the PAT's name; the setup notes named `APP_ID` where the workflow reads `APP_CLIENT_ID`.
Accepted risks, new with the hub: every plugin shares one Codex login, so compute code that spends its refresh token breaks the reviewer for all (Codex suggested per-plugin logins or a trusted token service: not now); a compute whose code gets hold of the runner's artifact token can read the same run's artifacts of the plugins before it (their bundles and transcripts).

### 2026-12-02: A retried publish recognises its own finished write; a hand-over leaves a taken-over PR alone.
Why: publishing runs as a step of its own (and in the hub, a job that can be re-run). A lost response left two gaps (open item AC): finishing a resumed PR whose label removal went through but whose last body update failed came back `already_handled`, with the state block in the body and no notify; a hand-over comment could be posted twice. And a hand-over wrote to a PR without checking it was still the factory's.
What changed ([publish.py](../factory/publish.py)):
- Each run has a random `run_id` (set by `detect_target`, so every way into the graph has one; carried in a prepared run's record, where checked publishing takes it from), the id of its one write. The write that unlabels a paused PR first leaves `<!-- compat-factory-done <id> -->`: in the body when finishing, in the comment when handing over. The label goes last. A retry that finds the PR unlabelled with that marker returns the write's result without touching the PR; without it, the PR was taken over.
- A finished PR keeps its hidden state block: stripping it after the label went was the step a lost response broke, and no run picks an unlabelled PR.
- A hand-over checks first that the PR is still an open, labelled draft at the head the run saw (`lease`), comments unless its marker is already there, then unlabels. Anything else is `already_handled` with nothing written.
- Checked publishing refuses PR text holding a done marker too.
Codex's grill (Sol): rejected my first idea of recognising our own retry by the pushed head and block, which a maintainer's takeover right after our body update would also match, breaking "removing the label takes it over silently". It proposed the completion marker. Its other points: a per-write id must stay the same across a node's NET_RETRY (hence `run_id`, not a fresh id per attempt); a takeover between the check and the hand-over comment still gets the comment (accepted). The random id needs no author check: only readers of the run's artifacts know it before it's posted.
Full review (Codex Sol and a fresh Claude reviewer), all applied: the marker went at the end of the body before the cut to GitHub's limit, so a long body lost it (now appended after); `run_id` was set by `start`/`prepare` only, so `langgraph dev` got a new id per retry (now `detect_target`); checked publishing took the id from the untrusted run (now the record's); the early "already finished" return also needs the pushed head, the base and, for a ready PR, that it's no longer a draft (a takeover in the seconds between the final update and the label removal still reads as finished); a hand-over retry that finds its comment on a still-labelled PR someone pushed to removes the label; detect hands over a labelled draft holding a done marker instead of resuming finished work; the "couldn't mark ready" comment is posted once, and only when the PR is still a draft (a lost response from `gh pr ready` looked like a failure).

### 2026-12-02: A prepared run's write is published only as prepare recorded it allows.
Why: the third step towards the hub. The offline part of a prepared run ran agent-edited Gradle code with write access to its runner, so the intent and commit it hands over are untrusted; the publishing job holds the App token.
What changed ([publish.py](../factory/publish.py) `checked`, [run.py](../run.py)):
- `start --from-prep` writes `<intent file>.bundle` (the branch, whole history) when its write pushes a commit. `publish --prep --bundle --repo` (all three or none) rebuilds the repository from prepare's bundle, imports only the run's branch from its bundle (size-capped, `--no-tags`, a commit), and rebuilds the intent from the record: repository, branch, base, PR number, URL and leases from the record; the commit from git; only the kind of end and the PR's text from the intent. New PR branches get an explicit lease (`refs/heads/<branch>:<prepared tip>`, empty: must not exist) instead of the fetched tracking ref.
- Checks: the kind fits the record; the commit descends from the prepared base (new PR) or prepared head (resumed: contains the PR head and any base merge); a tag only at the prepared base and never from a cleanup; no `.github/` or agent-configuration path on any push (by `--no-renames` file names, drafts included); all guards when the result is ready, on the same `base...head` diff review saw; title and texts within GitHub's limits; `progress` with exactly a pause block's fields. Pause blocks (a first pause's too) are rewritten with prepare's target, the pushed commit, an empty pending head and the first pause's time (prepare's, or the publisher's clock for a first pause), and with no review state; attempts can't go below prepare's. The log line and label text are the publisher's (a run's text must not reach workflow commands), and gh's repository comes from the record (`GH_REPO`). A refusal (`publish.Refused`) exits 2 with `status=publish_refused` on one bounded line, not retried.
- For every publish, prepared or not: an open PR from the branch at another commit stops the push (only cleanup runs checked this before), asked of GitHub by head branch (a repo-wide list is capped at 200), and a fork's PR with the same branch name is ignored; pushes pass `--no-follow-tags`; `gh pr create` gets the body on stdin. A pause block's reason is capped, its times must be finite numbers (a NaN `paused_at` never expired), and `with_block` strips blocks until none is left. Intent fields are type-checked when loaded, and "ready" with a pause block is refused.
Codex's grill (Sol): the points above. Deferred to the next commit, since they change today's live publishing: the retry gaps (open items, AC) and rechecking a hand-over's PR before writing. Documented, not fixable here: a tampered run can mark a build checked or publish code that passes the guards (it vouches for its own verify and review); the plugin repos' own CI runs whatever a pushed branch holds, which step 7 of the hub plan checks for exposed secrets.
Full review (Codex Astra, chosen for the trust boundary, and a fresh Claude reviewer), all applied: both found a pause block smuggled through the PR body (removing the allowed block joined the text around it into one `parse` read first; reproduced) and the run's text reaching the log (unknown field names in a refusal, the body in a failed `gh pr create`'s command line). Codex found that a forged rejection kept as review state would narrow the next run's review to an empty diff, so checked blocks now carry no review state at all, at the cost of a full review on resume; the fresh reviewer found NaN times, an uncapped reason, and malformed progress crashing (exit 1) instead of being refused. Also applied: the head-branch PR query, the publisher's clock for a first pause, the attempts floor, and the result bundle named after the whole intent file and cleaned up only for prepared runs.
Not used by CI yet; plugin repos' workflows are unchanged.

### 2026-12-02: A run can be split after its worktree is prepared, and continued without GitHub.
Why: the second step towards the hub (previous entry). The job that runs the agents and Gradle must start with no GitHub credential, so everything before the first plugin code that needs one (detect, the fetch, a resumed PR's checks and base merge, a hand-over) moves to a `prepare` step that hands its work over as files.
What changed ([prep.py](../factory/prep.py), [run.py](../run.py)):
- `run.py prepare` runs the real graph (its routes and retries) on an in-memory checkpointer, stopped before `bump_versions`, and writes `prep.json` and `work.bundle`. A hand-over is published there and leaves no record; an earlier run's record is deleted first. Without `--base` it asks GitHub for the default branch, which the template still does in shell.
- `start --from-prep` rebuilds a new repository from the bundle, checks every ref against the record, sets origin to the plugin's URL without credentials (no node fetches, and the run holds no token; `run.py publish` then pushes from there), and seeds a new thread with `update_state(..., as_node="prepare_worktree")`, so the graph's own route goes on to `bump_versions`. Tried on LangGraph 1.2.23 first: the route, the history reducer and `interrupt_after=["verify"]` all hold. It requires `--intent` and `--auto-gate`, and refuses target arguments.
- The record keeps the run state minus runner-bound keys (paths, the consuming run's options). It's a denylist, not an allowlist: the record comes from trusted prepare, and an allowlist that forgot a key would silently drop resume state (review, goal counts); a stale path would fail loudly instead.
- Also recorded for publish's later checks: the origin URL, the bundle's sha256, the base commit, and the branch's fetched tip or its absence (the explicit lease Codex asked for). A resumed PR's lease stays its pre-merge head (`resume.head`), while the bundle's head may be the merge commit.
- Prepare refuses a shallow checkout and owns verify-only: a verify-only prepare refuses `--paused`, so it can't hand over or continue a paused PR, and `start --from-prep` takes verify-only from the record.
- Tags go into the bundle: a plugin build may read them (`git describe`).
Codex's grill (Sol): agreed with merging the producer and consumer into one change and keeping CI unchanged; its points are in the list above. Rejected: an allowlist of state keys (reason above). Hooks: prepare runs no plugin code as long as its checkout has no hooks or filter drivers configured, as a fresh CI checkout hasn't; `.gitattributes` alone can't run one, but nothing enforces the checkout (only the resume merge turns hooks off).
Full review (Codex Sol and a fresh Claude reviewer), all applied: both found that a run continued from a prepared one couldn't publish, as its origin was the bundle file (now the plugin's URL); the record's origin URL loses any credentials; a relative `--out` resolves against the caller, not the plugin checkout git runs in; the shallow check runs before the graph, which could otherwise hand a resumed PR over for unrelated histories; the default-branch lookup is retried; a missing or partial record and a mismatched base, product or channel are setup errors; a failed rebuild removes what it made (Windows needs git's read-only object files made writable first). A test now runs prepare, the offline run (failing on any gh, ls-remote, push or non-bundle fetch) and publish against a bare remote. Rejected: detect's `--base` default differing from prepare's: the template passes `--base`, and the hub will use only `prepare`.
Not used by CI yet; plugin repos' workflows are unchanged.

### 2026-12-02: CI records the run's GitHub write, and a later step carries it out.
Why: first step towards running every plugin from the factory repo with a GitHub App and no per-repo PATs. An App's installation token lasts an hour and a run up to six, so the token can't be minted before the agents run; it has to be minted for a short publish job at the end. That needs the run's writes as data, made after the agents and Gradle finish. All of them are already in the terminal nodes, and none of the agents or Gradle need GitHub.
What changed ([publish.py](../factory/publish.py)):
- `open_pr`, `escalate`, `pause`, `hand_over` and `no_changes` build a `publish.Intent` and either carry it out (local runs, tests: the same calls in the same order as before) or, given `start --intent FILE`, record it and end with status `publish_pending`. `run.py publish --intent FILE` carries it out with detect's retry loop and writes status and pr_url for the notify step. `start --intent` deletes an older file first, so a run that ends without a write can't leave the previous run's for the step.
- The status comes from the kind of write (a first pause: `paused`; a resumed PR left paused: `still_paused`; ...), not from a recorded field, since the notify step trusts it. A resumed PR's intent carries the run's progress; the pause it came from (role, AI, reset, first pause) is still read from the PR at publish time.
- A new PR's push sends the recorded commit (`<sha>:refs/heads/<branch>` with the branch's lease) instead of the local branch, so the step pushes what the run recorded; the lease is the same remote-tracking ref as before. The tag push now has the other pushes' 5-minute timeout.
- `run.py publish` refuses a record no node writes: a push without a full sha (an empty refspec source deletes the remote ref), a branch other than `compat[-cleanup]/<build>`, a tag other than `compat-checked/<build>`, a resumed PR without its number or lease.
- The template runs the factory with `--intent`, then a `Publish` step with the same token, and the notify step reads that step's outputs. Same job, so the risks are unchanged.
Codex's grill (Sol): agreed the writes are terminal and nothing between prepare and publish needs GitHub; asked to push the recorded commit rather than the live HEAD, to derive the status, to declare `intent_file` in the state (a TypedDict input key) and to roll the template out to one plugin repo first. Its other points (keep the worktree path and the lease out of the record, take them from a trusted prepare step) belong to the job split and wait for it. Two retry gaps it found are older than this change (open items, AC).
Full review (Codex Sol and a fresh Claude reviewer): applied the record validation above, a refused `start` no longer deletes a record still waiting for `publish`, and the local replay's GitHub stub moved to `publish.execute` (the old one stubbed a function that no longer exists, so a replay that escalated would have pushed). Deferred to the job split: the new PR's lease is still `origin/<branch>` as fetched by the run; once publishing runs in its own job, a fetch there could move it, so prepare will record the expected tip.

### 2026-12-01: In a cleanup, a replacement must keep what callers rely on, or the usage stays; a non-deprecated sibling may bridge a missing successor.
Why: ga_helper PR 3 (deprecated cleanup, 233 to 263) went the wrong way for five attempts, and the maintainer rewrote it.
- The Kotlin `runReadAction` notice names `ReadAction.nonBlocking` or `runReadActionBlocking`, and the second is missing on 233. With the blocking sibling banned (2026-11-25), the coder took `nonBlocking`. A restartable read reruns its callback, and the usage query's processor has side effects. The reviews of attempts 3 and 4 (5 and 4 concerns) raised only consequences of that and of the colour change: cancellation swallowed or blocked, usages delivered twice or skipped, callers missed. Attempt 1's review had already flagged a retry walking stale PSI. Each round the coder added machinery (two-phase delivery through range pointers, delivered sets).
- `createTextAttributesKey(String, TextAttributes)` was already deprecated on 233 and isn't scheduled for removal. The prompt allowed leaving a usage only when its replacement was missing, so the coder took the fallback-key overload and lost the bold defaults. The reviewer then proposed per-scheme XMLs itself, and the next review flagged the colour-blind colours they lacked.
- The maintainer's fix (ga_helper 63343a7): `Application.runReadAction(Computable)` at all three sites, one blocking read around walk and delivery as the platform's `MarkdownDirectUsageQuery` does, and the attributes key left as it was. TerminaLinker's merged fix (c2aa83e) made the same choice. Kept from the factory: rethrowing `ProcessCanceledException`, the tab title's read action (263 calls it on `Dispatchers.Default` without a lock), a bold+bold=italic bug, and a test.
What changed ([agents.py](../factory/agents.py)):
- **Bridging sibling, per call site:** where a caller of that call site needs exactly the old behaviour (one blocking read around a callback with side effects; being on the EDT isn't enough) and no replacement the notice names keeps it on the oldest supported build, a public, non-deprecated sibling may bridge the builds. "No named replacement keeps it", not "the named one is missing": `nonBlocking` exists on 233 but restarts. Both reviewer rules that rejected the sibling (renamed behaviour, an API documented as one to avoid) allow it, and the reviewer judges each bridged site on its own, so one qualifying caller can't carry a blanket rename (the TerminaLinker PR 1 failure). The commit message cites the sibling on both builds, names the caller and says why each named replacement doesn't keep the behaviour. This gives up the verifier's reminder that 2026-11-25 kept the deprecated call for.
- **Keep the contract or leave the usage:** before replacing, the coder works out what callers and users rely on (runs once, cancellation, the lock results arrive under, defaults in every scheme). If keeping that would take new machinery, it leaves the usage with a reason. In a cleanup run the reviewer asks to revert such a replacement and doesn't propose new mechanisms, and the coder's retry prompt says the same. Neither applies to a fix for a blocking problem, which can't be left.
- **Reverted usages get a reason:** the coder's list numbers the usages still reported, then those the branch replaced (marked), so a reverted one can be given a reason. On a resumed run those come from the pause block, whose texts are cut at 300 characters; a reason given for a cut text counts for the full one (`repo_ops.reason_for`). A revert raises the usage count, so the route goes to review, not to another attempt; if every removed usage is reverted, the count is back at the baseline and the run ends without a PR, dropping any other fixes on the branch (deliberately unchanged: ship only real progress).
- **Old usages:** a usage that the oldest verified IDE and the newest both report (the verifier writes the same line for every IDE) is marked in both prompts as not new on the target: replaced only by a drop-in that changes nothing callers rely on, else left. Marked, not filtered: a filter would change the goal counts, resume and no-progress logic.
Rejected: a stall trigger on the same file rewritten in consecutive attempts (noisy; a real fix can take several rounds in one file).
Not yet run: check on the next cleanup run that the coder lists caller contracts and leaves usages it can't replace cleanly.

### 2026-11-30: Spend less quota per PR: stop stalled review loops, carry notes between attempts, re-review on Sol, pace the reviewer.
Why: the maintainer saw CI spend several times what the same job costs locally. Measured on ga_helper PR 3 (runs 2026-11-28..30): 7 cold Opus attempts (66-124 turns, 4-12M cache read, ~20 points of Claude's 5-hour window each) and 6 Astra reviews (0.7-3.1M input, 100-200k uncached, ~25 points of Codex's). Per call that matches local work: a local session evaluating TerminaLinker PR 1 was ~1.5 CI attempts, and local Codex sessions on the same account cost the same per uncached token, about 1 point per 5k on Astra, 3-5 times less on Sol. The multiplier was the loop: the reviews raised 3, 3, 3, 4 concerns, mostly new each round, as the coder rewrote the same searcher, and every attempt started cold and read the same plugin and platform files again. Within an attempt, context grows ~2k tokens a turn (content greps over the platform tree, whole-file reads), and cache reads, ~70% of an attempt's cost, grow with turns times context.
What changed:
- **Stalled loops:** `review` counts the concerns of each model review that requests changes (`concern_counts`; reset on approve and on a maintainer's revise; kept in the pause block). When the last two re-reviews raised no fewer than the review before each (`routes.stalled`), the run escalates (or stops at the gate) with attempts left, saying why. Counts, not concern identity: a reviewer rewords what it repeats. The coder is told to answer each concern with the smallest change; the reviewer to raise as concerns only what must change before merging, each with a trigger a real caller can produce.
- **Notes:** each attempt keeps working notes (platform facts with file:line, callers with thread and lock, failed approaches) in a fresh `.factory-notes-<hex>.md`, read and deleted before anything is staged, also from stopped attempts. The next attempt gets them, marked unchecked. Not in the pause block: the PR body is as readable as the repository. The coder is also told to search before reading and to read line ranges.
- **Reviewer:** a focused re-review runs on `FACTORY_REREVIEWER` (CI: Sol); its approval is confirmed by `FACTORY_REVIEWER` (Astra), so every approval comes from the main model unless that can't run (quota, time, two failures; logged). The confirmation is focused only when the rejection before was the main model's own; otherwise it reviews the whole branch, since a focused prompt would leave out the rounds only the cheaper model saw. A full review starts a new stall series. The PR and the log name the model. Codex's `--json` event stream (it runs `--ephemeral`, so nothing else is left) goes to the artifact as `review-<attempt>/codex-events.jsonl`, and the log gives its command count and output size.
- **Pace:** besides the 75% threshold, the reviewer falls back once a window of a day or more is used `FACTORY_QUOTA_PACE_SLACK` points (default 10) ahead of an even spend over it: a night of reviews shouldn't empty the week's quota.
Rejected: a fixed cap of 2 review-driven attempts (Codex's suggestion; the maintainer chose 5, and the stall rule ends churn too), pacing the coder (Sonnet attempts could take more rounds and spend what the switch saved), accepting a Sol approval unconfirmed, pre-extracting each deprecated API's notice into the prompt and a Sonnet research subagent (smaller or less certain savings; revisit with the reviewer's events and the coder's transcripts).

### 2026-11-29: 5 fix attempts, with a guard on the CI job's time.
Why: ga_helper PR 3 escalated after 3 attempts (one lost to a usage limit) with 5 substantive review concerns, mostly regressions the last attempt made, so another attempt had concrete work. But 5 attempts at their 70-minute limit, with verifies and 30-minute reviews, don't fit GitHub's 360-minute job, and a killed job loses the runner's commits.
How: the workflow's first step sets `FACTORY_JOB_DEADLINE` (start + 355 min). Before the coder and before a model review (both before their quota probe and sources download, and again after), before a verify and before a review's retry, the run checks what's left against what the phase needs plus what follows it (budget.py: an attempt at least 25 min, plus 5 for its message recovery, 15 for a verify, 30 for a review and 10 to publish). The coder's and the verify's timeouts are cut to fit; an attempt or a verify cut by the deadline counts as time, not as an attempt or a build failure, and the attempt's edits are kept as a patch. When a phase can't start, the run pauses its work like at a usage limit (role `time`, due at once; a usage limit's later reset wins), also on a bump-only branch once attempts were spent, so a build too hard for one job isn't restarted every night; with no commit at all it ends `out_of_time` (exit 1). A resumed run whose PR head is the commit of its last clean verify keeps that verify's goal comparison (even after a base merge), so a pending cleanup fix isn't read as a stall; the PR says when its latest commit wasn't verified.
Rejected: 4 attempts (Codex's suggestion; with the guard, a fifth costs only quota, and what doesn't fit moves to the next night), a deadline shared with publishing (best effort: pushes get 10 min, GitHub calls 5).

### 2026-11-29: Work stopped by a usage limit waits in a labelled draft; a later nightly run continues it.
Why: with an outage only escalated, the maintainer took over every draft by hand, and a reviewer outage left its build skipped for good (detect skips a build with a PR). The maintainer chose to resume instead, but not at the reset time: the coder's Claude subscription is theirs and kept free in the day, so the trigger is the next nightly run.
How:
- **Pause:** on a CI run, a confirmed usage limit with work on the branch (a reviewer at its limit; a coder at its limit with attempts left) goes to `pause`: a draft labelled `compat-factory-paused` with a readable note and a hidden state block ([pause.py](../factory/pause.py)): target, attempts launched (discarded ones too; a quota-skipped launch no longer counts), goal baseline, the last review (so an unchanged head keeps its `request_changes`), leftover reasons, the AI, its reset time, the first pause time and the pushed head. Other review failures still escalate.
- **Pick-up:** with no new build to check, a nightly run (`--paused due`) takes the oldest paused draft whose reset has passed; a manual run without inputs (`--paused any`) takes one at once. The workflow's detect step chooses it from the block (it runs before the CLIs exist), pins the PR and its head for `start`, which checks both again. The run starts from the PR head, merges a moved base in (a conflict hands over), verifies, and follows the normal routes with the attempts left.
- **Publish:** the commit about to be pushed, with this run's attempts and review, is written to the block first, then pushed with a lease on the head the run started from; title and body follow (block kept), then `gh pr ready` on success, the label, and the block last. A run that dies anywhere leaves the PR resumable, its push recognised (`pending_head`) and its attempts counted; a retry of the node accepts its own push and readiness. The block keeps within 30,000 characters, dropping what a resume can do without first (the stored review last, which then means a fresh review).
- **Hand-over** (label removed, a comment, the owner mentioned): a merge conflict, a head the factory didn't push, a PR retargeted to another base, an unreadable block, more than 7 days paused, or a resumed run that would end without a PR. Removing the label, closing or marking the PR ready takes it over silently; a run that finds that mid-way publishes nothing.
Rejected: restoring the SQLite checkpoint (it holds the old runner's paths), a branch plus a marker without a PR (the next run overwrites such a branch), a polling cron or external scheduler (needed only for resuming at the reset time), authenticating the block (single-maintainer private repos; a hand edit can change timing, budget or PR text, not code, which is verified and reviewed again), a clock cutoff for late cron starts (the nightly run already has that exposure), waiting for the plugin's CI before marking ready (merging stays the gate).
Unverified: `gh pr ready` with the fine-grained PAT (on failure the run comments instead). Test on CI with the repository variable `FACTORY_FAKE_LIMIT` ([operations](operations.md#paused-prs)).

### 2026-11-29: An unavailable AI never loses the run's work; quota readings switch to cheaper models.
Why: ga_helper's `also_fix=deprecated` rerun (run 46142651086) committed two attempts, then the second Codex review hit CI's ChatGPT usage limit. The reviewer's `RuntimeError` survived LangGraph's one retry and crashed `run.py`; the commits existed only on the runner. A coder at its usage limit would have had its attempt discarded and burned the rest the same way.
What changed:
- **Reviewer:** any failure of the reviewer call or its verdict (a CLI error, no verdict file, an invalid verdict, a lost login) is caught in `review`. It is retried once there, except a usage limit or a login error. Then the run escalates as a draft PR, or stops at `human_gate` locally, where `retry_review` reviews again later. The last review that ran stays in `review` for the next re-review; the failure goes in `review_unavailable`, and the PR body shows it with the last review's concerns. It never goes to `fix`, since nothing would check the result.
- **Coder:** a usage limit in the attempt, its wrap-up or the message recovery sets `agent_unavailable`: no more attempts, and the existing routes ship what the branch has (a cleanup with progress still gets its Codex review). When the branch holds nothing beyond the factory's bump, the run ends `agent_unavailable` (exit 1) with no PR or tag, since a bump-only draft would stop scheduled runs from retrying the build.
- **Stopped edits:** every discarded attempt's edits go to the `coder-transcripts` artifact as `attempt-N/edits.patch`, redacted and at most 2 MB, never to the branch: they're unverified, unreviewed and unchecked by the guards.
- **Back pressure:** before each coder attempt and model review the factory reads that CLI's quota ([gotchas](gotchas.md)). At `FACTORY_QUOTA_THRESHOLD` percent (default 75 since 2026-11-30, from 90; the maintainer's choice) of either window, the call uses `FACTORY_AGENT_FALLBACK` / `FACTORY_REVIEWER_FALLBACK` (CI: `claude:sonnet:high`, `codex:gpt-6.2-sol:high`); at the limit it isn't made and the paths above apply. A failed reading changes nothing. Each reading goes in the log. The coder's token is the maintainer's own subscription, so this also protects their daytime use.
Rejected:
- Waiting inside the job for the reset: Codex's was hours away, and the job has 6.
- Resuming the coder's session on another runner later, or pushing the stopped attempt as a WIP commit on the draft: fragile, and unchecked code on a branch. (The run's *committed* work is resumed since; see the next entry.)
- Dropping `--ephemeral` to read Codex's session file: the app-server call needs no model turn and leaves nothing behind.
- Skipping the verify after an outage when HEAD is unchanged: it saves minutes only on a rare path and needs a verified-SHA field.
Measured since (ga_helper run 46297617329, 2026-11-29): one Astra review took ~25 points of Codex's 5-hour window (49 -> 75 -> 100, then the last review couldn't run) and one Opus attempt ~20 of Claude's, so 90% switched too late; the default is 75%.

### 2026-11-28: A capped attempt is resumed once to finish; the cap is 160 turns; the coder's transcripts are kept.
Why: ga_helper's `also_fix=deprecated` run (5 usages, sources for 233 and 263) spent its only attempt's 80 turns in 14 min ($3.97 at list price), mostly reading. The edits were discarded and the cleanup ended with no PR, and the log couldn't say where the turns went.
What changed:
- **Wrap-up:** when the built-in claude coder hits the turn limit, its session is resumed once with the same tools and 20 turns, told to finish or undo what's in progress, keep it compiling and write the message (and leftover reasons). A message or reasons written before the cap are deleted first, and the prompt says so: they may describe work the wrap-up undid. Its time comes out of the attempt's 70 minutes (at most 15, skipped under 3). If it finishes, the attempt goes on as usual (message recovery, commit, verify, review); if not, the edits are discarded as before. A custom `FACTORY_AGENT_CMD` or Codex coder gets no wrap-up.
- **Cap:** 160 turns, the maintainer's choice; 80 had no data behind it and ran out on the first multi-usage cleanup.
- **Prompt:** take the problems one at a time, each finished and compiling before the next, so a wrap-up starts from complete changes.
- **Transcripts:** each coder session starts with its own `--session-id`, so it's found even after a timeout. After the attempt, its JSONL, its subagents' and its large tool outputs are copied with the known secret values replaced (the GitHub and AI tokens in the environment, the strings in Codex's `auth.json`) and records cut mid-write dropped, and the workflow uploads them as the `coder-transcripts` artifact for 7 days (not on verify-only runs). The agents and Gradle don't get `FACTORY_TRANSCRIPTS`, though the directory's path stays guessable (the 2026-11-24 accepted risks). The log gets a tool count per attempt (`Tools: Read 41, Grep 22, Bash(gradlew) 3`; Bash only as gradlew or other).
- **Job timeout:** 360 minutes (GitHub's cap), from 300: three attempts near their limit and four verifies no longer fit.
Rejected:
- An allowlisted transcript (tool names and timings only), Codex's suggestion: safer, but it drops what the coder read and why, which is what the incident lacked. The redaction covers the credentials the factory knows; the plugin repos are private, and a public one should drop the upload step.
- A deadline shared across the whole run; the wrap-up's share of the attempt's time and the higher job limit are enough for now.
- Retrying a discarded cleanup attempt: the wrap-up covers the case seen.
Tested: the factory's `run_coding_agent` with Haiku and a 2-turn cap (2.1.332): capped at 3 turns, the wrap-up resumed the same session, finished in 2 turns and wrote the missing files; the transcript was copied and summarised (`Write 3, Read 1`). Not yet on CI.

### 2026-11-27: A new PR gets a comment from github-actions[bot] that mentions the repo owner.
Why: the factory opens PRs with `FACTORY_GH_TOKEN`, the maintainer's PAT, and GitHub doesn't notify anyone of their own actions, so new PRs went unnoticed. `run.py start` writes `status` and `pr_url` to the step output, and the workflow's last step comments with `github.token`. It needs no new secret and reaches whichever channels the owner's @mention settings use. The step checks both values, and the agents and Gradle no longer get the Actions command-file variables (`GITHUB_OUTPUT`, `GITHUB_ENV`, ...): since a step now runs after the factory's, build code could otherwise pick its PR or poison its environment. The file paths stay guessable, so this narrows the 2026-11-24 accepted risk rather than closing it.
Cost: a PR whose run fails or is cancelled after `gh pr create` gets no comment, and a rerun can't add one, since detect then skips the build. The failed run itself is reported by GitHub's Actions notifications.
Rejected for now: a GitHub App or machine account as the PR author. That would also let the maintainer approve factory PRs, but it needs a key or a second account per repo, and an App token lasts 1 hour while the factory step runs up to 6. An alert of the factory's own (email, push) adds a service and its credentials. GitHub's "Your own updates" email setting is email only, also covers the maintainer's own comments everywhere, and may not cover a PAT's actions.
Tested: a github-actions[bot] mention posted from a throwaway workflow on ga_helper PR 2 notified the owner (2026-11-27). The step itself runs first on the next factory PR.

### 2026-11-27: A re-review gets the previous concerns and what changed since, not the whole branch.
Why: on ga_helper PR 2 the re-review of a comment-only fix read 375k tokens, re-judging a branch the first review (1.1M) had already seen.
How: after a model review that requested changes, the next one gets those concerns, the concerns of earlier re-reviews since the last full review (to check their fixes weren't undone), the branch's file list, the diff since the reviewed commit, and the branch's whole change to the files that diff touches. It repeats each unresolved concern even where the changes don't touch its line, judges what the changes since break, and summarises the whole branch, since the PR shows only the last summary. What earlier reviews saw and didn't flag is out of scope unless the changes make it wrong. In `--also-fix` runs it rechecks every leftover reason, since the coder may have changed any. The guards still check the whole diff, and the effort stays high.
Full review instead: the first review; after an approval (a maintainer's revise); after a rejection by the guards alone, which no model saw; when the reviewed commit is no longer in the branch or a merge came in since; or when the re-review's diffs would exceed the 60,000-character cap, as a cut re-review would become the next one's baseline.
Unmeasured: whether a re-review that sees less misses a regression the first one would have caught. Compare re-review verdicts with the human merge on the next runs.

### 2026-11-27: Runs log their token usage; the coder leaves the final verify to the factory; a bump-only change gets no model review.
Why: the maintainer wants runs to use fewer tokens, and there was no data on where they go.
- **Usage:** each coder attempt and Claude review logs tokens per model (input, cache read, cache write, output) and subagent runs from claude's JSON; each Codex review logs its tokens from `codex exec --json`; each verify logs its minutes. The usage goes on the history entry's second line, so the PR body's factory log leaves it out. List-price cost alone can't say what a subscription quota counts. Parsing is best effort: a changed field never fails a run.
- **Gradle:** the coder checks its change with `test` (not `-q`, which hides the failing tests), and runs `verifyPlugin` once before finishing a fix for a verifier problem, reading only that problem's reports. It used to be told to run `buildPlugin test verifyPlugin`, whose console lists every notice per IDE, and the factory deletes those reports and verifies again anyway.
- **Bump-only:** when no agent ran and the branch's whole change is exactly what `bump_versions` makes of the base's `gradle.properties`, the guards decide without a model review or the sources download.
Further savings wait for that data ([open-items.md](open-items.md#ideas)).

### 2026-11-27: Runs stay on the task they were started for; every commit says what and why.
Why: ga_helper's first full run (draft PR 1) fixed the 233 break in attempt 1 with seven lines of Gradle config. The fix prompt also offered the non-blocking notices "if small and safe", and the reviewer was shown all of them. It then rejected the clean fix over experimental Find Usages APIs the diff never touched. Attempts 2 and 3 went into unrequested cleanup and hit the 80-turn limit. The factory committed attempt 3's half-done edits under a subject-only fallback message, including a reflective lookup that hid usages from the verifier.
What changed:
- **Scope:** the coder gets the blocking problems, the `--also-fix` usages when asked for, the reviewer's concerns and the maintainer's note, and is told to leave everything else alone. The reviewer sees only those problem kinds and judges by cause: each concern names a changed line and what it breaks, including unchanged callers. Untouched code and notices the diff didn't cause are out of scope. Hiding a usage from the verifier (reflection, string lookups, suppressions) is against the rules in every run, not only cleanups.
- **Unfinished attempts:** the claude coder returns JSON, so each attempt logs its turns, minutes and list-price cost. An attempt that fails in any way (turn limit, the timeout, now 70 min from 2 h, a usage limit, an API error) is discarded back to the commit it started from, not committed. A coder that commits itself has its commits folded back into staged changes, so they get the same checks. Edits already in the worktree when an attempt starts (the maintainer's, at `human_gate`) are committed first, so a discard can't take them.
- **Commit messages:** a commit needs a subject and a body, checked before the factory cuts a long subject or adds its trailer. If the message file lacks either, the coder's session is resumed once with no tools and the staged diff, and asked for the message. Otherwise, or for a coder that isn't the built-in claude, the edits are discarded. The version-bump commit lists the property changes it made.
- **Nothing new for the reviewer:** when neither HEAD nor the coder's leftover reasons changed since the last review, its verdict stands. A second review of the same diff could otherwise approve what the first rejected. Verify still runs: a flaky test or a network error can pass the second time.
- **Log:** every review's concerns go into the run log, and the run log is printed as it happens.
Rejected:
- Dropping the turn limit: a cap stops claude cleanly, with its JSON, where the timeout kills it. (Raised to 160 on 2026-11-28.)
- Comparing notices before and after to catch new ones: reports are capped per file with an overflow line, so removing one finding can surface an old one as new.
- Using the coder's final summary as the commit message when the file is missing: it can hold test logs and leave out the reasons.

### 2026-11-26: No Codex GitHub review of the factory's PR.
Removed `--codex-review-wait` and the steps that waited for Codex's automatic PR review, judged its comments, fixed and replied (`codex_pr_review.py`, `wait_codex_review`, `address_codex_review`, `reply_codex_review`).
Why: it was added on 2026-11-20 as the second vendor while Codex couldn't run in CI; since 2026-11-24 the Codex reviewer before the PR is that check, with the platform sources and verifier evidence the GitHub review doesn't get. It missed PR 1's problem (2026-11-22 entry), its findings path never ran on a real PR, and each PR cost up to 20 billed runner minutes of waiting plus Codex quota.
Cost: the in-process reviewer sees only the first 60,000 characters of the diff (`MAX_DIFF_CHARS`), so a larger PR has no full-diff review before the maintainer's. A plugin repo may still turn on Codex's automatic review in Codex settings; its comments are then for the maintainer, and the factory ignores them.

### 2026-11-25: Keep a deprecated call whose replacement is missing on the oldest supported build, with a reason.
Why: in the CI replay of TerminaLinker PR 1 (item W) the coder kept the deprecated `runReadAction` helper in `SmartLineHyperlinkInfo.documentOf`, where the merged code has `Application.runReadAction(Computable)`. On 263 both are the same blocking read: the helper is `runReadActionBlocking(runnable)` (actions.kt:27). The deprecated call keeps Plugin Verifier pointing at the successor its notice names (`runReadActionBlocking`, missing on 253), so a cleanup run after the since-build passes 253 can make the real fix. The sibling silences that, and 263's Javadoc says to avoid it in plugin code (Application.java:134). Neither is scheduled for removal on 263. The coder leaves the usage with a reason (`LEFTOVERS_FILE`, shown in the PR body). `ReadAction.computeBlocking`, which the 263 Javadoc also names, is missing on 253.
Partly reversed on 2026-12-01: where a caller needs exactly the blocking behaviour, the non-deprecated sibling (as merged in c2aa83e) may bridge the builds instead, at the cost of the verifier's reminder. Leaving the usage with a reason stays allowed.
Revisit: when a usage becomes scheduled for removal within the supported range.

### 2026-11-24: CI reviews with Codex on its own ChatGPT login; all CI secrets move to a branch-restricted environment.
Replaces the 2026-11-20 entries "Codex doesn't run in CI" and "CI runs `claude:opus:high` as both fixer and reviewer".
Why: OpenAI's [CI/CD auth page](https://learn.chatgpt.com/docs/auth/ci-cd-auth) documents a ChatGPT login on ephemeral runners: restore `auth.json`, run Codex, write the refreshed file back, one copy per serialized job stream. The 2026-11-20 attempt failed because it shared the maintainer's own `auth.json` and never wrote it back. Tested on codex-cli 0.166: two separate logins of one account, refreshed alternately twice each, all kept working. That didn't reproduce openai/codex#17340, where a newer login on another machine broke older ones. A Codex reviewer before the PR reads the platform sources and is from another vendor than the coder. Codex's PR review missed PR 1's problem (2026-11-22 entry).
How ([codex_login.py](../factory/codex_login.py), the per-repo template, deleted 2026-12-03):
- One login per plugin repo, in the `CODEX_AUTH_JSON` secret of the `compat-factory` environment. A separate PAT, `CODEX_SECRET_WRITER_TOKEN` (Environments read/write, which covers the environment's secrets and variables but not its branch rule), writes the secret back.
- Two jobs. `codex-login` restores the secret daily and, when the access token has 2 days or less left, forces a refresh and saves the result at once. It is the only job with the writer PAT, and no plugin code, agent or Gradle runs in it. `compat` then restores the saved login for the reviewer, which never refreshes mid-run, and saves nothing.
- Before the refresh can spend the stored login, the PAT writes a `CODEX_SAVE_PROBE` secret. Not the login itself: a job whose restored copy is older than the stored one would put back a spent login. An expired or under-permitted writer PAT then fails the run while the stored login is still good, instead of after it's spent.
- All CI secrets are in that environment, and only the default branch may use it, so workflows on other branches (compat PRs) can't read them. Environment secrets are read when each job starts, repository secrets once for the whole run; a queued run would otherwise start with a refresh token already spent. GitHub doesn't document either; tested 2026-11-25 in a scratch repo, where a second job saw an environment secret changed during the first job but not the changed repository secret, and a dispatch from a non-default branch was refused with `deployment: false`.
- Reviewer `codex:gpt-6.2-astra:high`: item W's misses (tracing callers through lambdas, what a platform call asserts) are the reviewer's job, and runs are rare and at night.

Accepted risks:
- Code that runs in the `compat` job gets every secret of that job. Gradle code the coder edited runs as the same user, with passwordless sudo, and processes it leaves behind outlive the factory step (a line it adds to `$GITHUB_PATH` or `$GITHUB_ENV` even runs its own program in later steps). It can read `auth.json`, the Claude token and `FACTORY_GH_TOKEN`, and replace the `codex` or `claude` program or the reviewer's `CODEX_HOME`, steering the review. A stolen refresh token also spends CI's login. The writer PAT stays out of reach in `codex-login`; with it, code could rewrite the environment's secrets and variables (not its branch rule), which is also why the factory repo is written into the workflow rather than read from a variable. The defences are the guards (no `.github/` or agent-config edits), the reviewer, and the human merge; this holds for the Claude reviewer too. Isolating the reviewer's login too would need the reviewer in another job, outside the fix loop.
- A refreshed login lost before it's saved spends the stored one, and CI then needs a new login ([operations](operations.md#log-codex-in-for-ci)). In `codex-login` that takes a lost runner between the refresh and the save. In `compat` a refresh after a 401 is never saved, which the 2-day margin makes unlikely.
- OpenAI excludes public and open-source repos from this setup, so a plugin repo has to stay private while it uses it. A public one goes back to Claude as the reviewer.

Rejected:
- An API key: pay per use; the maintainer declined it.
- Codex access tokens: ChatGPT Business and Enterprise only.
- A self-hosted runner on the maintainer's PC: it isn't on at night.
- An encrypted actions cache: entries can't be updated and are evicted after 7 days unused.
- Isolating the reviewer: it runs inside the fix loop, in the same job.

### 2026-11-24: CI detects before the slow setup.
Why: most scheduled runs end in `detect_target` within ~2 s, after ~2 min of setup (freeing disk alone took 1m34s). `run.py detect` runs first, with the graph's retries; freeing disk, Java and the factory run only when there is work, and the factory checks the build detect found.
Rejected: skipping the claude install and login check on days without work. It saves ~6 s, but a blank `CLAUDE_CODE_OAUTH_TOKEN` would then show up only on the day a new build needs the agent.

### 2026-11-22: Agents read the platform sources and are judged on the platform's intent.
Why: on TerminaLinker PR 1 the coder replaced the deprecated `runReadAction` helper with `Application.runReadAction(Computable)`. That is the same blocking read, and 263's Javadoc tells plugins to avoid it. The verifier went clean, and the reviewer approved it as "behaviour unchanged" and recommended `ReadAction.compute`, which is deprecated on 263 too. Codex's PR review found nothing. The fix that merged (c2aa83e) took the 253 and 263 sources and a trace of each call site's thread and lock.
What changed:
- **Coder:** the prompt says a clean verifier is required but doesn't make a fix right. It asks for the docs on both builds and a search for every caller (thread, lock, cancellation), and says the deprecated behaviour under another name isn't a fix. The commit body (up to 40 lines) gives the reasoning per call site, and the old example subject is gone (it named `ReadAction.compute`).
- **Reviewer:** it gets the problems from before the fix (target build first), the coder's reasons for usages it left, the commit messages newest first (later ones supersede earlier claims) and the sources. Its criteria cover renamed deprecated behaviour, replacements deprecated on the target, and claims the sources contradict; it finds callers itself.
- **Sources:** `com.jetbrains.intellij.idea:idea:<build>:sources` (`ideaIU`/`ideaIC` before 253) from JetBrains' releases repository, for the target and for the oldest supported branch: the lowest of the oldest verified IDEA build, `platformVersion` and `pluginSinceBuild` (253 → `2025.3` for other IDEs or no reports). Downloaded only before an agent runs (~190 MB per build), unpacked to `.java`/`.kt` (~340 MB) and made read-only, because the coder's `acceptEdits` covers `--add-dir` directories. Cached in `FACTORY_PLATFORM_SOURCES`, with no `actions/cache`: most scheduled runs never reach an agent. A failure of any kind runs without sources.
- **Turns:** 80 for the coder and 50 for the reviewer, up from 40 and 30.
- **Replay of PR 1 (2026-11-22, before the full-review fixes):** both agents cited the 253 and 263 sources and the renamed blocking read was rejected. Three gaps it showed are fixed above: commit bodies were cut at 15 lines, the coder missed the click-time caller of `runReadActionSafely`, and the reviewer, not shown the coder's reason for keeping a blocking read on the EDT, got the click handler rewritten as async.

Rejected:
- **Agent web access to GitHub sources:** it widens the prompt-injection surface, and the jar has the same code.
- **A clone of intellij-community:** larger and slower.
- **A separate plan step reviewed before editing:** it adds a serial review, and the diff review checks the same reasoning.
- **Rejecting every behaviour-preserving replacement:** the 263 notice allows a non-cancellable blocking read, and c2aa83e keeps one on the EDT.

### 2026-11-22: The coding agent writes the commit messages.
Why: "Remove deprecated API usages (agent attempt N)" told the maintainer nothing (TerminaLinker PR 1). The agent writes a subject and a why to a file named per call; the factory sanitises it and adds a `Factory-Attempt` trailer. Since 2026-11-27 there is no fallback subject: changes without a subject and a body aren't committed (see that entry). Each attempt stays its own commit, so a reviewer-driven reversal stays visible.
Rejected: messages composed by the factory (it only knows file names and counts); squashing the attempts at PR open (squash-merge on GitHub does that when wanted).

### 2026-11-21: Manual runs can also remove non-blocking verifier findings (`--also-fix`, workflow input `also_fix`).
Why: a clean build with deprecated usages ended in `no_changes`, so nothing exercised the fixer, review and PR path, and the deprecations stayed. Scheduled runs never set it.
How it differs from a compat run:
- **Branch:** its own `compat-cleanup/<build>`. Its PRs don't mark a build handled and don't make daily runs wait. It ignores the `compat-checked` tag and never pushes one.
- **Open PRs:** an open cleanup PR is skipped, not reused. The worktree starts from base, so pushing to it would drop commits added to the PR.
- **Success:** fewer distinct goal usages than at the first clean verify, not zero. A replacement can be missing in the oldest supported build. Fixing stops as soon as an attempt removes nothing. The agent writes a reason for each usage it leaves, and the PR body lists them.
- **Blocked builds:** while compatibility problems block the build, the fixer isn't asked to remove usages. Otherwise removals made together with a compatibility fix would come before the baseline: undercounted, or the run would end `nothing_to_fix` and drop the compatibility fix.
- **Concurrency:** the workflow runs one factory job per repo at a time, and the push re-checks for an open cleanup PR at another commit, so two cleanup runs can't overwrite each other's PR.
- **No PR:** `nothing_to_fix` (exit 0) or `goal_not_met` (exit 1). Neither pushes anything.

Rejected: an ordered level like "deprecations and up", because the verifier kinds have no severity order. Also rejected: reusing `compat/<build>`, because a closed cleanup PR would mark the build rejected for daily runs.

### 2026-11-20: Codex doesn't run in CI; its GitHub PR review is the cross-vendor check.
Replaced on 2026-11-24.
Why: Codex's ChatGPT login uses single-use, rotating refresh tokens, so a copy of `~/.codex/auth.json` in CI and on the maintainer's machine log each other out ([CI/CD auth docs](https://developers.openai.com/codex/auth/ci-cd-auth); openai/codex issues #9634, #17340).
Rejected: copying `auth.json` into a secret (tried first, see above); a Codex API key (pay per use, the maintainer declined); `CODEX_ACCESS_TOKEN` (ChatGPT Business/Enterprise workspaces only).

### 2026-11-20: CI runs `claude:opus:high` as both fixer and reviewer.
Replaced on 2026-11-24: Codex reviews.
The maintainer's choice. Same vendor writes and grades, so the reviewer starts fresh, read-only, in `--safe-mode`, and Codex's PR review adds the second vendor.

### 2026-11-20: CI opens normal PRs, not drafts.
Why: Codex's automatic review is triggered when a PR is opened for review. Escalations stay drafts. That review is gone since 2026-11-26; the PRs stay ready for review because merging is the gate.

### 2026-11-20: Check every new build, recorded per build.
Why: the maintainer wants each new version checked; bugfix and EAP builds can break APIs. A clean check is marked with a tag, not a branch, so the branch list stays clean (one tag per checked build, ~10 a year on the release channel). A newer build of the same IDE version waits while that version's compat PR is open, rather than opening a second PR.

### 2026-11-20: Windows-only plugin tests are guarded in the plugin repo, not run on a Windows runner.
Why: `windows-latest` costs twice the minutes on private repos and its path through the workflow is untested. Cost: CI never checks Windows path handling.

### 2026-11-20: Workflow template lives in `templates/`, copied into each plugin repo.
Why: as `.github/workflows/` in this repo it ran here on schedule and failed (no secrets). Cost: the copies drift and must be updated by hand.
