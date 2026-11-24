# Decisions

## Design choices

| Concern | How |
|---|---|
| Deterministic work stays deterministic | Version bump, verifier parsing and guards are plain Python (`repo_ops.py`), with no LLM involved |
| Agents are wrapped, not rebuilt | `fix` shells out to Claude Code (`claude -p`) or Codex (`codex exec`) in an isolated git worktree |
| Subscriptions, not API keys | Both the coder and the reviewer are CLIs (`claude`, `codex`) running on their own login |
| The generator doesn't grade itself | `review` runs a fresh read-only session (`codex exec`, or `claude -p` with only Read/Glob/Grep) with a JSON output schema, plus hard guards the agent can't argue with: no since-build change anywhere, no `failureLevel` change, no `.github/` or agent-config (`CLAUDE.md`, `AGENTS.md`, `.claude/`, `.codex/`) edits, no deleted, moved-out, disabled or removed tests. The guards are line heuristics over the diff (`guard_checks`): they catch the obvious cases and the reviewer covers the rest. CI uses Claude for both, so Codex's GitHub PR review is the cross-vendor check |
| Fixes follow the platform's intent, not the verifier | Plugin Verifier only finds the problems. Both agents get the IntelliJ sources of the oldest supported build and the target ([platform_sources.py](../factory/platform_sources.py)). The coder traces each call site's thread and lock and writes its reasoning into the commit message. The reviewer sees the original notices and those messages, and rejects the deprecated behaviour renamed, unless the reason given covers that call site |
| Second opinion is checked, not obeyed | Each Codex PR comment is judged by the agent against the code; only confirmed issues are fixed, the fixes must pass verify and review again or they are dropped, and every comment gets a reply saying which |
| Bounded loops | `max_fix_attempts` (default 3) for both build failures and review concerns, then escalate as a draft PR. One Codex review round per PR |
| Human in the loop | Locally, `human_gate` calls `interrupt()`; the run is checkpointed and can be resumed hours later. In CI (`--auto-gate`) merging the PR is the gate |
| Every new build is checked | Targets are exact builds (`compat/263.7307.200`), not IDE versions. A build is skipped if tag `compat-checked/<build>` exists, or a PR from its branch exists in any state, so a daily cron is safe after a merge deletes the branch. While any compat PR for the same IDE version is open, newer builds wait |
| Verification must cover the target | A clean verify counts only if the verifier wrote a report for the target build or a newer one of the same version. Otherwise the run escalates instead of shipping or tagging an unchecked build |
| Machine failures stop the run | Gradle not starting (no JDK, a program that can't be launched) or a full disk raise `SetupError` (`status=setup_error`, exit 2) instead of going to the fixer, which can't fix them and would escalate a pointless PR |
| Agent code runs without publish rights | The agents and Gradle get an environment without the GitHub token (`untrusted_env`); CI checkouts don't persist credentials, and pushes go through `gh auth setup-git`. The Claude reviewer runs with `--safe-mode`, so hooks or CLAUDE.md written by the coder don't load |
| Auditable | Every node appends to `history`, which goes into the PR body and the run log |

## Log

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
Why: "Remove deprecated API usages (agent attempt N)" told the maintainer nothing (TerminaLinker PR 1). The agent writes a subject and a why to a file named per call; the factory sanitises it, falls back to the old subject, and adds a `Factory-Attempt` or `Factory-Step` trailer. Each attempt stays its own commit, so a reviewer-driven reversal stays visible.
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
- **Codex fixes:** in the Codex phase they may not add a goal usage, compared by text, not count.

Rejected: an ordered level like "deprecations and up", because the verifier kinds have no severity order. Also rejected: reusing `compat/<build>`, because a closed cleanup PR would mark the build rejected for daily runs.

**2026-11-20: Codex doesn't run in CI; its GitHub PR review is the cross-vendor check.**
Why: Codex's ChatGPT login uses single-use, rotating refresh tokens, so a copy of `~/.codex/auth.json` in CI and on the maintainer's machine log each other out ([CI/CD auth docs](https://developers.openai.com/codex/auth/ci-cd-auth); openai/codex issues #9634, #17340).
Rejected: copying `auth.json` into a secret (tried first, see above); a Codex API key (pay per use, the maintainer declined); `CODEX_ACCESS_TOKEN` (ChatGPT Business/Enterprise workspaces only).

**2026-11-20: CI runs `claude:opus:high` as both fixer and reviewer.**
The maintainer's choice. Same vendor writes and grades, so the reviewer starts fresh, read-only, in `--safe-mode`, and Codex's PR review adds the second vendor.

**2026-11-20: CI opens normal PRs, not drafts.**
Why: Codex's automatic review is triggered when a PR is opened for review. Escalations stay drafts.

**2026-11-20: Check every new build, recorded per build.**
Why: the maintainer wants each new version checked; bugfix and EAP builds can break APIs. A clean check is marked with a tag, not a branch, so the branch list stays clean (one tag per checked build, ~10 a year on the release channel). A newer build of the same IDE version waits while that version's compat PR is open, rather than opening a second PR.

**2026-11-20: Windows-only plugin tests are guarded in the plugin repo, not run on a Windows runner.**
Why: `windows-latest` costs twice the minutes on private repos and its path through the workflow is untested. Cost: CI never checks Windows path handling.

**2026-11-20: Workflow template lives in `templates/`, copied into each plugin repo.**
Why: as `.github/workflows/` in this repo it ran here on schedule and failed (no secrets). Cost: the copies drift and must be updated by hand.

## Open items (2026-11-20)

- **Tested on a real PR (2026-11-22, TerminaLinker PR 1, an `also_fix=deprecated` run):** fixer, reviewer and `open_pr`; Codex's login is `chatgpt-codex-connector[bot]`. The merged PR carries a human fix on top (c2aa83e), so the factory's own result wasn't what shipped; see the 2026-11-22 intent entry and item W. Untested: a Codex review with findings (inferred: inline comments in a PR review, `has_any_findings` true) and the address/reply loop.
- **Rollout deferred:** ga_helper and github-pr-comments-plugin. Their tests have only run on Windows, so start with a `verify_only` run ([operations](operations.md#set-up-a-plugin-repo)).
- **R:** locally, running out of fix attempts escalates straight to a pushed draft PR without asking at `human_gate`. Proposed: route local escalation through the gate.
- **S (2026-11-21):** a second local run for the same build and branch removes the worktree of a run paused at `human_gate`; approving the paused one then pushes the second run's commits. Compat and cleanup runs alike. Proposed: run-specific worktrees, and push the reviewed commit recorded in the checkpoint.
- **W (2026-11-24):** the second PR 1 replay (with the 05885d4 fixes) matched c2aa83e on the filter path, including the 253 `failJob` quirk, and left the click handler synchronous. Two misses remain, which neither the coder nor the reviewer caught:
  - the click-time call of `runReadActionSafely` through the `OpenFileLink` `currentLine` lambda;
  - `nonBlocking().executeSynchronously()` on the EDT, claimed to have "no EDT assertion", although its fallback asserts off-EDT (`ProgressIndicatorUtils`, 263:143, 253:130) when the EDT holds no write-intent.
  Caller tracing through lambdas and claims about what a platform call asserts are where both agents are weakest; Codex's PR review is the remaining cross-check.
- **U (2026-11-22):** the coder's commit messages go into the reviewer's prompt and could argue for an approval. Not a new exposure: the diff (code comments) is coder text in the same prompt. Possible step: move the review rules to `--append-system-prompt` for the Claude reviewer.
- **V (2026-11-22):** the IDEA sources jar has duplicate paths (37 in 2026.3, some with different content); the last one unpacked wins, so a declaration in the other copy is invisible to the agents.
- **T (2026-11-21):** a cleanup run that escalates after a clean verify with progress opens a broken draft instead of the last clean commit. Proposed: record that commit in `goal_progress` and open it as the PR.
- Deferred review findings (full review, 2026-11-20), each narrow:
  - M: only the first 100 comments are read (the review is tied to the PR head since 2026-11-22).
  - N: Codex replies can be duplicated on resume or partly posted on failure; verdicts aren't rechecked after a second fix loop.
  - O: `pr_exists` also matches fork PRs with the same branch name.
  - Q: hosted runs (`repo_url`) reuse a clone keyed only by repo name.

## Ideas

- **Fan out over all plugins:** a parent graph that uses `Send` to run one subgraph per repo.
- **Control room in the IDE:** a small JetBrains plugin that lists paused threads through `langgraph-sdk` and resumes them, with the diff in the IDE's diff viewer.
- **Evals:** replay past platform migrations (known before/after commits) as a LangSmith dataset to compare agents and models.
