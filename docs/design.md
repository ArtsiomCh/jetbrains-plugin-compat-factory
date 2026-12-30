# Design

How the factory works now and why, by topic. Edit it in place when behaviour changes: this page states the
current rules, not their history. How the code is laid out: [architecture.md](architecture.md). The
prompts: [prompts.md](prompts.md). Running it: [operations.md](operations.md).

## Marketplace exception policy

The owner token can be broader than this task. Only the trusted retrieval step reads it, using
GET on the selected plugin's reports, resolved titles and trace endpoints. The index is an array
of groups with `title`, `reportCount` and `reports`. Each report supplies a decimal string `id`,
`appBuild`, `pluginVersion` and `timestamp`. Match the `/resolved` array of title strings in memory
and discard the titles. Index and trace requests may each redirect once to a signed HTTPS S3
address with no Authorization header. Responses are capped at 4 MiB each. Reject unexpected
group shapes or transport errors without printing response content. No title, raw trace,
report message, comment, signed URL or report ID leaves retrieval. The private hub receives
hashed IDs and a bounded projection of version, build, class names and methods. Treat that
projection and both sets of source excerpts as untrusted data in model prompts.
An empty index (`[]`) completes the poll immediately. No resolved titles or traces are needed.
Only a direct Marketplace index HTTP 404 with the exact UTF-8 JSON object
`{"statusCode":404,"message":"No plugin exceptions found"}` has the same meaning.
Require an integer code and unique keys. All other 404s fail collection, including S3 responses.
Failure diagnostics are limited to a validated plugin ID, fixed operation and reason, and
HTTP status when available.

The fingerprint hashes the deepest cause, missing class where relevant and up to five plugin
frames with anonymous numeric suffixes normalized. Both collection and regression matching
ignore suppressed branches and expand shared Java frame suffixes before filtering by owner.
File locations and versions do not split groups. Require a full IDEA Ultimate build (`IU-`),
overlapping source evidence and two owned frames. A named `NoClassDefFoundError` or
`ClassNotFoundException` can use one owned frame if its declaration is found in both revisions.
Require a unique match in the reported class and nested owners or the matching Kotlin file
facade. Reject ambiguous overloads and declarations whose scope cannot be established.
Normalize slash-separated class names and discard the entire `PluginClassLoader(...)` suffix
after a valid dotted class name in a `ClassNotFoundException`. Reject conflicting names.

Discover production packages from Java and Kotlin declarations in root or module
`src/main/{java,kotlin}` trees. Also accept a root `src/com/example/Thing.kt` or `.java`
when its directory matches the declared package. Exclude test and build trees and sample
projects embedded under a source set's resources from ownership, excerpts and publication.
Read literal `resources.setSrcDirs(listOf(...))` paths in the pinned root Kotlin build's
`sourceSets { main { ... } }`. A module named `resources` alone remains eligible.
For a root Java source set explicitly mapped to `src`, accept a new Java regression under
`tests/` only with the matching explicit test source set. Reject `src/test` there because it
would compile into production. If the pinned base has flat production packages but the
source sets are unclear, refuse test changes and independent reproduction. Standard
builds keep their `src/test/{java,kotlin}` roots.

Exact `VERSION` and `vVERSION` tags take precedence. All present spellings must peel to the
same commit. An unusable or conflicting tag blocks inference. For untagged versions in a
full clone, look for a unique first-parent transition between two distinct literal versions.
Combine the root Kotlin build's top-level `version`, root `gradle.properties` keys
`pluginVersion` and `version`, and the direct `<idea-plugin>` child `<version>` from
`src/main/resources/META-INF/plugin.xml`, `resources/META-INF/plugin.xml`, `META-INF/plugin.xml`
or root `plugin.xml`. Ignore empty property and descriptor values. The recognized values
must agree on each side, including conflicting Kotlin literals even when a property also
supplies a version. Indentation, trailing comments and a terminating semicolon preserve
a direct assignment. Keep conflicting literals across line breaks, block comments and
parentheses. Wrapped or conditional assignments cannot prove a release. A version seen at
the root commit and reintroduced later is ambiguous.
A version claim at
the start of the subject can contradict a transition but cannot prove one. Exclude ambiguous
mappings and recheck inference against the fetched base. That commit
may differ from the distributed artifact, so inferred proposals stay in draft even with
a matching regression receipt. The hub records selection before compute so retries cannot
consume the same budget every night. Select an unseen eligible sample first and record only
the hashes belonging to that sample. Complete polls prune obsolete groups and hashes. If
reports are malformed or the index lists fewer rows than advertised, retain prior history.
Fail if all returned unresolved reports are malformed, a nonempty group has no rows or a
group contains more rows than advertised. Mark exhausted groups attempted on the next poll.
New groups precede repeated groups. An existing PR in
any state ends investigation for that fingerprint. No Marketplace mutations or plugin writes
for inconclusive diagnoses.

Only a reviewed, verified production change limited to Java or Kotlin source and tests can
reach an `exception/<sha256>` PR. No version widening, checked tags, pause state, retro,
compatibility provenance or automatic merge. Recheck guards for drafts too. Replace all
compute-supplied PR prose with fixed text. Check both Git modes for every changed path and
require a production blob change. Reject symlinks and submodules even in tests. Keep the
coder's bounded, redacted rationale as an untrusted claim for reviewers and the private job
summary, which also includes review concerns. Each attempt produces a single commit directly on
the prepared base, with a fixed identity, message and the base timestamp. Recompute its ID
from the final tree and prepared base before accepting even a draft. Only the private bundle
retains the earlier reviewed revision for confirmation. Existing review holds and confirmation rules still
apply. A separate runner with no App, Marketplace or AI login tests the added regression
against base and head. Its successful receipt must match the prepared operation, fingerprint
and both commit IDs. A missing, stale or failed check keeps the PR in draft. As elsewhere,
repository-controlled builds can lie about results and compute can omit findings. Human review
remains essential.

## Principles

- **Deterministic work stays deterministic.** Version bumps, verifier parsing, routing and the guards are
  plain Python ([repo_ops.py](../factory/repo_ops.py), [routes.py](../factory/routes.py)), unit-tested
  without a model.
- **Agents are wrapped, not rebuilt.** The coder is Claude Code (`claude -p`) or Codex (`codex exec`) in
  an isolated git worktree; the reviewer is a fresh read-only session of either. Both run on the CLI's own
  login (a subscription), not an API key: `claude -p` with `ANTHROPIC_API_KEY` set bills the API instead.
- **Provider selection.** Local flags and manual dispatch inputs override their respective environment
  or repository variables. Blank hub inputs inherit settings. The coder, required reviewer and optional
  second reviewer each use `vendor[:model[:effort]]`. A configured coder replaces the default CI retry
  and quota fallback. A configured reviewer replaces its default fallback. Either primary selection
  suppresses the implicit second reviewer. Explicit retry and fallback models must share their primary's
  CLI. An implicit reviewer ignores an incompatible inherited fallback once login availability is
  known. That fallback alone never requires a login. Automatic run and PR evaluation stay on the sole selected vendor, even when both logins exist.
  A separately configured evaluator explicitly adds its vendor. Verify-only bypasses all AI setup.
  On local resume the checkpoint supplies the original roles. Standalone retro uses those roles and
  any evaluator override to select credentials for redaction. A new paused-PR run uses its own settings.
- **The generator doesn't grade itself.** The reviewer is a separate session, by default of another vendor
  (on CI, Codex when configured), plus hard guards the coder can't argue with ([Review](#review)).
- **Merging is the gate.** Nothing reaches the default branch without a human merge.
- **Auditable.** Every node appends to `history`, which is printed as the run goes, kept in the run log, and
  summarised (first lines only) in the PR body.

## Orchestration

The coordinator suggests actions. Python checks eligibility and can continue on a safe route after
escalation or fallback. Escalation requests attention even if the run succeeds. Advice supplied to
the coder does not prove use. A requested critique needs every critic's acceptance before handoff.
After one full review round, a fresh reviewer may check eligible claimed fixes once. This focused
confirmation cannot start another repair loop.

- **Orchestration is permanent.** `start --orchestrator` and the hub's `orchestrator` input override
  `FACTORY_ORCHESTRATOR`. An unset choice inherits the resolved native coder, independent of retries
  and quota fallbacks. A custom coder command requires an explicit provider. Both start
  and resume use the coordinator and require its login. Verify-only bypasses it.
- **A coordinator can only suggest an action.** Python checks eligibility
  after verification or review. A fix means revise when the coder owes a review answer,
  implement otherwise. The existing route still requires verification after a worker
  commit. Review and finish require a clean verdict on the current commit and no unavailable
  review. Finish returns control to Python with all approval, draft and publication checks
  intact. Escalate requests attention and cannot create a draft. Stops and pauses stay automatic.
- **Coordinator history is bounded by the decision and panel limits.** Python records
  authorized actions, the completed phase and route, inspection views and panel counts.
  Escalation requires one of `insufficient_evidence`, `conflicting_advice`, `unsafe_change`
  or `needs_human_judgment`. An unknown code follows the invalid-decision rule.
  The code reports the coordinator's assessment. Free-form reasons, proposal IDs and
  panel text stay out of the trace. A separate entry says whether Python supplied
  advice to the fix node. It cannot establish whether a coder used it.
- **Design advice cannot set the task.** At an eligible fix with no guard findings,
  the coordinator can consult the configured primary and second reviewers in
  fresh sessions. One valid response counts as partial advice, even when only one
  reviewer is configured. With no valid optional advice, the next decision is limited
  to escalating or proceeding with the eligible fix without advice. Required consultation
  still needs a valid proposal. Advice never uses up the formal review.
  The coordinator can request a grill on a proposal. There is no mandatory risk trigger. Once
  requested, every configured critic must accept the design in a fresh session.
  An incomplete or rejected critique stops the handoff for human attention.
  The worker gets the existing fix instructions with advice marked as untrusted data.
