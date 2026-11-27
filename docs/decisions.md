# Decisions

## Design choices

| Concern | How |
|---|---|
| Deterministic work stays deterministic | Version bump, verifier parsing and guards are plain Python (`repo_ops.py`), with no LLM involved |
| Agents are wrapped, not rebuilt | `fix` shells out to Claude Code (`claude -p`) or Codex (`codex exec`) in an isolated git worktree |
| Subscriptions, not API keys | Both the coder and the reviewer are CLIs (`claude`, `codex`) running on their own login |
| The generator doesn't grade itself | `review` runs a fresh read-only session (`codex exec`, or `claude -p` with only Read/Glob/Grep) with a JSON output schema, plus hard guards the agent can't argue with: no since-build change anywhere, no `failureLevel` change, no `.github/` or agent-config (`CLAUDE.md`, `AGENTS.md`, `AGENTS.override.md`, `.claude/`, `.codex/`, `.agents/`, `.mcp.json`) edits, no deleted, moved-out, disabled or removed tests. The guards are line heuristics over the diff (`guard_checks`): they catch the obvious cases and the reviewer covers the rest. A change that is exactly the factory's own version bump gets the guards only. CI codes with Claude and reviews with Codex |
| Fixes follow the platform's intent, not the verifier | Plugin Verifier only finds the problems. Both agents get the IntelliJ sources of the oldest supported build and the target ([platform_sources.py](../factory/platform_sources.py)). The coder traces each call site's thread and lock and writes its reasoning into the commit message. The reviewer sees the original notices and those messages, and rejects the deprecated behaviour renamed, unless the reason given covers that call site |
| Runs stay on their task | The coder fixes only the blocking problems (plus `--also-fix` usages when asked), and the reviewer judges only what the diff changes and breaks. Other verifier notices are out of scope for both |
| Bounded loops | `max_fix_attempts` (default 3) for both build failures and review concerns, then escalate as a draft PR. Each attempt has 80 turns and 70 minutes; one that runs out is discarded |
| Human in the loop | Locally, `human_gate` calls `interrupt()`; the run is checkpointed and can be resumed hours later. In CI (`--auto-gate`) merging the PR is the gate |
| Every new build is checked | Targets are exact builds (`compat/263.7307.200`), not IDE versions. A build is skipped if tag `compat-checked/<build>` exists, or a PR from its branch exists in any state, so a daily cron is safe after a merge deletes the branch. A closed, unmerged PR labelled `compat-factory-ignore` doesn't count once its branch is gone, so a build can be rerun ([operations](operations.md#rerun-a-build-keeping-its-pr)). While any compat PR for the same IDE version is open, newer builds wait |
| Verification must cover the target | A clean verify counts only if the verifier wrote a report for the target build or a newer one of the same version. Otherwise the run escalates instead of shipping or tagging an unchecked build. The factory names the target to Gradle (`compatFactoryTargetIde`), so a plugin's verifier block can check exactly that build |
| Machine failures stop the run | Gradle not starting (no JDK, a program that can't be launched), a full disk, or `verifyPlugin` resolving no IDE while the build scripts are unchanged from base raise `SetupError` (`status=setup_error`, exit 2) instead of going to the fixer, which can't fix them and would escalate a pointless PR. `--verify-only` exits 1 (`status=verify_problems`) when the build failed or a blocking problem is left |
| Agent code runs without publish rights | The agents and Gradle get an environment without the GitHub token (`untrusted_env`); CI checkouts don't persist credentials, and pushes go through `gh auth setup-git`. The Claude reviewer runs with `--safe-mode`, so hooks or CLAUDE.md written by the coder don't load; the Codex reviewer works in a clean checkout of HEAD, so it reads only committed instruction files, which the guards reject (and then no LLM review runs). This keeps tokens out of reach of the environment, not of code that looks for them: see the 2026-11-24 accepted risks |
| Auditable | Every node appends to `history`, which goes into the PR body and the run log |

## Log

**2026-11-27: A re-review gets the previous concerns and what changed since, not the whole branch.**
Why: on ga_helper PR 2 the re-review of a comment-only fix read 375k tokens, re-judging a branch the first review (1.1M) had already seen.
How: after a model review that requested changes, the next one gets those concerns, the concerns of earlier re-reviews since the last full review (to check their fixes weren't undone), the branch's file list, the diff since the reviewed commit, and the branch's whole change to the files that diff touches. It repeats each unresolved concern even where the changes don't touch its line, judges what the changes since break, and summarises the whole branch, since the PR shows only the last summary. What earlier reviews saw and didn't flag is out of scope unless the changes make it wrong. In `--also-fix` runs it rechecks every leftover reason, since the coder may have changed any. The guards still check the whole diff, and the effort stays high.
Full review instead: the first review; after an approval (a maintainer's revise); after a rejection by the guards alone, which no model saw; when the reviewed commit is no longer in the branch or a merge came in since; or when the re-review's diffs would exceed the 60,000-character cap, as a cut re-review would become the next one's baseline.
Unmeasured: whether a re-review that sees less misses a regression the first one would have caught. Compare re-review verdicts with the human merge on the next runs.

**2026-11-27: Runs log their token usage; the coder leaves the final verify to the factory; a bump-only change gets no model review.**
Why: the maintainer wants runs to use fewer tokens, and there was no data on where they go.
- **Usage:** each coder attempt and Claude review logs tokens per model (input, cache read, cache write, output) and subagent runs from claude's JSON; each Codex review logs its tokens from `codex exec --json`; each verify logs its minutes. The usage goes on the history entry's second line, so the PR body's factory log leaves it out. List-price cost alone can't say what a subscription quota counts. Parsing is best effort: a changed field never fails a run.
- **Gradle:** the coder checks its change with `test` (not `-q`, which hides the failing tests), and runs `verifyPlugin` once before finishing a fix for a verifier problem, reading only that problem's reports. It used to be told to run `buildPlugin test verifyPlugin`, whose console lists every notice per IDE, and the factory deletes those reports and verifies again anyway.
- **Bump-only:** when no agent ran and the branch's whole change is exactly what `bump_versions` makes of the base's `gradle.properties`, the guards decide without a model review or the sources download.
Further savings wait for that data (Ideas).

**2026-11-27: Runs stay on the task they were started for; every commit says what and why.**
Why: ga_helper's first full run (draft PR 1) fixed the 233 break in attempt 1 with seven lines of Gradle config. The fix prompt also offered the non-blocking notices "if small and safe", and the reviewer was shown all of them. It then rejected the clean fix over experimental Find Usages APIs the diff never touched. Attempts 2 and 3 went into unrequested cleanup and hit the 80-turn limit. The factory committed attempt 3's half-done edits under a subject-only fallback message, including a reflective lookup that hid usages from the verifier.
What changed:
- **Scope:** the coder gets the blocking problems, the `--also-fix` usages when asked for, the reviewer's concerns and the maintainer's note, and is told to leave everything else alone. The reviewer sees only those problem kinds and judges by cause: each concern names a changed line and what it breaks, including unchanged callers. Untouched code and notices the diff didn't cause are out of scope. Hiding a usage from the verifier (reflection, string lookups, suppressions) is against the rules in every run, not only cleanups.
- **Unfinished attempts:** the claude coder returns JSON, so each attempt logs its turns, minutes and list-price cost. An attempt that fails in any way (turn limit, the timeout, now 70 min from 2 h, a usage limit, an API error) is discarded back to the commit it started from, not committed. A coder that commits itself has its commits folded back into staged changes, so they get the same checks. Edits already in the worktree when an attempt starts (the maintainer's, at `human_gate`) are committed first, so a discard can't take them.
- **Commit messages:** a commit needs a subject and a body, checked before the factory cuts a long subject or adds its trailer. If the message file lacks either, the coder's session is resumed once with no tools and the staged diff, and asked for the message. Otherwise, or for a coder that isn't the built-in claude, the edits are discarded. The version-bump commit lists the property changes it made.
- **Nothing new for the reviewer:** when neither HEAD nor the coder's leftover reasons changed since the last review, its verdict stands. A second review of the same diff could otherwise approve what the first rejected. Verify still runs: a flaky test or a network error can pass the second time.
- **Log:** every review's concerns go into the run log, and the run log is printed as it happens.
Rejected:
- Raising or dropping the 80-turn limit: no data behind any number. The logged turns per attempt are the data to set it from. A cap also stops claude cleanly, with its JSON, where the timeout kills it.
- Comparing notices before and after to catch new ones: reports are capped per file with an overflow line, so removing one finding can surface an old one as new.
- Using the coder's final summary as the commit message when the file is missing: it can hold test logs and leave out the reasons.

**2026-11-26: No Codex GitHub review of the factory's PR.**
Removed `--codex-review-wait` and the steps that waited for Codex's automatic PR review, judged its comments, fixed and replied (`codex_pr_review.py`, `wait_codex_review`, `address_codex_review`, `reply_codex_review`).
Why: it was added on 2026-11-20 as the second vendor while Codex couldn't run in CI; since 2026-11-24 the Codex reviewer before the PR is that check, with the platform sources and verifier evidence the GitHub review doesn't get. It missed PR 1's problem (2026-11-22 entry), its findings path never ran on a real PR, and each PR cost up to 20 billed runner minutes of waiting plus Codex quota.
Cost: the in-process reviewer sees only the first 60,000 characters of the diff (`MAX_DIFF_CHARS`), so a larger PR has no full-diff review before the maintainer's. A plugin repo may still turn on Codex's automatic review in Codex settings; its comments are then for the maintainer, and the factory ignores them.

**2026-11-25: Keep a deprecated call whose replacement is missing on the oldest supported build, with a reason.**
Why: in the CI replay of TerminaLinker PR 1 (item W) the coder kept the deprecated `runReadAction` helper in `SmartLineHyperlinkInfo.documentOf`, where the merged code has `Application.runReadAction(Computable)`. On 263 both are the same blocking read: the helper is `runReadActionBlocking(runnable)` (actions.kt:27). The deprecated call keeps Plugin Verifier pointing at the successor its notice names (`runReadActionBlocking`, missing on 253), so a cleanup run after the since-build passes 253 can make the real fix. The sibling silences that, and 263's Javadoc says to avoid it in plugin code (Application.java:134). Neither is scheduled for removal on 263. The coder leaves the usage with a reason (`LEFTOVERS_FILE`, shown in the PR body), and the review rule against same-behaviour siblings stays without exceptions.
Rejected: the non-deprecated sibling, as merged in c2aa83e. It gives a clean verifier report, but hides the migration and needs an exception to the sibling rule that the review of this change found contradicts the reviewer's other rules. `ReadAction.computeBlocking`, which the 263 Javadoc also names, is missing on 253.
Revisit: when a usage becomes scheduled for removal within the supported range.

**2026-11-24: CI reviews with Codex on its own ChatGPT login; all CI secrets move to a branch-restricted environment.**
Replaces the 2026-11-20 entries "Codex doesn't run in CI" and "CI runs `claude:opus:high` as both fixer and reviewer".
Why: OpenAI's [CI/CD auth page](https://learn.chatgpt.com/docs/auth/ci-cd-auth) documents a ChatGPT login on ephemeral runners: restore `auth.json`, run Codex, write the refreshed file back, one copy per serialized job stream. The 2026-11-20 attempt failed because it shared the maintainer's own `auth.json` and never wrote it back. Tested on codex-cli 0.166: two separate logins of one account, refreshed alternately twice each, all kept working. That didn't reproduce openai/codex#17340, where a newer login on another machine broke older ones. A Codex reviewer before the PR reads the platform sources and is from another vendor than the coder. Codex's PR review missed PR 1's problem (2026-11-22 entry).
How ([codex_login.py](../factory/codex_login.py), [template](../templates/compat-factory.yml)):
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

**2026-11-24: CI detects before the slow setup.**
Why: most scheduled runs end in `detect_target` within ~2 s, after ~2 min of setup (freeing disk alone took 1m34s). `run.py detect` runs first, with the graph's retries; freeing disk, Java and the factory run only when there is work, and the factory checks the build detect found.
Rejected: skipping the claude install and login check on days without work. It saves ~6 s, but a blank `CLAUDE_CODE_OAUTH_TOKEN` would then show up only on the day a new build needs the agent.

**2026-11-22: Agents read the platform sources and are judged on the platform's intent.**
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

**2026-11-22: The coding agent writes the commit messages.**
Why: "Remove deprecated API usages (agent attempt N)" told the maintainer nothing (TerminaLinker PR 1). The agent writes a subject and a why to a file named per call; the factory sanitises it and adds a `Factory-Attempt` trailer. Since 2026-11-27 there is no fallback subject: changes without a subject and a body aren't committed (see that entry). Each attempt stays its own commit, so a reviewer-driven reversal stays visible.
Rejected: messages composed by the factory (it only knows file names and counts); squashing the attempts at PR open (squash-merge on GitHub does that when wanted).

**2026-11-21: Manual runs can also remove non-blocking verifier findings (`--also-fix`, workflow input `also_fix`).**
Why: a clean build with deprecated usages ended in `no_changes`, so nothing exercised the fixer, review and PR path, and the deprecations stayed. Scheduled runs never set it.
How it differs from a compat run:
- **Branch:** its own `compat-cleanup/<build>`. Its PRs don't mark a build handled and don't make daily runs wait. It ignores the `compat-checked` tag and never pushes one.
- **Open PRs:** an open cleanup PR is skipped, not reused. The worktree starts from base, so pushing to it would drop commits added to the PR.
- **Success:** fewer distinct goal usages than at the first clean verify, not zero. A replacement can be missing in the oldest supported build. Fixing stops as soon as an attempt removes nothing. The agent writes a reason for each usage it leaves, and the PR body lists them.
- **Blocked builds:** while compatibility problems block the build, the fixer isn't asked to remove usages. Otherwise removals made together with a compatibility fix would come before the baseline: undercounted, or the run would end `nothing_to_fix` and drop the compatibility fix.
- **Concurrency:** the workflow runs one factory job per repo at a time, and the push re-checks for an open cleanup PR at another commit, so two cleanup runs can't overwrite each other's PR.
- **No PR:** `nothing_to_fix` (exit 0) or `goal_not_met` (exit 1). Neither pushes anything.

Rejected: an ordered level like "deprecations and up", because the verifier kinds have no severity order. Also rejected: reusing `compat/<build>`, because a closed cleanup PR would mark the build rejected for daily runs.

**2026-11-20: Codex doesn't run in CI; its GitHub PR review is the cross-vendor check.** Replaced on 2026-11-24.
Why: Codex's ChatGPT login uses single-use, rotating refresh tokens, so a copy of `~/.codex/auth.json` in CI and on the maintainer's machine log each other out ([CI/CD auth docs](https://developers.openai.com/codex/auth/ci-cd-auth); openai/codex issues #9634, #17340).
Rejected: copying `auth.json` into a secret (tried first, see above); a Codex API key (pay per use, the maintainer declined); `CODEX_ACCESS_TOKEN` (ChatGPT Business/Enterprise workspaces only).

**2026-11-20: CI runs `claude:opus:high` as both fixer and reviewer.** Replaced on 2026-11-24: Codex reviews.
The maintainer's choice. Same vendor writes and grades, so the reviewer starts fresh, read-only, in `--safe-mode`, and Codex's PR review adds the second vendor.

**2026-11-20: CI opens normal PRs, not drafts.**
Why: Codex's automatic review is triggered when a PR is opened for review. Escalations stay drafts. That review is gone since 2026-11-26; the PRs stay ready for review because merging is the gate.

**2026-11-20: Check every new build, recorded per build.**
Why: the maintainer wants each new version checked; bugfix and EAP builds can break APIs. A clean check is marked with a tag, not a branch, so the branch list stays clean (one tag per checked build, ~10 a year on the release channel). A newer build of the same IDE version waits while that version's compat PR is open, rather than opening a second PR.

**2026-11-20: Windows-only plugin tests are guarded in the plugin repo, not run on a Windows runner.**
Why: `windows-latest` costs twice the minutes on private repos and its path through the workflow is untested. Cost: CI never checks Windows path handling.

**2026-11-20: Workflow template lives in `templates/`, copied into each plugin repo.**
Why: as `.github/workflows/` in this repo it ran here on schedule and failed (no secrets). Cost: the copies drift and must be updated by hand.

## Open items (2026-11-20)

- **Tested on a real PR (2026-11-22, TerminaLinker PR 1, an `also_fix=deprecated` run):** fixer, reviewer and `open_pr`. The merged PR carries a human fix on top (c2aa83e), so the factory's own result wasn't what shipped; see the 2026-11-22 intent entry and item W.
- **X (2026-11-25):** verify runs the plugin's tests only against the build it compiles with. A test valid on 253 broke on 263 (`TestOnlyThreading`'s helper, item W's CI replay), and only the reviewer noticed. Possible step: a second test run with `platformVersion` set to the target.
- **Y (2026-11-25):** `codex-login`'s probe, refresh and save haven't run on CI yet; the first is due around 2026-12-02 on terminalinker. Check that run's `codex-login` log: the probe write, "Codex login refreshed", and the save (stored as one line of JSON from then on). If it failed, [log Codex in again](operations.md#log-codex-in-for-ci).
- **Z (2026-11-25):** `max_fix_attempts` stays 3 until a real run with the 2026-11-25 routing fix (explained leftovers go to review). If runs still escalate for lack of attempts, try 4 through `--max-fix-attempts` in the workflow.
- **Rollout deferred:** github-pr-comments-plugin. Its tests have only run on Windows, so start with a `verify_only` run ([operations](operations.md#set-up-a-plugin-repo)).
- **TerminaLinker's verifier block (2026-11-26):** it verifies "the newest IDE on any channel", today 263.8311.30, a newer 263 build that covers release targets. Once a 271 EAP ships, the next 263 bugfix build comes back unverified. Switch it to `compatFactoryTargetIde` ([operations](operations.md#verify-against-your-setup)).
- **ga_helper onboarding (2026-11-26):** `pluginSinceBuild = 233` (open-ended until-build) and a verifier block for IU 2023.3 plus `compatFactoryTargetIde` are in its fa199c0. The CI verify-only run passed as planned: tests ran on Linux, IU-263.7307.353 was verified and is compatible, and the only blocker is one compatibility problem on 233 (an `EditorTabTitleProvider` super call missing there). The first full run (2026-11-27) fixed it in attempt 1 (5b98772, `jvmDefault = NO_COMPATIBILITY`), then escalated as draft PR 1 after out-of-scope attempts (2026-11-27 entry). The rerun the same day, with the scope, commit-message and usage changes (PR 1 labelled `compat-factory-ignore`, its branch kept as `reference/compat-263.7307.353-run1`), opened PR 2 in 35 minutes: the same 6-line Gradle fix, nothing else touched, approved on the second review after a commit-message correction (Kotlin's default jvm-default mode at language version 1.8 is `disable`, not `enable`). Pending: merging PR 2 (squash, so the first commit's wrong claim stays out of master). Follow-ups:
  - **Floor-only problems:** a blocking problem only on the oldest supported IDE sends a compat run to the fixer, and the PR header says "Widens compatibility to <version>" even for an open-ended range. Proposed: keep it blocking, but name the failing IDE in the PR title and header.
  - **Protected paths:** nothing keeps the agent out of a file the maintainer wants left alone, such as one of ga_helper's that uses an API scheduled for removal. `escalate` pushes a draft without `guard_checks`.
  - **Verify-only threads (full review, 2026-11-26):** `resume` on a thread paused by `--verify-only` continues past the breakpoint, so `--action reject` can reach `escalate` and push a draft. And `target_verified` accepts an IDE report directory by name alone, so an empty one passes as verified. Both narrow and older than this.
  - Deferred: since-build from the patched `plugin.xml` for `source_roles` (the pinned verifier IDE already gives the floor); `verifyPluginProjectConfiguration` in the verify command (an onboarding check instead).
- **Scope gaps (full review, 2026-11-27):**
  - A plugin whose verifier `failureLevel` fails the build on non-blocking kinds (deprecated, internal) gives the coder only Gradle's output tail, and the scope rule tells it to leave those notices alone. No onboarded plugin sets one. Possible step: treat the reported kinds as in scope when the build failed without a blocking kind.
  - An `--also-fix` attempt that is discarded (turn limit, timeout) reads as "removed nothing" and ends the cleanup, as an attempt that changed nothing does. Whether an unfinished attempt deserves another try is open.
- **R:** locally, running out of fix attempts escalates straight to a pushed draft PR without asking at `human_gate`. Proposed: route local escalation through the gate.
- **S (2026-11-21):** a second local run for the same build and branch removes the worktree of a run paused at `human_gate`; approving the paused one then pushes the second run's commits. Compat and cleanup runs alike. Proposed: run-specific worktrees, and push the reviewed commit recorded in the checkpoint.
- **W (2026-11-24):** the second PR 1 replay (with the 05885d4 fixes) matched c2aa83e on the filter path, including the 253 `failJob` quirk, and left the click handler synchronous. Two misses remain, which neither the coder nor the reviewer caught:
  - the click-time call of `runReadActionSafely` through the `OpenFileLink` `currentLine` lambda;
  - `nonBlocking().executeSynchronously()` on the EDT, claimed to have "no EDT assertion", although its fallback asserts off-EDT (`ProgressIndicatorUtils`, 263:143, 253:130) when the EDT holds no write-intent.
  Caller tracing through lambdas and claims about what a platform call asserts are where both agents are weakest. Both replays had Claude review.
- **W, CI replay with the Codex reviewer (2026-11-25):** terminalinker's default branch was pointed at PR 1's base for the run (draft PR 2). The coder handled both misses above: `linesOf` reads `getCachedDocument` without a read action, as c2aa83e does, and `runReadActionSafely`'s KDoc says it asserts off-EDT without read access. The reviewer caught a new test that breaks on 263 (`TestOnlyThreading`'s helper returns the result on 253, `Unit` on 263); verify runs the tests only on the build the plugin compiles against. The run escalated because one of three attempts went to a usage the coder had already explained leaving; once every remaining usage has a reason, the run now goes to review instead. The reviewer also asked for a verifier run on the exact target build; its prompt now lists the verified IDEs and says a newer build of the target's branch counts, and that tests run only on the build the plugin compiles with. It kept the deprecated `runReadAction` in `SmartLineHyperlinkInfo.documentOf` with a reason (click-time on an EDT that may hold no lock; `runReadActionBlocking` is missing on 253), where the merged code has the non-deprecated `Application.runReadAction(Computable)`, the same blocking read. The replay's choice stands; see the 2026-11-25 entry on keeping deprecated calls.
- **U (2026-11-22):** the coder's commit messages go into the reviewer's prompt and could argue for an approval. Not a new exposure: the diff (code comments) is coder text in the same prompt. Possible step: move the review rules to `--append-system-prompt` for the Claude reviewer.
- **V (2026-11-22):** the IDEA sources jar has duplicate paths (37 in 2026.3, some with different content); the last one unpacked wins, so a declaration in the other copy is invisible to the agents.
- **T (2026-11-21):** a cleanup run that escalates after a clean verify with progress opens a broken draft instead of the last clean commit. Proposed: record that commit in `goal_progress` and open it as the PR.
- Deferred review findings (full review, 2026-11-20), each narrow:
  - O: `branch_prs` also matches fork PRs with the same branch name.
  - Q: hosted runs (`repo_url`) reuse a clone keyed only by repo name.

## Ideas

- **Fan out over all plugins:** a parent graph that uses `Send` to run one subgraph per repo.
- **Control room in the IDE:** a small JetBrains plugin that lists paused threads through `langgraph-sdk` and resumes them, with the diff in the IDE's diff viewer.
- **Evals:** replay past platform migrations (known before/after commits) as a LangSmith dataset to compare agents and models.
- **Token savings to weigh once runs log their usage (2026-11-27):** ranked by expected effect; each needs a matched replay (ga_helper's 263.7307.353, TerminaLinker PR 1) before it ships. First data, ga_helper PR 2: coder attempts of 22 and 36 turns, ~550k cached input, 20-30k cache writes and ~10k output each ($0.5 at list price); Codex reviews of 1.1M and 375k input tokens, ~90% cached, 3-4k output. By raw count the reviewer reads the most; re-reviews are trimmed since (log entry of the same day).
  - Bounded hints computed before the coder starts: the plugin's call sites and the declaring file in each source tree per blocking problem. Kotlin top-level declarations defeat a plain class-to-file map, and grep misses callers through lambdas (PR 1's decisive one), so hints only, with METHOD unchanged.
  - A locator subagent on Haiku or Sonnet (`--agents`, tested on 2.1.332) for searching sources, returning file and line references only; Opus reads the decisive lines and judges. Worth it only if searches dominate the coder's tokens.
  - Rejected: resuming the previous coder session on retries (a long transcript with reasoning about discarded edits, and the cache may not outlive verify and review); a cheaper coder model or effort without an A/B replay.