- **Limits follow the work.** Reserve at most 15 coordinator decisions, two consultation
  panels and one grill before their calls. After the second panel, Python removes
  `consult` from the choices. Proposal selections, dispositions and one
  correction for malformed or unauthorized output count toward the 15. A confirmed
  session loss can recover within a turn. Partial output from a failed Codex
  orchestration call can identify login or quota errors but cannot establish
  session loss. Quota, timeout and provider failures never
  use the correction. After escalation, budget exhaustion or two consecutive turns
  without progress, continue on the existing Python route when safe. New evidence
  or a phase change counts as progress. Checkout and guard checks still apply.
  When fallback disables the coordinator, it stays disabled for the rest of the run.
  If this happens before classification, the findings have no dispositions. No focused
  check is possible, so a coder's claim cannot clear a correctness or compatibility hold.
- **Review keeps every reported finding.** The required reviewer must succeed. A second
  reviewer can be skipped. The coordinator gives each original number a reason and
  one disposition (accepted, rejected, duplicate, defer or escalate). A duplicate
  points directly to a non-duplicate and retains its own kind, answer and hold.
  A fresh required reviewer can check claimed fixes for accepted findings of any kind and their
  duplicates once, after a clean verified revision. The reviewer cannot add findings
  or start another repair. CI keeps correctness and compatibility claims in draft
  without confirmation on the exact evidence, including when the check fails or
  is unavailable. Declined and unanswered holds remain. Escalation stays visible
  for all kinds and by itself never holds tests or other findings. A local checkpoint
  can retain confirmation for the same reviewed and verified commits, verdict,
  dispositions and answers. CI uses a separate trusted job only for eligible held drafts. The publisher independently
  checks its receipt against the proposed commit and reported claims. Compute cannot
  attest to its own fixes. Incomplete, truncated or ineligible evidence cannot clear
  a hold. Findings omitted entirely by compute remain undetectable because the
  focused reviewer sees only reported claims. Pauses retain the hold and the spent
  check even when the round is cut.
  The local maintainer gate and publication guards stand.

## Targets: every new build, recorded per build

Targets are exact builds (`compat/263.7307.200`), not IDE versions: bugfix and EAP builds can break APIs
too. A build counts as handled when tag `compat-checked/<build>` exists (verified clean, nothing to change)
or a PR from its branch exists in any state, so a daily cron stays safe after a merge deletes the branch.
A tag rather than a branch keeps the branch list clean. A closed, unmerged PR labelled
`compat-factory-ignore` stops counting once its branch is gone, so a build can be rerun
([operations](operations.md#rerun-a-build-keeping-its-pr)). While a compat PR for the same IDE version is
open, newer builds of that version wait instead of opening a second PR.

History: [check every build][h-1120-builds].

## Verification must cover the target

Compatibility runs may propose raising a supported finite upper bound to the target branch's
`NNN.*` in a PR. Keep open-ended ranges open and leave the lower bound alone. A bound-only
change still goes through verification and the maintainer decides whether to merge.
For the [root Kotlin literal](operations.md#verify-against-your-setup), keep the greater
of the original and target branch numbers. Refuse unsupported numeric expressions,
including literals nested in providers or multiline `if` branches, at bump and publication.
Ready PRs and checked tags require successful
verification of the exact commit. If an increase fails verification or lacks current results,
publish only a `[needs human]` draft with an explicit warning. End any pause and keep it
ineligible for automatic confirmation. Unchanged bounds retain normal escalation and pause handling.
Exception runs never widen the range.

A clean verify counts only if Plugin Verifier wrote a report directory for the target build or a newer build
of the same branch (`target_verified`, which checks the directory's name, not its contents); otherwise the problem kind is `unverified` and the run escalates instead of shipping or tagging
an unchecked build. That is the plugin's setup, not the coder's to fix, so no attempt is spent on it. The
factory names the target to Gradle as the property `compatFactoryTargetIde`, so the plugin's
`pluginVerification` block can check exactly that build
([operations](operations.md#verify-against-your-setup)). For a recognized explicit IDEA list
in the root Kotlin build, the default verification command can append the target at runtime.
Keep the plugin's existing IDEs so its oldest supported build is still checked if configured.

Blocking kinds are `build`, `compatibility`, `invalid-plugin` and `unverified`. Verify runs the plugin's
tests only against the build it compiles with; test code is checked against the target by the reviewer.

## Machine failures stop the run

Gradle not starting (no JDK, a program that can't be launched), a full disk, or `verifyPlugin` resolving no
IDE while the build scripts are unchanged from base raise `SetupError` (`status=setup_error`, exit 2): the
coder can't fix them and would only escalate a pointless PR. A missing or rejected CLI login does the same.
`--verify-only` exits 1 (`status=verify_problems`) on a failed build, a blocking problem or no report for
the target.

## Scope: runs stay on their task

The coder gets the blocking problems, the `--also-fix` usages when asked for, the reviewer's concerns and
the maintainer's note, and is told to leave everything else alone, even code that looks wrong. The reviewer
sees only those problem kinds and judges by cause: each concern names a changed line and what it breaks,
including unchanged callers it affects. Untouched code and notices the diff didn't cause are out of scope.
Why: offered other notices "if small and safe", a coder spent capped attempts on unrequested cleanup, and a
reviewer shown every notice rejected a clean fix over APIs the diff never touched.

Hiding a usage from Plugin Verifier (reflection, string-based lookups, suppressions) is against the rules in
every run.

History: [scope][h-1127-scope].

## Cleanup runs (`--also-fix`)

A manual run can also remove non-blocking verifier kinds (`also_fix=deprecated`, any combination, or
`all`; scheduled runs never set it). It differs from a compat run:
- **Branch:** `compat-cleanup/<build>`. Its PRs don't mark the build handled or make daily runs wait; it
  ignores the `compat-checked` tag and never pushes one. An open cleanup PR is skipped, not reused: the
  worktree starts from base, so pushing to it would drop commits added to the PR.
- **Not while blocked:** while blocking problems remain, the coder isn't asked to remove usages. The
  baseline is the first clean verify; removals made earlier would go uncounted.
- **Success** is fewer distinct goal usages than at that baseline, not zero: a replacement can be missing
  on the oldest supported build. The coder writes a reason for each usage it leaves (`LEFTOVERS_FILE`), and
  the PR body lists them. Fixing stops when an attempt removes nothing or every usage left has a reason.
- **Keep the contract or leave the usage.** Before replacing a usage, the coder works out what callers and
  users rely on: that it runs once, how it is cancelled, which lock results arrive under, the defaults each
  colour scheme gets. A replacement that would need new machinery to keep that is not made; the usage stays
  with a reason. A reviewer concern that comes from what a replacement changed asks to revert that call site,
  not for a new mechanism. Why: answering such concerns with ever more machinery drew new concerns each round
  until the attempts ran out. Neither applies to a fix for a blocking problem, which can't be left.
- **Old usages:** a usage that the oldest verified IDE reports too isn't new on the target. Both prompts mark
  it: replace it only with a drop-in that changes nothing callers rely on, else leave it. Marked, not
  filtered, so goal counts, resume and no-progress logic stay the same.
- **Removal rounds end at the review:** attempts remove usages until the review round; after it (and after
  a maintainer's revise) an attempt answers concerns or repairs the verify, and removes no more.
- **Reverted usages** are listed (marked replaced) so a revert can be given a reason. Before the round a
  revert raises the count, so the run goes to review, not another attempt. If every removed usage is
  reverted, before or by the round's answer, the count is back at the baseline and the run ends without a
  PR, dropping any other fixes on the branch: only real progress ships.
- **No overwrites:** besides one hub run at a time ([CI setup](#ci-setup)), the push checks again for
  an open cleanup PR at another commit, so two cleanup runs can't overwrite each other's PR.
- **No PR:** `nothing_to_fix` (exit 0) or `goal_not_met` (exit 1); neither pushes anything.

History: [also-fix][h-1121], [contracts][h-1201].

## Choosing among viable fixes

Compare a verified root-cause fix with a workaround on the oldest supported IDE and the target.
Weigh scope, behaviour, risk and maintenance. Check what else compiler settings change in the
compiled plugin. Prefer the simplest equally safe fix and explain why in working notes when
requested. Verify incidental fixes. Skip unrelated cleanup. Reviewers may suggest a materially
simpler, equally safe option verified on both IDEs only in the summary. It cannot block approval.

## Fixes follow the platform's intent

Plugin Verifier finds the problems; a clean run is required but doesn't make a fix right. Both agents get
the IntelliJ sources of the target and of the oldest supported build ([Platform sources](#platform-sources)).
For each usage it changes, the coder reads the API's and its replacement's docs on both builds, finds every
caller (including indirect ones) with its thread, lock and cancellation, and chooses per call site. The
deprecated behaviour under another name (its body inlined, an older overload, a sibling the docs
discourage) isn't a fix, unless the notice or docs allow it at that call site and the commit message says
why. Why: a coder told only to pass the verifier swapped a deprecated blocking read for the same blocking
read under another name, and the reviewer approved it as "behaviour unchanged".

When a change relies on platform callbacks or moves work between phases, coder and reviewer check
both builds' sources for call order, skipped or repeated visits, valid inputs and ranges, and each
phase's preconditions. The fix relies only on what both builds' sources guarantee. The coder adds
a focused runtime regression test where feasible, including malformed or multiline input where
relevant. If runtime testing is impractical, the commit message states what remains unverified.
The reviewer checks whether such a test is feasible and, if so, whether it covers the change.

**Bridging sibling.** Where a caller of a call site needs exactly the old behaviour (one blocking read around
a callback with side effects, which a restartable read would run again) and no replacement the notice names
keeps it on the oldest supported build, a public, non-deprecated sibling may bridge the builds. The commit
message cites the sibling on both builds, names the caller and says why each named replacement doesn't fit;
being on the EDT alone isn't enough. The reviewer judges every bridged call site on its own, so one
qualifying caller can't excuse a blanket rename. Leaving the deprecated call with a reason stays allowed;
it keeps the verifier pointing at the successor for a later cleanup.

The commit body (up to 40 lines) gives the reasoning per call site, and the reviewer checks those claims
against the code and the sources.

History: [platform intent][h-1122-intent], [keep with a reason][h-1125], [bridging][h-1201].

## Platform sources

`com.jetbrains.intellij.idea:idea:<build>:sources` (`ideaIU`/`ideaIC` before 253) from JetBrains' releases
repository, for the target and for the oldest supported branch: the lowest of the oldest verified IDEA
build, `platformVersion` and `pluginSinceBuild`. A build without published sources falls back to its IDE
version. Downloaded only before an agent runs (~190 MB per build, ~340 MB unpacked), cached in
`FACTORY_PLATFORM_SOURCES`, and made read-only, because the coder's `acceptEdits` covers `--add-dir`
directories. Any failure runs without sources, and the prompts then say so. No `actions/cache`: most
scheduled runs never reach an agent.

When a source jar repeats a central directory entry at the same local header offset,
extract it once if the metadata matches and reject the archive if it conflicts.
Entries at different offsets remain separate even with identical names. Path,
overlap and checksum checks still apply.

Not done: web access to GitHub sources (a wider prompt-injection surface; the jar has the same code), a
clone of intellij-community (larger and slower).

## Coder attempts

- **Limits:** 70 minutes per attempt, and for the built-in claude coder 160 turns. A claude attempt that
  hits the turn limit is resumed once with 20 turns, told to finish or undo what's in progress and write its
  message; its time comes out of the attempt's. A cap stops claude cleanly with its JSON, where a timeout
  kills it. A Codex or custom (`FACTORY_AGENT_CMD`) coder has no turn cap and no wrap-up.
  The built-in Codex coder uses `workspace-write` with network access and a fresh writable
  `GRADLE_USER_HOME` per invocation. Gradle downloads may repeat. If cleanup fails,
  the temporary cache may remain. Python warns and preserves the worker result.
  Commands can send readable files
  over the network. Use only trusted plugins or an isolated machine. Reviewers remain read-only.
  Codex runs with `--json`. Only a failed call's CLI error or failed-turn messages can signal a
  usage limit. Command output, assistant messages and stderr cannot turn a failed attempt into a free one.
- **Unfinished attempts are discarded** back to the commit they started from: turn limit (after the
  wrap-up), timeout, usage limit, API error. Half-done edits are never committed; they go to the run's
  artifact as `attempt-N/edits.patch` instead. Unknown edits before launch stop the run for inspection.
  A coder that commits itself
  has its commits folded back into staged changes, so they get the same checks.
- **Build output stays out of commits:** files added under `build/`, `.gradle/`, `.intellijPlatform/` or
  `.kotlin/` (at any depth, in any case, matched literally) are unstaged before each factory commit, even
  when the plugin's `.gitignore` misses them, and a discard keeps those directories (not a plain file by
  their name, which would block the tool's directory): the reviewer reads the verifier reports in `build/`
  ([build output][h-1211-build]).
- **Commit messages** come from the coder, written to a file named per call: a subject and a body, both
  required, checked before the factory cuts a long subject or adds its `Factory-Attempt` and `Factory-Trigger`
  trailers. The latter lists every applicable blocking problem kind, cleanup, review or maintainer revise,
  separated by commas. A resumed repair can also owe a review answer. If either message part
  is missing, the built-in claude coder's session is resumed once with no tools and asked for the message;
  otherwise, or for another coder, the edits are discarded. Each attempt stays its own commit, so a reviewer-driven reversal stays visible.
- **Launched and charged:** every attempt started counts as launched (`attempts`); `max_fix_attempts` limits
  the charged ones (`charged_attempts`). An attempt a usage limit stopped, whose edits were discarded, isn't
  charged: the limit wasn't the coder's failure, and the resumed run gets the attempt back.
- **Working notes:** each attempt keeps notes (platform facts with file:line, callers traced, approaches that
  failed) in a fresh `.factory-notes-<hex>.md`, read and deleted before staging. The next attempt gets them,
  marked unchecked. Why: every attempt started cold and read the same files again. Not kept in a paused PR,
  whose body is as readable as the repository.
- **Working style** the prompt asks for: problems one at a time, each finished and compiling before the
  next (so a wrap-up starts from complete changes); search before reading and read line ranges (each turn
  re-sends the whole context); check with `./gradlew test` and run `verifyPlugin` once before finishing a
  verifier fix. The factory verifies again after every attempt.
- **Effort follows the try:** an attempt runs on `FACTORY_AGENT`, or on `FACTORY_AGENT_RETRY` when
  that is set and an earlier attempt exists. The retry spec applies if the last verify found a failed
  build or a blocking problem, or the maintainer chose revise. A request for changes in review keeps
  the attempt on `FACTORY_AGENT` after a clean verify. The first attempt always runs on `FACTORY_AGENT`,
  even if the baseline build fails. When usages targeted for cleanup remain after a clean verify,
  the next cleanup round stays on `FACTORY_AGENT`. The quota fallback below replaces either spec at its
  threshold.
  `FACTORY_AGENT_CMD` ignores both. By default on CI, `FACTORY_AGENT` is `claude:opus:medium` and
  `FACTORY_AGENT_RETRY` is `claude:opus:high`. With the retry setting unset, every attempt runs on
  `FACTORY_AGENT`, as in a local run. The log line before an attempt names the spec it runs on. The retry
  spec must name the coder's CLI because `same_vendor_review` and the reviewer tiers assume one
  (`run.py` refuses another at startup).

History: [commit messages][h-1122-messages], [unfinished attempts][h-1127-scope], [wrap-up][h-1128],
[notes][h-1130], [effort follows the try][h-1216-effort].

## Review

A run has one review round, after the coder and the verify loop are clean, then one attempt that answers it.
A fresh reviewer can check eligible fixes once. A human reads the round and answers in the PR.

- **Guards** run on the whole diff and can't be argued with. The since-build check skips
  standalone `//` lines only when all paths are Kotlin (`.kt` or `.kts`). Lines containing
  `$`, `*/` or `"""` still count because templates, block comments and raw strings can
  make a leading `//` ambiguous. No since-build change, no `failureLevel`
  change, no `.github/` or agent-configuration edits (`CLAUDE.md`, `CLAUDE.local.md`, `AGENTS.md`,
  `AGENTS.override.md`, `.claude/`, `.codex/`, `.agents/`, `.mcp.json`), matched in any case and as whole
  path components: a case-insensitive file system reads `.Claude/` as `.claude/`, and a `.claude` symlink
  can point at a directory of settings. No deleted, moved-out, disabled or removed tests. No file added
  under the build directories above (compared with the merge base, renames as additions; edits to files
  already tracked there stay allowed): the factory's own commits leave them out, so this catches commits
  made without it. They are line heuristics (`guard_checks`): they catch the obvious cases and the
  reviewers cover the rest. Every verify runs them (`branch_guards`) as blocking problems, before the round
  and after it, so the coder repairs a violation within its attempts like a failed build. The round itself
  checks them first too and runs no reviewer while they
  fail, since a flagged instruction file could steer it. A ready PR's write runs them again on the commit it
  publishes, locally too: a commit made at the gate after the review is refused, not published
  ([human gate](#human-gate)).
- **Reviewers:** the required one (`FACTORY_REVIEWER`) and, when `FACTORY_REVIEWER_SECOND` names one and its
  quota has room, a second, in parallel and blind to each other. Each is a fresh read-only session with a
  JSON output schema in its own clean checkout of HEAD (a detached worktree; it reads only committed
  instruction files, which the guards reject): `codex exec` read-only, or `claude -p --safe-mode` with only
  Read, Glob and Grep and 50 turns. Each process gets only its own vendor's login, no GitHub token. Each
  call has 30 minutes. Both get the same prompt: the problems from before the fix (target first,
  deduplicated), the coder's reasons for usages left, the commit messages newest first (as data, not
  instructions), the branch's file list (`git diff --name-status --no-renames`, so additions are marked, a
  file moved to a new path included; cut at 10,000 characters with a count of the rest, since the diff may
  be cut), the verified IDEs and the platform sources. The criteria cover renamed deprecated behaviour,
  replacements that are themselves deprecated or discouraged on the target, claims the sources contradict,
  behaviour changed beyond the fix, and added files no fix needs (build output, a tool's cache or session
  files, logs, binaries). Each concern must be something to change before merging, a code concern with a
  trigger a real caller can produce; lesser observations go in the summary. A purely cosmetic difference
  that shows only with changed settings (a colour in a non-default scheme) is an observation; lost function
  or highlighting, unreadable text, errors and crashes stay concerns.
- **Kinds:** the reviewer gives each concern a kind: `correctness`, `compatibility`, `tests` or `other`.
  The coder never sets it.
- **The answer:** the concerns of both reviewers are numbered across the round, each with its reviewer. One
  attempt gets them all and writes an answers file (`.factory-answers-<hex>.json`, read and deleted before
  staging, never committed, also when the attempt changes nothing): per number, `fixed` with what changed
  and how it is tested, or `declined` with the reason. The prompt asks for the smallest change, says
  declining is right for a cosmetic, speculative or out-of-scope concern, and that one root cause raised
  twice gets one fix. A missing or invalid answer, or `fixed` from an attempt that committed nothing, is
  `unanswered` and treated like a decline. An answer attempt that is discarded (turn limit, timeout) leaves
  the answer owed for the next attempt.
- **After the answer** the verify runs again; if it fails, the coder repairs only that, within the attempts
  left. The focused check cannot reopen the round. A cleanup run starts no new removal round after the review: usages left
  below the baseline ship, none removed (the answer reverted them all) ends `cleanup_done` without a PR.
- **Bump-only:** when no agent ran and the branch's whole change is exactly the factory's version bump, the
  guards decide alone. `FACTORY_REVIEWER=none` does the same for every run.
- **Second reviewer skipped:** over 50% of its 5-hour or weekly window (`quota.SECOND_MAX`: on CI it shares
  the coder's subscription), at its usage limit, or when its call fails. The run goes on with the required
  reviewer; the log and the PR say it was skipped and why.
- **Reviewer choice:** without an explicit reviewer, prefer the other logged-in CLI locally and on CI.
  Otherwise announce a fresh session with the coder's vendor. One-run selections retain compatible
  inherited retry and fallback specs and announce dropped incompatible ones. Explicit selections
  disable the automatic second reviewer. An explicit second reviewer still runs under its quota rules.
- **Unconfigured CI defaults:** with a Codex login, the required reviewer is `codex:gpt-6.2-sol:medium`, its quota
  fallback `codex:gpt-6-luna:high`, and the second `claude:opus:medium`. With only a Claude login, the required
  one is `claude:opus:high`, its fallback `claude:sonnet:high`, and there is no second (`none`): it would share
  the coder's vendor and subscription. A non-empty hub repository variable `FACTORY_REVIEWER`,
  `FACTORY_REVIEWER_FALLBACK` or `FACTORY_REVIEWER_SECOND` overrides its default. Agent runs reject an
  invalid spec or a Codex reviewer without the login at startup. Locally the second reviewer is off unless
  set. The PR body marks each completed review that shares the coder's vendor.
- **The PR body** lists each reviewer with its verdict and summary, a skipped one and why, every concern with
  its reviewer, kind and answer, and the commits made after the full review.
- **Held drafts:** on CI the finished PR opens ready, unless a `correctness` or `compatibility` concern was
  declined, left unanswered or lacks fresh confirmation of a claimed fix. Then it is a draft whose first lines say why (outcome `held_as_draft`, not
  an escalation). A run that isn't clean within its attempts still escalates.
- **Diff cap:** model review requires the entire branch diff within 60,000 characters (`MAX_DIFF_CHARS`). Above
  the cap it escalates on CI or stops at the local human gate without a quota pause.
  Guards-only rounds are exempt. The focused recheck uses the full revision diff.

Not done: Codex's automatic GitHub PR review as the second vendor (it lacked the sources and verifier
evidence and missed a real problem; removed). An automatic second full round after the answer: it is the loop the
one round replaced ([one round][h-1217-round]).

History: [platform intent][h-1122-intent], [no Codex PR review][h-1126], [bump-only][h-1127-usage],
[reviewer tiers][h-1202-tiers], [one round, two reviewers][h-1217-round].

## Bounded loops

`max_fix_attempts` (default 5) covers build failures, guard violations and the review's answer alike; then
the run escalates as a draft PR. Only charged attempts count: one a usage limit stopped and whose edits
were discarded isn't, so the resumed run gets it back. The review itself is one round, so it can't loop.

History: [5 attempts][h-1129-time], [one round][h-1217-round].

## Recovery boundaries

The Python runner atomically replaces a versioned SQLite snapshot for each local thread.
It records preparation, the bump, completed attempts awaiting verification, verification,
review, the gate and its decision, the publication intent and the terminal result including
a controlled pause. An OS lock next to the worktrees excludes concurrent factory runs
on the same plugin checkout across databases, including during worktree recreation.
A revision check rejects competing updates. Before launch it reserves a
charged attempt. A normal return settles the existing quota and time refunds. After an
interruption a clean checkout continues at verification with that reservation spent.
An interrupted cleanup keeps the previous comparison when verifying the same commit.
The local snapshot pins the resolved paths and filesystem identities of the worktree
root, Git directory and common repository. A replacement clone at the same commit,
a changed branch, HEAD or unknown edit blocks reuse of saved evidence and approval.
The tracked base may fast-forward if the merge base stays unchanged. Comparisons and
provenance use the saved base commit. Only untracked build output excluded by staging
is ignored. An explicit `resume --action reject` at a pending human gate can end the
thread even if the worktree is gone. If interrupted after saving that rejection,
plain `resume` can finish it without a checkout when no write is pending.
All other gate actions require the saved checkout.
There is no reconstruction of partial edits.

Verification starts clean. A completed build, passing or failing, must still have the
same checkout, branch and HEAD, a valid base and a verdict for that exact commit.
If the build left tracked edits or unexpected untracked files, only the disposable
prepared CI checkout restores the verified commit and checks for a clean tree before
continuing. Before the first verification or worker, it checks once for nested Git
repositories, including ignored ones, and stops if any exist. On the same checkout,
later turns can reuse ignored fixtures and build output. Only this checkout may remove
other nested fixtures when restoring a build or discarding a stopped worker's edits.
Build reports remain available to the worker and reviewers. A local run
saves the verdict and next step, preserves the files and stops for inspection. Restore
a clean tree at the saved commit before resuming. Verify-only reports its verdict
and leaves the files alone. A timed-out prepared CI build may park the committed
branch with leftovers still on disk. It checks the branch and HEAD and never stages
those leftovers.

A fresh preparation can reuse an empty directory. It stops for inspection if a previous
worktree contains unknown files, even ignored ones, or Git refuses safe removal.
Ordinary build output can be replaced. A nested checkout or bare Git repository
anywhere in the worktree, including under ignored build output, blocks removal.

A pending write keeps its original commit, operation ID and branch lease. Recovery checks
the destination and guards again. It reconciles a pushed tag or branch and existing PR,
including the paused draft's ownership checks. A first pause retry accepts only a labelled
draft with the expected refs, operation marker, title and body. For the same operation
and Actions run, compare using the original attempt and valid first-pause time, which
must be positive and no later than the publisher's clock. CRLF and LF compare equally.
A fresh publish job also
checks for a closed or merged PR at the saved head before pushing. A missing label could
mean a maintainer took over, so the retry stops for inspection. CI uses its existing preparation bundle,
checked intent and paused PR. Abrupt loss of a runner loses unpublished work. Retro reads
the latest snapshot, history, timeline and ordinary evidence files.

## Human gate

Locally, the runner saves `human_gate` in SQLite and accepts
`approve`, `revise` (with a note), `reject` or `retry_review`. The gate shows the same review list as the PR
body, and why CI would hold the PR as a draft. `revise` runs one attempt on the note, the verify,
and comes back to the gate without a review; a cleanup starts no new removal round. `retry_review` runs a
new review round, whose concerns get a new answer. In CI (`--auto-gate`) there is no interrupt: a finished
change opens a PR, ready or held as a draft ([Review](#review)), and merging it is the gate. Escalations are
drafts titled `[needs human]`. An `approve` overrides the reviewers' concerns, not the guards: a ready PR
whose commit fails them is refused, as CI's checked publishing refuses
it. A failed destination check after approval also sends the PR back for a fresh decision.
The refusal writes nothing and goes back to a new, checkpointed gate that shows why (`publish_refused`);
that `run.py` call exits 2 with `status=publish_refused`. The next `resume` is answered as any gate:
Restore the original destination before resuming. `approve` checks the guards again on the saved HEAD,
and `reject`, `revise` and `retry_review` work as usual.
Under `--auto-gate` there is no gate to go back to: the refusal ends the run.

History: [normal PRs][h-1120-prs], [one round][h-1217-round].

## An unavailable AI never loses the work

- **Required reviewer:** any failure of the call or its verdict is caught in `review` and retried once (not
  a usage limit or a login error). Then the run escalates as a draft, pauses at a usage limit on CI, or stops
  at the gate locally; a second reviewer's review of that round is set aside. It never goes to `fix`, since
  nothing would check the result. An earlier round's record (before a `retry_review`) stays for the PR. The
  login available at CI setup determines the default reviewer vendor for the run.
- **Second reviewer:** never stops the run: skipped as above.
- **Coder:** a usage limit ends the attempts; the routes ship what the branch has. Keep a finite Kotlin
  increase for human review. A branch holding only the factory's properties bump ends
  `agent_unavailable` with no PR or tag, since a bump-only draft would stop scheduled runs
  from retrying the build. On CI an attempt the limit stopped without a new commit pauses at once, without a
  verify that would only check the last commit again.
- **Quota back pressure:** before each coder attempt and review the factory reads that CLI's quota
  ([quota.py](../factory/quota.py)). At the limit the call isn't made. A failed reading changes nothing.
  - **Coder:** the attempt's spec, `FACTORY_AGENT` or `FACTORY_AGENT_RETRY` ([Coder attempts](#coder-attempts)),
    with `FACTORY_AGENT_FALLBACK` at `FACTORY_QUOTA_THRESHOLD` percent (default 75) of either window. No pace
    rule: a weaker coder can take more attempts and spend what the switch saved.
  - **Required reviewer** (`reviewer_tier`), on its subscription's windows: `FACTORY_REVIEWER_FALLBACK` at
    95% of either window, the main spec otherwise.
  - **Second reviewer** (`second_room`): skipped over 50% of either window.

History: [unavailable AI][h-1129-unavailable], [reviewer tiers][h-1202-tiers],
[effort follows the try][h-1216-effort], [one round][h-1217-round].

## Pause and resume (CI)

On a CI run, a confirmed usage limit with work on the branch (a required reviewer at its limit, or a coder at
its limit with attempts left), or a phase the job has no time for, goes to `pause`: a draft labelled
`compat-factory-paused` with a readable note and a hidden state block ([pause.py](../factory/pause.py)):
target, attempts launched and charged, goal baseline, the review round (its commit, reviews, concerns and
answers, if it ran), leftover reasons, the AI and its reset time, the first pause time and the pushed head.
Code isn't in the block: it comes from the branch and is verified again. A block written before the round
field carries none and charges every launched attempt. When the block exceeds its size budget, `pause.render`
trims review, concern and answer prose (keeping numbers, kinds and statuses) before dropping the round.
- **Pick-up:** with no new build to check, a nightly run (`--paused due`) takes the oldest paused draft whose
  reset has passed; a manual run without inputs (`--paused any`) takes one at once. The run starts from the
  PR head, merges a moved base in (merged, not rebased, so reviewed commits keep their hashes), verifies, and
  follows the normal routes with the attempts left: a round that ran is continued (its owed answer, the
  verify, publishing), not run again. It runs again when the block has none, when its commit isn't on the
  branch, or when a base merge came in since, which the round never saw. When a resumed run starts at an
  older head after an interrupted push, carried answers are dropped so the round's answer is owed again. The trigger is the nightly run,
  not the reset time: the coder's subscription is kept free in the day.
- **Publishing a resumed PR** checks the body saved at preparation. An older run cannot
  overwrite a later pause at the same commit. A retry also accepts its own exact pending
  or final update. Hand-over checks the original body before changing a labelled draft.
  Publishing records the commit about to be pushed and this run's progress in the block
  first, pushes with a lease on the head it started from, then updates title and body, marks it ready (or
  leaves a held draft a draft), and removes the label last. A run that dies before marking it ready leaves
  the PR resumable, its push recognised and its attempts counted; one that dies after leaves a finished PR
  whose label the maintainer removes. When `gh pr ready` fails, the run comments asking the maintainer to
  mark it ready. A finished PR keeps its hidden block (no run picks an unlabelled PR).
- **Hand-over** (a comment that mentions the owner, then the label removed): a merge conflict, a head the
  factory didn't push, a PR retargeted to another base, an unreadable block, more than 7 days paused, or a
  resumed run that would end without a PR. Only while the PR is still an open, labelled draft at the head the
  run saw. Removing the label, closing or marking it ready takes it over silently.
- **Retries after a lost response:** the write that unlabels a PR first leaves a hidden marker with the run's
  random id (in the body when finishing, in the comment when handing over). A retry that finds the PR
  unlabelled with that marker, at the commit it pushed, knows its own write finished. Without it, the PR was
  taken over, and nothing is written. A labelled draft holding a marker (its label wouldn't come off) is
  handed over, not resumed. Not told apart: a takeover in the seconds between the check and the hand-over
  comment (it still gets the comment), or between the final update and the label removal.

Not done: restoring the SQLite checkpoint (it holds the old runner's paths), a branch without a PR (the next
run overwrites it), authenticating the block (a hand edit can change timing, PR text or the round's record,
not code).

History: [pause][h-1129-pause], [one round][h-1217-round].

## CI job time

GitHub kills a job at 360 minutes, and the runner's commits with it. The workflow sets
`FACTORY_JOB_DEADLINE`, and before each phase the run checks what's left against what the phase needs plus
what follows it ([budget.py](../factory/budget.py)): an attempt at least 25 minutes, then its message
recovery, a verify, a review and publishing. Timeouts are cut to fit. An attempt or verify cut by the
deadline counts as time, not as an attempt or a build failure. A phase that can't start pauses the work
(role `time`, due on the next nightly run), also on a bump-only branch once attempts were spent, so a build
too hard for one job isn't restarted every night. With nothing beyond the bump and no attempt spent, the run
ends `out_of_time` (a resumed one hands its draft over).

History: [time guard][h-1129-time].

## Agent code runs without publish rights

The agents and Gradle get an environment without the GitHub token or the Actions command-file variables
(`untrusted_env`); CI checkouts don't persist credentials, and pushes go through `gh auth setup-git`. The
Claude reviewer runs with `--safe-mode`, so hooks or a `CLAUDE.md` the coder wrote don't load; the Codex
reviewer works in a clean checkout of HEAD.

Locally that environment also points gh at an empty config directory and clears git's credential
helpers, so gh and git over HTTPS in build code don't use the maintainer's stored logins (SSH keys and
an ssh-agent still work). It is not a sandbox:
the code runs as the maintainer and can read their files and keyring, so a local run is only for plugins
whose code the maintainer trusts ([operations](operations.md#run-locally)).

The texts a run writes are redacted before they leave it: the run log (`run.log`, error messages,
tracebacks), the PR's title, body and comments (`nodes._publish`), the pause block's texts
(`pause.render`), and commit messages. Always before a text is cut or encoded, which would leave half a
secret, or one with its `<` escaped, that no longer matches. Redacted are the known credentials, any
variable named as one (`*_TOKEN`, `*_PASSWORD`, `*_PRIVATE_KEY` and the like, not `*_URL` or `*_FILE`) and
the Codex login's strings, verbatim, JSON-escaped and line by line. Not covered: values under 16
characters, credentials the run doesn't know, and the code the coder commits.

`start`, `detect` and `prepare` use the configured remote named by `--remote`, otherwise `origin`, otherwise
the sole remote. With no remote or an ambiguous choice they stop at setup. A tracking branch or the name
`upstream` gives no preference. An explicit `--base` wins. Otherwise detection asks GitHub for the selected
repository's default branch with `gh api repos/{owner}/{repo} --jq .default_branch`. Only github.com over
HTTPS or SSH is supported, even with an explicit base. Hosted runs validate `repo_url` before cloning
and check it against the selected remote. Detection recreates a missing hosted clone with the saved remote name.
An explicit local path always identifies the checkout to use.
The selected remote cannot be a slash-delimited prefix of another remote or vice versa. The factory
checks this again before fetching because the remotes would share a tracking namespace.
Preparation fetches the exact base and factory branch with pruning disabled, even if configured locally.
Before fetching, it checks each destination for a local tracking ref above or below it in the ref
hierarchy, respecting `core.ignorecase`. A conflict stops setup and names the ref and requested branch.
The maintainer decides whether the ref is safe to remove.
A missing base stops preparation. When the remote has no factory branch, a new run clears only that
branch's tracking ref so a stale tip cannot become the push lease. A paused run needs its branch to exist.
A checkpoint keeps both choices and a credential-free repository identity
(lowercase owner/name). Resume, worktree
preparation and local publication recheck it.

In split runs the trusted preparation record supplies the URL and bundle ref namespace. Rebuilding maps
the prepared refs to `refs/remotes/origin/` and sets up only `origin`. The intent cannot choose a destination.

gh's writes and reads go to the selected repository. Each gh call that names no
repository gets `GH_REPO` from the selected URL and `GH_HOST=github.com` (`repo_ops.gh_env`), in that call's
environment only, never the process's or the agents'. Left to itself, gh picks among the checkout's remotes,
and in a fork's clone that's the parent (`gh repo fork` marks upstream `gh-resolved=base`).
The `www.` and `ssh.` aliases of github.com are recognized. User info in the URL
is skipped. A github.com URL naming no owner/repository fails the run, as does a failed `git remote get-url`. `check_remote`
refuses (exit 2) an inherited `GH_REPO` naming another repository and a push URL to another one; run.py runs
it before `start`, `detect`, `prepare` and `resume`. The detection node also checks the destination. Errors
print URLs without user info.

PRs from forks don't count: a fork's PR from a `compat/<build>` branch would otherwise mark the build
handled, or be taken for a paused draft (`repo_ops._own_prs`).

**Publishing is the run's last step, as data** ([publish.py](../factory/publish.py)). A run makes its GitHub
writes in one terminal node: a new PR (opened, escalated, or a first pause), a resumed PR finished or paused
again, a hand-over, or the checked tag. The node describes them as one intent: what to push, which PR, title,
body, labels and the pause block. A local run carries it out at once. CI records it (`run.py start --from-prep --intent`)
and carries it out in a later job that runs no plugin code (`run.py publish`, checked as below), with the
same retries; the notify step reads that step's outputs. The status comes from the kind of write, not from
the record. The commit pushed is the one recorded, not whatever the worktree holds then. A resumed PR's
progress block is completed from the PR's own block at publish time, as before. In every run, local
or CI, loaded or built in the run, a write that pushes anything but a `compat/` or `compat-cleanup/` branch
other than its PR's base, or a `compat-checked/` tag, is refused before any git or gh call: private repos on
GitHub Free have no branch protection, so nothing on GitHub keeps the token off the default branch.
`--target-build` is checked against the same build format at the start.

**Prepared runs** ([prep.py](../factory/prep.py)) split off the other end: `run.py prepare` does what needs
GitHub before any plugin code runs (detect, the fetch, a resumed PR's checks and base merge) and publishes a
hand-over itself. With work, it leaves a record and a git bundle:
- **The record:** the target, the run state, the base and branch commits, and the branch's fetched tip (the
  later push's lease; a resumed PR's lease stays its own pre-merge head).
- **The bundle:** the branch, the base, the branch's fetched tip when it exists, and the tags.

`start --from-prep` rebuilds a new repository from the bundle and checks its refs against the record. It
continues on a new thread as if `prepare_worktree` had just run. It needs `--intent`: nothing in it reaches
GitHub. Origin is the plugin's URL, stripped of any credentials, so `run.py publish` can push from that
repository with its own token. No checkpoint travels, since it holds the first runner's paths. Prepare refuses
a shallow checkout, and it decides verify-only, so a verify-only run never picks up a paused PR.
For verify-only and exception runs, prepare requests read access to contents, pull requests and issues.
Other runs keep write access for paused PR hand-over. Verify-only also skips the publish job regardless
of compute's outputs. Only the
[hub workflow](#ci-setup) runs this way.

**Checked publishing** (`run.py publish --prep DIR --bundle FILE --repo NEWDIR`, `publish.checked`): what a
prepared run recorded came from beside agent-edited code, so publishing it trusts only prepare's record and
git.
- **Where it comes from:** the repository is rebuilt from prepare's bundle. The commit is taken from the
  run's bundle (`<intent>.bundle`) and must match the intent. Repository, branch, base, PR number, URL and
  leases come from the record: a new branch must still be where prepare saw it, or absent.
- **What must fit:** the run's id (every recorded write carries it, and it must be prepare's, so another
  run's file is refused), the kind of write (a resumed run may only update its PR or hand it over, a new one
  may only open a PR or tag), the commit building on the prepared one, a tag only for the prepared target, on
  the prepared base, never from a cleanup run.
- **Guards:** no push touching `.github/` or agent configuration, drafts included. All guards for a PR marked
  ready.
- **Pause blocks** are rewritten with prepare's target, the pushed commit, and the first pause's time
  (prepare's for a pause continued, the publisher's clock for a first one). A review round in the block
  is kept but marked untrusted: the compute job wrote it, and nothing here proves a reviewer did. The
  resumed run continues from it, and its PR says the round's record came back through the block. Dropping
  it instead would make every resumed branch reviewed twice, the loop the one round replaced, and a forged
  round can only claim what a tampered run could publish itself (the guards still run, and the merge stays
  the maintainer's). Launched and charged attempts can't go below what prepare restored. No PR text may
  hold another state marker, since removing one block can join text into another.
- **Limits:** title and texts within GitHub's limits, and a title without control characters. The log line
  and label text are the publisher's own, the body goes to gh on stdin (a failed command's line is in its
  error), a refusal prints as one line, and gh's repository comes from the record (`GH_REPO`).

A refusal exits 2 with `status=publish_refused` and isn't retried. Not checkable here: that the run verified
and reviewed what it claims. A tampered run can still publish code that passes the guards, or tag a build as
checked; the merge stays the maintainer's. The rebuilt repository has no credentials of its own: the job
that publishes needs a credential helper for its token (`gh auth setup-git`).

Accepted risks (the defences are the guards, the reviewer and the human merge):
- Code in the `compute` job, including Gradle code the coder edited, runs as the same user and can read that
  job's secrets (the Claude token and the copy of the Codex login), replace the agent programs, or leave
  processes and `$GITHUB_PATH`/`$GITHUB_ENV` lines that outlive the factory step. The job has no repository
  credentials (`permissions: {}`), but it has network access and the runner's artifact token. The allowlist
  of the coder's tools doesn't confine what it reads ([gotchas](gotchas.md)).
- The App key stays in `factory-github`, which compute can't use (see [CI setup](#ci-setup)); with it, code
  could push to any plugin repo or rewrite the environments' secrets.
- The run's artifact keeps the coder's transcripts with known secret values redacted. They hold plugin
  source and tool output, and prepare's bundle holds the plugin's history, so the hub repository must stay
  private: anyone signed in can download a public repository's artifacts. Dropping the transcripts upload
  isn't enough. The hub refuses to run in a public repository ([CI setup](#ci-setup)), but that guards
  new runs only: making the hub public publishes the logs and artifacts of the runs before it, and a
  rerun of a failed compute or publish job doesn't repeat the check. Delete the hub's workflow runs before
  any change of its visibility.
- A refreshed Codex login lost before it is saved spends the stored one, and CI then needs a new login
  ([operations](operations.md#log-codex-in-for-ci)). In `codex-login` that takes a runner lost between the
  refresh and the save; in `compute` a refresh after a 401 mid-run is never saved, which the 2-day refresh
  margin makes unlikely.
- The plugins share one Codex login, so compute code that spends its refresh token
  breaks the reviewer for all of them until a new login. A compute job whose code gets hold of the runner's
  artifact token could also read the same run's artifacts of the plugins before it (their bundles and
  transcripts) and upload artifacts of its own. It can't steer a later plugin with them (artifacts are taken
  by id, trusted ones checked by hash), and names with a random part keep it from taking a later upload's
  name first.

History: [CI login and risks][h-1124-codex], [notify step][h-1127-notify], [transcripts][h-1128],
[publish step][h-1202-publish], [prepared runs][h-1202-prep], [checked publishing][h-1202-checked],
[hub workflow][h-1202-hub].

## CI setup

CI runs from a hub: a private repository holding [compat-factory.yml](../.github/workflows/compat-factory.yml)
and a `plugins.yml`. It runs every plugin repo listed there with a GitHub App, and the plugin repos need no
workflow, secrets or tokens. The hub needs no factory code of its own: it calls the public repository's
[compat-plugin.yml](../.github/workflows/compat-plugin.yml) pinned by commit. It is off until the repository
variable `FACTORY_HUB_ENABLED` is `true`, so a copy of the file never runs by itself. It runs only in a
private repository: the first step of every job that starts a
plugin's run asks GitHub whether the repository running it (the caller's, for the reusable workflow) is
private (not public, nor an enterprise's internal one), and fails otherwise or when it can't tell, since
a public repository's artifacts and the Codex login policy (below) rule it out. Setup: [operations](operations.md#set-up-the-hub).
- **One run at a time**, the plugins one after another (a matrix with `max-parallel: 1` over
  [compat-plugin.yml](../.github/workflows/compat-plugin.yml)), as they share the Codex login and the usage
  limits. Two runs would refresh the same one-use login and could force-push over each other's branches, so
  the `concurrency` group queues a run instead; a newer queued run replaces the waiting one.
- **Detect first:** `prepare` decides whether there is a build to check, a cleanup to do or a paused PR to
  continue; compute and publish run only when it found work, so a day with nothing new ends there.
- **Jobs per plugin** are split by what they hold. `prepare` and `publish` hold the App key (environment
  `factory-github`) and run no plugin code; each mints a token for that one plugin repo, narrowed to
  contents, pull requests and issues. `compute` runs the build and the agents with `permissions: {}` and only
  the AI logins (environment `factory-ai`); it gets prepare's record as an artifact, by id and checked
  against the hash prepare outputs.
  Between compute and publish, `confirm` runs in `factory-ai` with `permissions: {}`,
  no publisher credentials and no plugin execution. It returns a receipt by job output.
  Everything compute leaves is untrusted. Publish rebuilds the write from prepare's
  record and checks the receipt separately. Verify-only skips confirm and gives compute no AI login.
- **Secrets** live in `factory-github`, `factory-ai` and, for exception polling only, `factory-marketplace`.
  The Marketplace token lives only in that environment. The hub passes it by name only to
  `exceptions.yml`. Retrieval fails before polling if the token is empty, and the nested
  plugin workflow receives only the App and AI secrets.
  Each environment is limited to the default branch by a custom branch policy, so
  a workflow run from any other branch can't read them; the jobs use `deployment: false`, which keeps the
  branch rule without listing runs under Deployments. Environment secrets are read when each job starts, not
  once per run, so a queued run doesn't start with a refresh token already spent. Both behaviours are
  undocumented by GitHub and were tested. The hub passes the secrets to compat-plugin.yml by name: GitHub
  documents `secrets: inherit` only for callers in the same organisation or enterprise, and an environment
  secret passed by name reaches the called job that names its environment. GitHub documents environments in private repositories for paid
  plans, yet the branch rule held in a Free-plan private repository; a new hub checks it with a canary
  ([operations](operations.md#set-up-the-hub)).
- **Re-runs:** publish takes compute's output by artifact id, so re-running a failed publish finds it (a name
  with the attempt in it wouldn't). Artifacts are kept 7 days: a run of several plugins outlasts one.
- **No caches** in any job: one written where plugin code ran would be restored in the trusted jobs.
- **Pinned code:** the jobs run only code a reviewed commit chose. Actions are pinned by commit SHA (a tag
  can be moved; Dependabot proposes the bumps). Dependabot ignores the three reusable workflows that
  move together with `FACTORY_SHA`. Each selected agent CLI installs with `npm ci` from its own lock
  under [`.github/cli`](../.github/cli) in the pinned factory checkout. The lock covers the native
  binaries too. Later steps find the local executable through `GITHUB_PATH`.
  Python packages come from `requirements.lock` (public tests also use `requirements-dev.lock` for
  pytest and its dependencies). Both pin exact versions with hashes, wheels only, setuptools
  included so the factory itself installs with `--no-deps --no-build-isolation` and nothing is resolved
  at run time. Linux and Python 3.12 only, as the jobs; local installs still resolve from `pyproject.toml`.
  Each job of compat-plugin.yml fetches the factory, without credentials, from the repository and commit
  its own workflow file came from (`job.workflow_repository`, `job.workflow_sha`; `github.*` names the
  caller), and fails if either is empty: the workflow and the code it runs can't differ, so a hub that
  pins the workflow by commit pins the code too. The hub's own `plugins` job builds the matrix with the
  factory at that same commit (`FACTORY_SHA`; the job refuses a `uses:` pin that differs), after checking
  it is on the public repository's default branch: GitHub also resolves a commit pushed to a fork through
  the parent's name. A hub's copy of compat-factory.yml must fit both its pinned compat-plugin.yml and the
  current one, so the workflow's inputs and secrets change additively (the tests check both).
- **Codex login (optional):** one ChatGPT login for the hub, in the `CODEX_AUTH_JSON` secret of `factory-github`
  ([codex_login.py](../factory/codex_login.py)). When Codex is selected or needed for default review,
  `codex-login` follows `roles` independently of `prepare`, including when preparation fails or finds no work. It restores the login, refreshes it
  when due, saves it back, and copies it to `factory-ai`. Each refresh spends the old refresh token, so saving
  each time lets a run of several 6-hour plugins finish without outliving the refresh margin.
  Before a refresh it proves it can write both
  environments (`CODEX_SAVE_PROBE`); its App token is narrowed to the hub repository's environments. Compute
  requires a selected login job to succeed and report a valid Codex availability flag. When the flag is true, compute
  restores the fresh copy even when the reviewer tiers are overridden. Only `codex-login` saves refreshed
  credentials. An explicit Codex role requires this secret. For default review with the secret
  unset or empty, `codex-login` logs a notice and reports false, so compute skips Codex setup.
  OpenAI allows this login only in private repositories, so
  the hub stays private; whether that covers a public plugin repo run from it is unsettled.
- **Notification:** the App authors PRs and comments. A comment from it mentions the plugin repo's owner,
  which notifies even without watching the repo; an organisation's name pings nobody.
- **Windows-only plugin tests** are guarded in the plugin repo rather than run on a Windows runner (twice the
  minutes on private repos). CI never checks Windows path handling.
- **The plugin repos' own CI** runs the agent-edited build on every push and PR the factory makes, so its
  workflows must not reach secrets or write rights ([operations](operations.md#add-a-plugin-repo)).

Not done: an API key or Codex access tokens (pay per use, or Business/Enterprise only). Neither is tested here, and a contribution that adds one would be welcome.

History: [template][h-1120-template], [Windows][h-1120-windows], [detect first][h-1124-detect],
[Codex login][h-1124-codex], [notify][h-1127-notify], [hub workflow][h-1202-hub],
[template deleted][h-1203-template].

## Observability

Each coder attempt logs its turns, minutes, tokens per model and a tool count; each review its tokens (and
for Codex its command count); each verify its minutes. Usage goes on a history entry's second line, so the
PR body's log shows only the outcome. The coder's Claude sessions or Codex events (up to 20 MB per call), discarded attempts' edits, the
Codex reviewers' event streams and the Claude reviewers' sessions (`review-<attempt>-<required|second>/`)
go to a `coder-transcripts-*` artifact per plugin for 7 days, known secret values redacted ([operations](operations.md#see-what-the-coder-and-the-reviewer-did-on-ci)).
Codex JSONL uses LF boundaries so Unicode separators inside strings survive. Each call keeps whole
valid events that fit within 20 MB after redaction. The log reports the count of omitted records.

History: [usage][h-1127-usage], [transcripts][h-1128].

## Self-evaluation

Each launched attempt records its triggers and outcome. Only a committed attempt gets a commit SHA and
message. An attempt answering a review carries the reviewed SHA, numbered requests and its own accepted
answers, including after a resume. A discarded attempt has no accepted answers. The evaluator sees up to
24,000 characters of these redacted records, newest first. If a record does not fit, its numbered
requests and answers stay together under the review text allowance. An old checkpoint can lack them.

Both evaluators distinguish why an attempt ran, what a reviewer requested and what the coder chose to
implement. Origin citations mark a demonstrated link, an inference or an unknown. Code checks the cited
keys, requires a committed change for an inference and also a corresponding attempt transcript or human
PR evidence for a demonstrated link. The evaluator checks whether their contents actually agree. Counts,
order and editable trailers alone cannot establish origin. The public finding explains the mechanism and
any uncertainty in its existing prose. The evidence, citations and private reasoning stay out of the form.

A retrospective looks for factory behaviour that caused avoidable friction. It runs after two or more
fix attempts in this run, escalation to the maintainer, explicit coordinator escalation, coder or
reviewer fallback, a failed second reviewer, budget stop, pause, failure, review concerns, a held
draft, or a maintainer revision. Only this run's review rounds count: a resume's restored round
belongs to the paused run. A clean run records that it was skipped without calling an
evaluator. Verify-only and a cancelled factory step skip the retrospective, and a missing checkpoint
leaves a note without a model call. A paused result is partial, and a CI resume evaluates its own
history and new attempts.

An explicit coordinator escalation counts even when Python continues and opens a ready PR in
one attempt. Routine coordination and exhausting the coordinator's decision budget alone do
not trigger evaluation. Older checkpoints can supply the exact escalation fallback line in
history. The report never infers a reason code from prose.

The nodes record the run's facts as they go, in the state's `timeline`: each attempt's coder spec, result,
changed lines (its own and the whole branch's) and the quota read before it; each verify's blocking problem
count; each reviewer's role, verdict, concerns and quota (a skipped second reviewer too); and the answer
attempt's fixed, declined and unanswered counts. A round has one or two reviews; a `retry_review` adds
another round. The retrospective adds why the run stopped, one of a fixed set of reasons taken from the
state fields that routed it there (`held_concerns` for a held draft). A checkpoint
from before the timeline evaluates without it. Coordinator events record the phase, Python
route, authorized actions, panel counts, escalation code, fallback and whether the fix received
advice. Only fixed choices and bounded counts reach the public timeline. The latest escalation
and fallback stay visible when the event limit or prefilled link budget cuts other facts.

The evaluator gets the timeline and every review's concerns with the answers they got, each up to 1000
characters and evenly shortened when together they pass 24,000, then bounded excerpts from the checkpoint history and available transcripts,
plus factory rule excerpts. The prompt asks first whether an earlier attempt was good enough to ship, whether
the concerns behind later attempts affected users with default settings, and whether the change kept
growing. It also checks escalation against Python's next action and distinguishes panel responses,
advice supplied and evidence of use. CI runs the retrospective in compute, before the confirm job,
so it cannot establish the final confirmation or publication outcome from a hold or a coder's answer.
It treats run evidence as untrusted data and runs with stripped GitHub
credentials in an empty directory. Claude gets no tools. Codex runs in its read-only sandbox without
user config, execpolicy rules, shell tools, apps, plugins, hooks or browser and computer use; what
remains (web search, file reads the sandbox allows) is the residual risk of a prompt-injected run.
The call is limited to five minutes after an up to two-minute quota check. It stops where a reviewer
would drop to its fallback (any window at 95%) or at the limit, and needs only enough job time left
for the evaluation and compute's artifact uploads, so budget-stopped runs are evaluated too. Quota,
auth, timeout and validation errors leave a note. The retrospective never changes the factory's
status or what it publishes. It runs in compute, where plugin code has already run, so its findings
are advisory.

On CI the retrospective is a compute step after the factory step, so on a friction run the publish
job starts only after it. Publish is never blocked or failed by it: the step continues on error, its
10-minute timeout bounds the wait, and the out artifact's upload doesn't depend on its result. With
`FACTORY_SELF_EVAL` set to `off` the notification carries no report link; a link that can't be built
falls back to the blank form.

The private retrospective can cite run evidence and suggest changes. The public report link prefills an
issue form with a title, the factory commit, run mode and outcome, counts, the target IDE build, finding
classifications with pointers to factory rules, and three boxes: "Observed", "Suspected factory gap" and
"Proposed change". Observed starts with the timeline as sentences written by code, without the concerns'
texts. The evaluator writes three public fields per finding, one for each box: what happened (`observed`),
the factory rule, prompt, check or routing choice that allowed it (`cause`), and a concrete change with a
way to tell it worked (`proposal`). It orders findings by how actionable they are. Each box numbers its
entries `Finding N (stage, kind, rule)`, so row N of the findings matches entry N in every box. Compute and
publish show model specs only for recognised Claude and Codex model families with a valid effort. Other
settings show the CLI name or `custom`. If a finding cites an unknown rule or evidence pointer, the
evaluator drops that finding. If it drops every finding, the private retrospective reports that the
evaluation was skipped.

The title is `[run report] ` followed by the mode, a middle dot and a summary, at most 100 characters, built
by code from checked values only, never from model text: titles show in issue lists and searches. With
findings, the summary names the first
finding's kind and stage in fixed words and its rule's short name (`#<design.md heading slug>` or the
prompt's file name), such as `Unclear rule in review (#review)`. Without findings it is a fixed phrase for
the outcome, such as `PR merged with maintainer changes`. The form's own default title is `[run report] `.

Public text is cleaned, never dropped (`selfeval.Guard`): a detailed report the maintainer reviews before
submitting is worth more than one made safe by leaving out what mattered. The texts are each finding's three
fields and `pr_eval`'s explanation. The prompts ask for about 400 characters each; Guard shortens a longer
text to at most 700, after its last sentence in the second half, else at a word, else mid-word, ending in an
ellipsis. It removes control and format characters (bidi overrides, zero-width and tag characters), collapses
spaces and blank lines, and replaces with `[redacted]`, in place: every known secret value (even one that
looks like a commit id); a likely secret, a run of 20 or more token characters that starts like a known kind
of token or switches between letters and digits as random text does (Git's short and full commit ids pass);
and the plugin repository's and the hub's `owner/name` (never a bare name, which can be an ordinary word
such as `factory` in a path). Names match in any case, with
their parts joined by `-`, `_`, `.` or nothing, but not by a space, and only ASCII letters, digits, `_`, `.`
and `-` around them count as part of a word, so `é` or `は` next to a name doesn't hide it. Each text is
matched alone, then each run of adjacent texts glued, so a secret or name split across texts is redacted
in each; a match counts only within the texts it spans, so an unrelated next text can't hide a name. A
likely secret glued across texts is left out when an end of it stands apart: a whole token that passes on
its own (a commit id before the next text's first word), or a plain word the rest is a secret without (a
text ending in "Reason" before one starting with `ghp_`); a known token prefix too short to be redacted
alone takes the next text's run with it. Code, platform APIs, operators,
paths, links and Unicode stay in the form. Guard doesn't know the plugin's bare name or its other names (its
classes, packages or files): the prompts ask for the plugin's own code in general terms, and the form asks the reporter to check.

When the form's URL is built (`fit_link`), after the cleaning, what would notify someone or add a
cross-reference once the form is submitted becomes inline code in the model's texts: mentions, `#N`, `gh-N`,
`owner/repo#N` and `@sha`, and GitHub URLs of an issue, PR, discussion or commit, also mentions that
underscores italicize. Outside code spans and fenced blocks an unescaped `<` is escaped, so raw HTML can't
hide text or generics such as `List<String>`. Code spans, fenced blocks, line breaks and the rest of the text
stay; an unpaired backtick is escaped, also one that could only pair across a block boundary (a blank line,
list item, heading, quote, table row, thematic break or setext underline), and a fence that shortening left
open is closed. These additions can take a text a little over 700 characters.

Compute's result is untrusted, so the publisher validates the fields against its own factory checkout and
cleans them again, with the plugin repository from the workflow's input and the hub from
`GITHUB_REPOSITORY`. Compute cleans with the selected remote and saved GitHub identity when available, and on CI the same hub. A hand-over's
notification carries no report link.

A finding's three fields are one unit: they are kept or cut together, so a proposal is never shown without
what it answers. What is cut leaves a fixed marker. Compute replaces whole findings' fields, from the last,
with `[left out to fit the stats file]` until `retro-stats.json` fits the 16 KiB the publisher reads. A link
is at most 6000 characters, URL-encoded. Over that it replaces findings' fields from the last down to the
first finding's with one `Findings N, M: [left out to fit the link]` line per box, then the timeline with
`[left out to fit the link]`, then the first finding's fields (and the lead), then drops finding rows from
the last behind a `[left out to fit the link: N more findings]` line, then everything but the title, and at
last opens the blank form. A field the model left empty shows `[no text]` when its finding has other text.
The private summary shows the text its link carries. The PR comment says that opening the link sends that text to GitHub and that nothing is published
until the form is submitted. The form asks the reporter to confirm that the submission contains no private
details.

The publisher writes a hidden provenance marker into every PR body it creates or updates after a
push. The marker records the base, pushed head, factory commit, run id, cumulative attempt count,
mode and target build, plus the publishing workflow run's id and attempt on GitHub Actions, and the run's
review rounds and stop reason. Those two come from `retro-stats.json` next to the recorded intent, checked
(a count and a lowercase word); the intent's own values are ignored, and a missing or unusable file leaves
them out rather than costing the write. A run that publishes itself (a local run) has no stats yet, so its
marker has neither. Resuming the PR replaces the marker when it updates the body for the push. A marker
that can't be built is left out, and the publish log says why. Markers written before these fields existed
still parse.

## Evaluating closed PRs

After a factory PR is merged or closed, the hub evaluates how it ended ([pr_eval.py](../factory/pr_eval.py),
[compat-evaluate.yml](../.github/workflows/compat-evaluate.yml)). It runs nightly in
[compat-factory.yml](../.github/workflows/compat-factory.yml) and on manual `workflow_dispatch` for one
plugin (or with `evaluate_only: true` to skip compatibility runs), whether or not there is a new IDE build,
after the `run` job so the two never share the Codex login or quota at once. Setting `FACTORY_SELF_EVAL` to
`off` skips it.

- **Three jobs, strict secret split:**
  - `gather` (`factory-github`): holds a read-only App token (`pull-requests: read`, `issues: read`) and the
    hub's `actions: read` token, with no AI login. It finds closed PRs opened by the factory's App from a
    `compat/` or `compat-cleanup/` branch with one `compat-factory-provenance` marker, closed in the last
    14 days, not carrying the `compat-factory-evaluated` label, oldest first, at most 3 per run. Because
    anyone who can edit the PR body can edit the hidden marker, `gather` verifies that the hub run named in
    it exists in the hub, ran `compat-factory.yml`, started before the PR closed, and succeeded in `publish`
    for that plugin repository. The closed-PR listing stops at 500 PRs, and warns when that cuts the 14 days short.
  - `evaluate` (`factory-ai`): holds only the AI logins, with `permissions: {}` and no GitHub token. It runs
    only when at least one gathered PR needs AI explanation; a PR merged unchanged (or closed unchanged with
    no human comments) is label-only and makes no AI call. Code computes all facts; the model explains what
    changed or why the PR was closed from bounded, redacted follow-up commit messages and PR comments
    (issue comments, review comments and review bodies). A separate 24,000-character allowance covers
    messages with attempt trailers on the recorded factory head's first-parent history and the visible
    review section, including on an unchanged PR closed with comments. The reviewed SHA must match uniquely
    to place a commit before or after review. A demonstrated or inferred origin cites `round:1` exactly
    when a cited commit follows that round (`after_review` true). False means present at review and
    an absent field means unknown timing. A demonstrated origin also needs independent feedback or
    a follow-up commit attributed to a GitHub User account. Bot and unknown authors cannot corroborate
    it. Only the factory PR body loses hidden sections and details. Legacy triggers can be unknown. Rewritten or incomplete
    histories supply no factory attribution. Closing without merging is not by itself a factory
    fault. When the Codex login needs a refresh, the job treats it as unavailable because it cannot save
    the replacement login. Mixed-provider `auto` evaluation can use Claude. A Codex-only run skips the call.
  - `comment` (`factory-github`): holds a write App token (`issues: write`, `pull-requests: write`), with no
    AI login, no checkout and no plugin code execution. Which PRs and repository to touch comes strictly from
    `gather`'s hash-checked record, never from AI output. It cleans the explanation and each finding's public
    fields with `selfeval.Guard`, with the plugin repository and the private hub, as publish does. The
    explanation is posted inert, as one paragraph shown as written: code spans stay (GitHub shows their
    content literally); links, emails, mentions and issue or cross-repository references become code spans,
    so they neither link nor notify, also right after a non-ASCII letter, an unpaired backtick or an
    underscore that opens italics; code spans that would touch are spaced apart, so their backticks don't
    merge; HTML and markdown punctuation is escaped. It posts one comment with the
    explanation, prefilled report link, privacy notice and hidden `<!-- compat-factory-evaluated -->` marker,
    then adds `compat-factory-evaluated` (also when merged unchanged or when nothing is posted). A comment
    already carrying the marker from the factory's own App isn't posted again, and right before writing it
    checks that the PR is still closed, unchanged and unlabelled. A record that names no App bot is refused.
  - A PR stays unlabelled for a later run when no usable evaluation came back.
  - Accepted limit: a PR that fails every time takes one of the 3 places each run until it leaves the
    14-day window.
- **Head comparison:** compares the factory's recorded `head_sha` against the PR's final `head.sha`, not the
  merge commit, so squash and rebase merges don't matter. Commits that only merge the base branch in are
  excluded from human commits. Rewritten history (the factory head is no longer an ancestor of the final
  head), a missing final head, or a PR with more commits than GitHub lists (250) is reported as `unknown`.
  A base merge is recognised by its parents alone (one in the PR, the rest outside it). Known limit: edits
  made inside a conflicted merge, with no later commit or comment, are taken for a plain base merge.
- **Report link:** the comment leads with the explanation, for the maintainer. The report carries the
  explanation in Observed only when no finding has a public text (none found, or none with any text);
  otherwise it would repeat Finding 1. The
  report's facts and fields carry the review rounds and stop reason from the provenance marker. For a marker
  written before it recorded them, `gather` takes the review rounds (and, for the evaluator only, the run
  outcome) from the report link in the run-end comment the factory's App posted, each checked against its
  type; nothing else of that comment is read. `gather` doesn't download the runs' `out-*` artifacts and has
  no `contents` permission, so it never sees the maintainer's diff.

History: [closed PR evaluation][h-1217-pr-eval], [structured run reports][h-1220-report],
[public text cleaned, not dropped][h-1221-clean].

[h-1221-clean]: history.md#2026-12-21-public-report-text-is-cleaned-in-place-not-dropped
[h-1220-report]: history.md#2026-12-20-run-reports-get-a-title-and-separate-observed-cause-and-proposal-boxes
[h-1217-pr-eval]: history.md#2026-12-17-closed-factory-prs-are-evaluated-after-merge-or-close
[h-1217-round]: history.md#2026-12-17-one-review-round-with-two-reviewers-replaces-the-review-loop
[h-1216-effort]: history.md#2026-12-16-the-coder-starts-at-medium-effort-and-retries-higher-the-main-codex-reviewer-is-medium
[h-1211-build]: history.md#2026-12-11-build-and-tool-directories-stay-out-of-commits-a-branch-that-adds-files-there-is-rejected
[h-1203-template]: history.md#2026-12-03-the-workflow-template-is-deleted-the-docs-describe-only-the-hub
[h-1202-tiers]: history.md#2026-12-02-the-coder-picks-the-reviews-depth-sol-by-default-astra-for-an-open-question-luna-near-a-limit
[h-1202-hub]: history.md#2026-12-02-the-hub-workflow-runs-each-plugin-as-prepare-compute-and-publish-jobs-off-until-enabled
[h-1202-checked]: history.md#2026-12-02-a-prepared-runs-write-is-published-only-as-prepare-recorded-it-allows
[h-1202-prep]: history.md#2026-12-02-a-run-can-be-split-after-its-worktree-is-prepared-and-continued-without-github
[h-1202-publish]: history.md#2026-12-02-ci-records-the-runs-github-write-and-a-later-step-carries-it-out
[h-1201]: history.md#2026-12-01-in-a-cleanup-a-replacement-must-keep-what-callers-rely-on-or-the-usage-stays-a-non-deprecated-sibling-may-bridge-a-missing-successor
[h-1130]: history.md#2026-11-30-spend-less-quota-per-pr-stop-stalled-review-loops-carry-notes-between-attempts-re-review-on-sol-pace-the-reviewer
[h-1129-time]: history.md#2026-11-29-5-fix-attempts-with-a-guard-on-the-ci-jobs-time
[h-1129-pause]: history.md#2026-11-29-work-stopped-by-a-usage-limit-waits-in-a-labelled-draft-a-later-nightly-run-continues-it
[h-1129-unavailable]: history.md#2026-11-29-an-unavailable-ai-never-loses-the-runs-work-quota-readings-switch-to-cheaper-models
[h-1128]: history.md#2026-11-28-a-capped-attempt-is-resumed-once-to-finish-the-cap-is-160-turns-the-coders-transcripts-are-kept
[h-1127-notify]: history.md#2026-11-27-a-new-pr-gets-a-comment-from-github-actionsbot-that-mentions-the-repo-owner
[h-1127-usage]: history.md#2026-11-27-runs-log-their-token-usage-the-coder-leaves-the-final-verify-to-the-factory-a-bump-only-change-gets-no-model-review
[h-1127-scope]: history.md#2026-11-27-runs-stay-on-the-task-they-were-started-for-every-commit-says-what-and-why
[h-1126]: history.md#2026-11-26-no-codex-github-review-of-the-factorys-pr
[h-1125]: history.md#2026-11-25-keep-a-deprecated-call-whose-replacement-is-missing-on-the-oldest-supported-build-with-a-reason
[h-1124-codex]: history.md#2026-11-24-ci-reviews-with-codex-on-its-own-chatgpt-login-all-ci-secrets-move-to-a-branch-restricted-environment
[h-1124-detect]: history.md#2026-11-24-ci-detects-before-the-slow-setup
[h-1122-intent]: history.md#2026-11-22-agents-read-the-platform-sources-and-are-judged-on-the-platforms-intent
[h-1122-messages]: history.md#2026-11-22-the-coding-agent-writes-the-commit-messages
[h-1121]: history.md#2026-11-21-manual-runs-can-also-remove-non-blocking-verifier-findings---also-fix-workflow-input-also_fix
[h-1120-prs]: history.md#2026-11-20-ci-opens-normal-prs-not-drafts
[h-1120-builds]: history.md#2026-11-20-check-every-new-build-recorded-per-build
[h-1120-windows]: history.md#2026-11-20-windows-only-plugin-tests-are-guarded-in-the-plugin-repo-not-run-on-a-windows-runner
[h-1120-template]: history.md#2026-11-20-workflow-template-lives-in-templates-copied-into-each-plugin-repo
