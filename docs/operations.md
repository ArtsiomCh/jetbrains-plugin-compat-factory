# Operations

## Marketplace exceptions

1. Use an enabled **private** hub with Issues enabled and the normal App and AI environments.
   Deploy only after a factory commit containing all three reusable workflows and the
   `MARKETPLACE_TOKEN` declaration in `exceptions.yml` is on main.
   Copy the caller and update all four pins together as described under [Bump pinned versions](#bump-pinned-versions).
   An older workflow that lacks the declaration rejects the caller's named secret.
   Land those pins in the hub before or with the new inventory.
2. Create the hub environment `factory-marketplace`, restrict deployments to the trusted default
   branch and repeat the step 5 branch-rule check with `factory-marketplace` before adding a
   secret. Set its environment secret `MARKETPLACE_TOKEN` to the owner's Marketplace bearer
   token. Keep it out of repository secrets, other environments, plugin repositories and logs.
   Use the minimum access available and revoke it if exposed. The internal API and token
   permissions may change. This flow never marks reports resolved.
3. For both checks, put the numeric Marketplace listing ID under `exceptions` on the same
   entry as `repo` in the hub's `plugins.yml`. Omit that block for compatibility only.

   ```yaml
   plugins:
     - repo: owner/plugin
       exceptions:
         marketplace_id: 12345
     - repo: owner/compatibility-only
   ```

4. Dispatch with `exceptions_only` and optionally `plugin`. Leave build, cleanup, verify-only
   and evaluation inputs unset. This can publish a PR. Scheduled runs check every opted-in
   plugin serially after compatibility and evaluation. Normal manual dispatches skip exceptions.
   Review the private job summaries, transcripts and the hub's bot-owned tracker issue.
   The tracker stores counts and hashed report identifiers. Keep its JSON intact.
   An attempted sample waits for a new eligible report or manual retry. Complete polls remove
   obsolete groups and hashes. A partial poll reports missing or malformed rows and preserves
   prior history. Check the private compute summary for the coder's claims and review concerns.
   Closing or merging its PR suppresses further proposals. An existing branch without a PR
   requires manual inspection. To disable polling, remove the entry's `exceptions` section.

An empty index is a complete poll with zero groups. It skips the resolved-title and trace
requests. This includes the [specific empty-index 404](design.md#marketplace-exception-policy).
For a failed poll, check the plugin ID, operation, reason and HTTP status in the retrieval log.
Even private logs can retain signed download URLs and user reports, so the CLI omits raw
error details. Check the inventory summary for excluded ambiguous versions (up to 100 shown).
Inspect conflicting or unusable tags and repeated or inconsistent version changes there.

Use full IDEA Ultimate builds (`IU-`). The factory discovers Java and Kotlin packages under
root or module `src/main/java` and `src/main/kotlin`, and under root `src/` when the path
matches the package (for example, `src/com/example/MyAction.java`). No package list is needed.
Prefer exact `VERSION` or `vVERSION` release tags. Without either tag, a unique first-parent
version change in the root Kotlin build, Gradle properties or plugin descriptor can support
a draft. See the [release rules](design.md#marketplace-exception-policy). Verify the distributed source revision
before marking it ready. A named class-loading failure with only one owned frame requires
one matching declaration in the reported owner in both revisions. Local preparation logs
explain missing releases, source mismatches and changes after fetch. During detection,
`already_handled` ends the graph for both a diagnosis and an existing PR. Check the log
for which occurred. The release feed maps listed builds to installer
versions. Unlisted builds use their build number. Other products and missing evidence stay private.
The collector accepts at most
1,000 listing entries. Oversize job outputs (100,000 characters) or tracker bodies (65,000)
fail closed. For independent reproduction, add one new root `src/test/java` or `src/test/kotlin`
file whose path matches the test class and which contains one test. For a root Kotlin build
with `sourceSets` mapping Java `main` to `src` and `test` to `tests` via
`java.setSrcDirs(listOf(...))`, add one Java file under `tests/` instead.
`src/test` would be shipped as production in that layout. With flat production packages
and no recognized source-set pair on the base, omit test files from the proposal and
investigate the layout manually. The job runs Gradle
`test --tests` in separate snapshots with fresh homes and a 20-minute limit each. It requires
the same named test to fail on base with the matching class, plugin method and missing class
if present, then pass on head. Unsupported layouts, symlinks or missing reports leave a draft.
Review the code and regression manually before merging.

## Run locally

```bash
pip install -e ".[dev]"
claude /login                   # only if using Claude
codex login                     # only if using Codex
cp .env.example .env            # FACTORY_AGENT, FACTORY_REVIEWER, ...
# Review .env first. Source only trusted shell assignments, quoting commands with spaces.
set -a
. ./.env
set +a

python run.py start --repo ../my-plugin --verify-only   # check the GitHub default branch without an agent or PR
python run.py start --repo ../my-plugin                 # full run, asks you at the gate
python run.py start --repo ../my-plugin --remote private --base main   # override both choices
python run.py start --repo ../my-plugin --no-wait       # pause at the gate and exit
python run.py start --repo ../my-plugin --channel eap   # track EAP builds instead
python run.py start --repo ../my-plugin --verify-cmd "./gradlew verifyPlugin"
python run.py start --repo ../my-plugin --also-fix deprecated   # cleanup PR from compat-cleanup/<build>
python run.py resume --thread compat-1a2b3c4d --action revise --note "use the new ProjectActivity API"   # fix, verify, back to the gate without another full round
python run.py resume --thread compat-1a2b3c4d --action retry_review   # a new review round, e.g. after the reviewer failed
pytest
```

- **Trust:** a local run builds agent-edited code as you. The factory keeps the GitHub token out of its environment and stops gh and git over HTTPS there from using your stored logins (a build's HTTPS git fetch that needs them fails; SSH still works), but that code can still read your files: gh's keyring entry, `~/.codex/auth.json`, the Claude login, SSH keys. Run plugins whose code you don't trust only in a throwaway VM or container ([design](design.md#agent-code-runs-without-publish-rights)).
- **JDK:** Gradle needs one. If `java` isn't on `PATH`, set `JAVA_HOME` first; otherwise the run stops with `status=setup_error` (exit 2).
- **Don't set `ANTHROPIC_API_KEY`:** `claude -p` then bills the API instead of the subscription.
- **Side effects of a full run:** approving at the gate opens a PR, and running out of fix attempts pushes a draft "[needs human]" PR without asking; local escalation doesn't go through the gate yet. Locally a clean build pushes nothing.
- **Usage limits:** before each coder attempt and review the factory reads that CLI's quota (one Haiku turn for claude, none for codex) and logs it. At `FACTORY_QUOTA_THRESHOLD` percent (default 75) the coder uses `FACTORY_AGENT_FALLBACK` if set. The automatic flow has one full round and at most one focused confirmation. The full round uses the required reviewer on `FACTORY_REVIEWER`, or on `FACTORY_REVIEWER_FALLBACK`, if set, at 95% of a window; and, if `FACTORY_REVIEWER_SECOND` is set (not `none`), a second one in parallel, skipped over 50% of a window or when it fails (thresholds: [design](design.md#an-unavailable-ai-never-loses-the-work)). The log lines before the round name each model and why. If the required reviewer fails, the run stops at the gate with the reason; if the coder hits its limit, no more attempts run (`status=agent_unavailable`, exit 1, when there is nothing to ship). Pausing at a limit ([Paused PRs](#paused-prs)) needs `--auto-gate`.
- **Platform sources:** before an agent runs, the factory downloads the IntelliJ IDEA sources jar for the target and for the oldest supported branch. Each is ~190 MB, unpacked read-only to ~340 MB under `FACTORY_PLATFORM_SOURCES` (default `~/.cache/compat-factory/platform-sources`) and reused after that; delete a folder there to drop it. `FACTORY_PLATFORM_SOURCES=none` turns this off. A build JetBrains doesn't publish sources for (EAP builds, other IDEs' build numbers) falls back to the IDE version, and otherwise the run goes on without sources, noted in the factory log.
- **Stopping a run on Windows:** stopping the parent shell leaves `python run.py` and a running `claude -p` agent alive; find them by command line and stop them by process ID.
- Worktrees go to `<plugin repo>/../.compat-worktrees/<repo>-<build>` (cleanup runs: `<repo>-cleanup-<build>`), recreated on every new run. `start --thread` takes only a new thread ID; continue an existing one with `resume`.
- **A split run** ([design](design.md#agent-code-runs-without-publish-rights)): `run.py prepare --repo ../my-plugin --target-build <build> --out prep/` does the GitHub part (without `--base` it asks GitHub for the default branch) and publishes a hand-over itself. Then `run.py start --from-prep prep/ --repo <new dir>/my-plugin --auto-gate --intent w.json` continues offline in a repository rebuilt from `prep/work.bundle`, and writes `w.json.bundle` next to the intent when the write pushes a commit. `run.py publish --intent w.json --prep prep/ --bundle w.json.bundle --repo <another new dir>/my-plugin` (a new directory each attempt) does the write as the record allows it (exit 2, `status=publish_refused`, when it doesn't fit). Only a prepared run records its write: `--intent` needs `--from-prep`, and `publish` needs `--prep`, `--bundle` and `--repo` (the bundle is absent when nothing is pushed). The new directory and the worktree next to it (`<new dir>/.compat-worktrees/my-plugin-<build>`) must not exist or must be empty.
- **Choose the destination.** For `start`, `detect` and `prepare`, pass `--remote NAME` to select a configured remote. Otherwise the factory uses `origin`, then the sole remote. If neither applies, run `git remote -v` and choose or configure a remote. Fetch and every push URL must point to the same github.com repository over HTTPS or SSH. Omit `--base` to use its default branch. Resume reuses the recorded destination and refuses a changed repository.
- **Overlapping names.** If you have both `team` and `team/fork`, the factory refuses either one because their tracking refs can collide. Rename one remote or use a separate checkout. You can still select an unrelated remote.
- **Blocked fetch.** If a local tracking ref such as `refs/remotes/origin/release` blocks `release/2026`, inspect the reported ref and remove it only if you know it is stale. Otherwise use a fresh checkout.
- **On a fork**, select the fork explicitly if needed. For example, `python run.py detect --repo ../my-plugin --remote private` checks the repository named by `private`. On github.com, any inherited `GH_REPO` and every push URL must name that same repository (exit 2, `status=setup_error` on mismatch).
- **A preview.** `run.py detect --repo ../my-plugin` runs only the first node, which asks GitHub what a run would pick (a new build, a cleanup with `--also-fix`, a paused draft with `--paused any`) and changes nothing.
- **Recover locally.** Give a long run a known `--thread` ID. After an interruption, stop any surviving worker and run `python run.py resume --thread <id>` from the same directory. Supply `--action` only for a pending gate. Recovery can complete a previously approved or automatic publication. Inspect any unexpected edits or changed commits before continuing. Preserve your changes separately and restore the saved checkout, or use a new checkout and thread. Never run two copies against the same worktree.
- **Upgrading.** Finish old threads on the old version. Start with a fresh database using `python run.py --db new.sqlite start ...` and pass the same `--db` before `resume` or `retro`. There is no conversion.

## Choose agents

For a local run, use `python run.py start --repo ../my-plugin` with the flags below. For a manual
hub run use the corresponding fields under **Run workflow**. An explicit value overrides the exported
environment variable locally or the Actions repository variable in the hub. Blank dispatch fields
inherit those variables. Scheduled runs use the variables directly.

| Role | Local flag | Dispatch field | Persistent variable |
|---|---|---|---|
| Coder | `--agent` | `agent` | `FACTORY_AGENT` |
| Coordinator | `--orchestrator` | `orchestrator` | `FACTORY_ORCHESTRATOR` |
| Required reviewer | `--reviewer` | `reviewer` | `FACTORY_REVIEWER` |
| Optional reviewer | `--reviewer-second` | `reviewer_second` | `FACTORY_REVIEWER_SECOND` |

Orchestration is always active on agent runs, including resume. Verify-only skips it.
The coordinator defaults to the native coder in a separate session. With a custom
`FACTORY_AGENT_CMD`, select a coordinator explicitly. Log in to its CLI as well
if it uses a different provider. For example, in Bash, export
`FACTORY_AGENT_CMD='my-agent --task {prompt}'` and
`FACTORY_ORCHESTRATOR=claude:opus:medium`. Use a standalone `{prompt}` argument.
The runner splits the command into arguments and replaces that token directly.
Keep the original command exported for `resume`. SQLite saves the selected native
roles and coordinator but omits the command. Verify-only ends at verification,
including on resume.

For example, pick one row and set the second reviewer to `none` for a single reviewer.

| Configuration | Coder | Reviewer |
|---|---|---|
| Claude only | `claude:opus:medium` | `claude:sonnet:high` |
| Codex only | `codex:gpt-6.2-sol:high` | `codex:gpt-6-luna:high` |
| Claude implements | `claude:opus:medium` | `codex:gpt-6.2-sol:medium` |
| Codex implements | `codex:gpt-6.2-sol:high` | `claude:opus:high` |

Use a model available to your account. A bare CLI name uses its defaults. To keep the default model
but choose effort, use e.g. `codex::high`. Locally `--agent` also overrides `FACTORY_AGENT_CMD`.
Claude model IDs may end in the literal `[1m]`, for example `claude:opus[1m]:high`.
With no required reviewer specified, the factory checks for the other CLI's login and prefers it.
Otherwise it announces a fresh review by the coder's vendor. An explicit selection never switches vendors.

On CI an explicit coder replaces the default retry and fallback models. An explicit reviewer replaces
its default fallback. Either selection turns off the automatic second reviewer. To add one, specify a
second model. Set `FACTORY_AGENT_RETRY`, `FACTORY_AGENT_FALLBACK` or `FACTORY_REVIEWER_FALLBACK`
only for the same CLI as that role. A one-run CLI or dispatch selection drops incompatible inherited
retries and fallbacks with a notice. Mismatches within the same configuration are errors.
When login availability determines the reviewer, an incompatible inherited fallback is also
dropped with a notice. CI uses the chosen reviewer's default fallback and local runs use none.
For a single-provider run, leave `FACTORY_SELF_EVAL` at `auto`, set it to `off` or use that same vendor.

**Hub version.** Use a caller with the `orchestrator` input and
[four matching pins](#bump-pinned-versions). Check the pinned revision before
dispatching. A newer checkout alone cannot update a hub.

## Budget and interpret a run

Allow for builds, agents and verification after each worker commit. The default
`--max-fix-attempts` is five charged attempts. The attempt that answers findings
uses that same budget. An interrupted worker keeps its reservation. A usage
limit refunds an attempt only when its edits are discarded.

At eligible verification and review checkpoints Python reserves calls before dispatch.
Each run allows 15 coordinator decisions (including one possible correction),
two consultation panels and one optional critique panel. Panel calls use separate sessions. Resume carries
spent budgets forward. After two turns without progress, an explicit coordinator
escalation, a provider failure or a limit, look for the Python fallback in the log.
A coordinator escalation can still end in a ready PR. When fallback disables the
coordinator, Python continues without it for the rest of the run. If the findings
have yet to be classified, they get no dispositions and no focused check. Even a
coder's `fixed` answer then leaves any correctness or compatibility hold in place.
Check the final status and the
[retrospective](#inspect-a-run-retrospective) for the outcome and action trace.

Missing optional advice can leave the worker without a proposal. Once critique
starts, every critic must accept the selection. An incomplete or rejected critique
stops the handoff at the local gate or escalates to a draft on CI. Check the log
for advice actually delivered, especially after a restart. The one full review
can lead to [one focused check](#check-a-held-draft) of eligible fixes. Only an
explicit local `retry_review` requests another full round.

## Replay a past PR locally

To see what the factory makes of a change a human already fixed, without touching GitHub:

1. A bare clone of the plugin with its default branch set to the PR's base, and a working clone of that:
   ```bash
   git clone --bare ../my-plugin origin.git
   git -C origin.git update-ref refs/heads/main <PR base commit>
   git clone origin.git my-plugin
   ```
2. Save this isolated wrapper as `replay.py` next to the clones. Put the factory repository on `PYTHONPATH` and unset `GH_REPO`. Only this process treats the bare clone as GitHub. Keep publication disabled.
   ```python
   import sys
   from pathlib import Path
   import run
   from factory import nodes, publish, repo_ops

   remote = Path(__file__).resolve().with_name("origin.git")

   def refuse(*args, **kwargs):
       raise RuntimeError("Publication disabled during replay")

   publish.execute = refuse
   nodes.open_prs = nodes.branch_prs = lambda *args, **kwargs: []
   repo_ops.github_repo = lambda url: "replay/plugin" if Path(url) == remote else ""
   sys.exit(run.main())
   ```
3. Run it like CI, from Git Bash: `JAVA_HOME` set, `FACTORY_AGENT=claude:opus:medium`, `FACTORY_AGENT_RETRY=claude:opus:high`, `FACTORY_REVIEWER=codex:gpt-6.2-sol:medium`, `FACTORY_REVIEWER_SECOND=claude:opus:medium`, then `python replay.py --db replay.sqlite start --repo my-plugin --base main --target-build <build> --target-version <version> --also-fix deprecated --no-wait`.
4. It stops at `human_gate` with nothing pushed; compare `git diff origin/main...HEAD` in the worktree (`.compat-worktrees/` next to the clone) and the commit messages with the human fix.

A replay costs ~40 min of Opus usage. The local coder also loads your user-level CLAUDE.md, which CI doesn't ([gotchas](gotchas.md)).

## Replay a past PR on CI

The real hub run, with its Codex login and Codex review, for a cleanup PR (`also_fix`). A cleanup leaves nothing later runs go by: its PR from `compat-cleanup/<build>` doesn't mark the build handled, and it never pushes a `compat-checked/` tag. A compat PR's replay would (a tag on the old base, or a closed `compat/<build>` PR), so replay those [locally](#replay-a-past-pr-locally). `prepare` takes the base from the plugin repo's default branch, so the replay points that branch at the PR's base for a while. Don't rewind the default branch instead: that's two force-pushes of published history.

1. Pick a time when no hub run is running or queued and the schedule isn't due: a run for this plugin would use the old base too, and a newer dispatch replaces a queued one.
2. Push the PR's base as a branch of the plugin repo, `git push origin <PR base>:refs/heads/replay-base`, then `gh repo edit <owner>/<repo> --default-branch replay-base`. The branch needs no workflow, but the plugin repo's own CI at that commit will run on the factory's pushes ([Add a plugin repo](#add-a-plugin-repo), step 1).
3. `gh workflow run compat-factory.yml -R <owner>/<hub> -f plugin=<owner>/<repo> -f target_build=<build> -f also_fix=<the kinds the PR removed>`.
4. Once that run's `prepare` job has finished, set the default branch back. Do it also when the run failed, was cancelled or never reached `prepare`: the later jobs use the base prepare recorded.
5. After the run: close the PR (it targets `replay-base`), and delete its `compat-cleanup/<build>` branch and `replay-base`.

To replay a pause and its resume, set `FACTORY_FAKE_LIMIT` ([Paused PRs](#paused-prs)) before step 3, and once the replay's draft is open, resume with `-f plugin=<owner>/<repo>` alone; do step 4 only after the resume's `prepare`, since a resume hands over a PR whose base isn't the default branch. Two conditions, or the resume does something else against `replay-base`: no other draft in the plugin repo is labelled `compat-factory-paused` (`gh pr list -R <owner>/<repo> -l compat-factory-paused`), or the resume may pick it and hand it over; and the latest release is already handled, since a run without inputs checks that first.

An older replay with three attempts and three full reviews took 47 minutes.
Use the [current run budget](#budget-and-interpret-a-run) when scheduling a replay.

## Rerun a build, keeping its PR

A PR from `compat/<build>` in any state marks the build handled, and GitHub can't delete a PR. To check the build again, for example after a factory change, while keeping the old PR to compare with:

1. `gh label create compat-factory-ignore -R <owner>/<repo>` (once per repo), then `gh api -X POST repos/<owner>/<repo>/issues/<n>/labels -f "labels[]=compat-factory-ignore"` (`gh pr edit --add-label` needs a `read:project` scope; see [gotchas](gotchas.md)).
2. Rename its branch, which keeps the old commits under another name and closes the PR (GitHub closes a PR whose head branch is renamed; the PR keeps its description, commits and diff): `gh api -X POST repos/<owner>/<repo>/branches/compat%2F<build>/rename -f new_name=reference/compat-<build>-run1`. Don't close the PR by hand instead: detect refuses to rerun while `compat/<build>` still exists, since the run would push over it.
3. Check: `gh pr view <n> -R <owner>/<repo> --json state` says `CLOSED`, and `git ls-remote origin refs/heads/compat/<build>` prints nothing. The rename can take a moment to finish.
4. `gh workflow run compat-factory.yml -R <owner>/<hub> -f plugin=<owner>/<repo> -f target_build=<build>`, at night if you can. The nightly run targets the latest release, so it reruns the build only while that is still this one.

Only a closed, unmerged PR with the label stops counting: an open one still blocks its build, and a merged one keeps its build handled. Newer builds of the same IDE version don't wait for an open labelled PR. Once a run tags the build `compat-checked/<build>`, the tag decides and the label no longer helps.

## See what the coder and the reviewer did on CI

The run log gives each attempt's usage and tool counts, and each Codex review's usage and command count. The full sessions (what the coder read, ran and wrote, with known secrets redacted) are the hub run's `coder-transcripts-<owner>__<repo>-<attempt>-<random>` artifacts, one per plugin and run attempt, kept 7 days: `gh run download <run id> -R <owner>/<hub> -p "coder-transcripts-*"`. A Codex attempt saves complete events up to 20 MB in `attempt-<n>/codex-events.jsonl`, including discarded attempts. A Claude attempt has a folder holding `<session>.jsonl`, any subagents' transcripts (`<session>/subagents/`) and tool outputs too large for the transcript (`<session>/tool-results/`). A wrap-up after the turn limit continues the same file. An attempt whose edits were discarded (stopped, or no commit message) also leaves `edits.patch`; `git apply` it in a checkout of the branch to pick the work up, after fixing any `[REDACTED]` line. Each review leaves a folder named for the attempt it reviewed and its reviewer's role, `review-<attempt>-required` or `review-<attempt>-second` (`-2` after it for a retried call or a `retry_review`): a Codex reviewer's `codex-events.jsonl`, its `--json` events, whose `command_execution` items show every command it ran and its output; a Claude reviewer's session, as an attempt's.

## Inspect a run retrospective

Set the hub repository variable `FACTORY_SELF_EVAL` or pass `--self-eval` to a local `start`.
With one provider, `auto` uses that provider for both the run and closed PRs. With both providers it uses `codex:gpt-6.2-sol:high` with a Codex login and
`claude:opus:high` otherwise. The latter is disclosed when it shares the coder's vendor.
Use `off` to disable the evaluation or specify a model as `vendor:model:effort`.
An explicit Codex evaluator requires a Codex login. Verify-only skips evaluation.

Friction triggers a quota check and at most one evaluator call, limited to five minutes. The Claude
quota check can itself use one Haiku turn. The call is skipped once any window of the evaluator's
subscription reaches 95%, and on CI if too little job time is left for it and compute's uploads. On a
friction run the publish job waits for the retrospective, at most the step's 10 minutes; it never
blocks or fails publishing. The private compute summary shows the result, and `retro.md` and
`retro.json` (with the retrospective's `elapsed_seconds`) are kept with the transcripts.

The PR notification links to a public issue form prefilled with a title, the run's facts, the target IDE
build and timeline, and for each finding an AI-written account split into "Observed", "Suspected factory
gap" and "Proposed change" (Finding N in each box matches row N of the findings). Opening the link sends
that text to GitHub, so read it first under "Public report" in the private summary. Nothing is published until
you submit. Before you do, check the text for
anything that identifies a private plugin: code replaces secrets it knows or suspects and the plugin's and
hub's `owner/name` with `[redacted]` and puts mentions and issue references in code spans, but keeps bare
repository names and the plugin's class, package and file names and other
technical prose ([design](design.md#self-evaluation)). The IDE builds field is optional; delete it if
you'd rather not share it.
The public factory repository needs a `run-report` label for GitHub to apply it from the form.

Locally, the terminal run prints the retrospective and report link. A run at the human gate waits
for the decision. To regenerate a report for a checkpoint, use
`python run.py --db factory.sqlite retro --thread <id>`. The reports and available local transcripts
live beside the database under `factory.sqlite.retro/`. Treat them as private.

**Closed PR evaluation:** nightly and on manual dispatch (or alone with `-f evaluate_only=true -f plugin=<owner>/<repo>`),
the hub checks up to 3 unlabelled factory PRs closed in the last 14 days per plugin, whether or not there is
a new IDE build. Merged-unchanged PRs get only the `compat-factory-evaluated` label with no AI call; PRs with
human commits or comments get one comment with an explanation and a prefilled report link, then the label.
`FACTORY_SELF_EVAL=off` turns this off too.

## Check a held draft

After compute, the separate `confirm` job uses only the reviewer login and runs
no plugin code. Only eligible held drafts get a focused review. A fresh reviewer
can check claimed fixes for accepted findings of any kind and their direct duplicates once on
the exact revision. Check the job result and the publish log. Publish checks the
job's receipt independently. A failed or missing check, unresolved finding,
incomplete or truncated evidence, or ineligible claim leaves the affected
correctness or compatibility finding open. Other kinds alone do not hold the PR.
Rerunning publish cannot buy another review. Inspect the full diff before merging
because confirmation cannot detect findings omitted by compute.

## Recover after a one-way cutover

This version always uses orchestration for agent runs.
Fix failures on a newer revision. The older parser tested at `a8e732d` reads a
new pause but drops the review hold and spent budget in `limits`, even when a
pending push reached the remote.

Before cutover, inventory paused drafts and local checkpoints. Record the hub
caller revision, schedule, enabled state and configuration. Check that `FACTORY_SHA`
and all three reusable workflow references (`compat-plugin.yml`, `compat-evaluate.yml` and `exceptions.yml`)
agree on a full commit reachable from the factory default branch.

1. Stop the hub. Clear `FACTORY_HUB_ENABLED`, prevent dispatches and reruns, and
   check queued and running jobs. The gate cannot stop admitted work. Stop local
   writers too and wait for active writers to finish before reconciling writes.
2. Check each plugin repository for drafts labelled `compat-factory-paused`,
   including future resets. Check interrupted publish logs for missing labels.
   Compare live branches, PRs and tags with pending intents before retrying any
   write. For a pause, compare the branch and PR head with `head` and `pending_head`
   in the hidden block. If the pending commit landed, reconcile on that commit
   and collect interrupted answers again if needed. If the original head remains,
   don't assume the push succeeded. Stop for inspection on any mismatch or unclear
   ownership.
3. Preserve checkpoints and worktrees. Account for every pause, including legacy
   drafts without `limits`. Preserve recorded attempts, budgets and holds. If safe
   continuation cannot be established, hand the draft to a maintainer. Remove
   **only** the pause label, leaving the draft, branch and hidden block intact.
   Record outstanding review and budget information with the maintainer.
4. Fix and test the failure with orchestration enabled. Continue through Python
   only when safe. Stop for human attention if a mandatory critique or safety
   check cannot be satisfied. A correctness or compatibility fix needs fresh
   reviewer confirmation. A failed, unavailable or unresolved recheck keeps the
   PR in draft.
5. Keep the hub stopped until all pending writes and drafts are accounted for.
   Advance all four pins together to the reviewed fix. The hub owner decides whether
   to approve deployment and re-enable the hub. Verify the schedule and pins on the hub default branch
   and check that handed-over drafts remain unlabelled for pause and unchanged.
   On the first authorized run verify the revision and PR selection. Stop on a
   mismatch.

## Paused PRs

A draft labelled `compat-factory-paused` holds work an AI's usage limit stopped (its first line says which AI and until when, UTC), or work the CI job's 6 hours didn't leave time for.
- **It continues itself:** the first nightly run after the reset with no new build to check picks it up, merges a moved default branch in, and finishes it (marked ready), escalates it, or pauses it again. To continue it now, run the hub by hand with only `plugin` set (or no inputs, for every plugin).
- **To take it over:** remove the label (or close it, or mark it ready). The factory leaves it alone from then on. It also hands it over itself, with a comment and a mention, on a merge conflict, a push it didn't make, or after 7 days.
- **Don't edit the hidden `compat-factory-state` block** at the end of the body; an unreadable one hands the PR over.
- **If the first pause created a draft but failed to label it**, a retry stops because a maintainer may have removed the label. Check the publish log and PR timeline for a failed initial label request and any takeover. Compare the open draft's branch, head commit, base, title, body and hidden operation marker with the original run. Only if the failure was transient, the draft still matches and nobody took over, add `compat-factory-paused` manually and retry the original publish job. If ownership is unclear, leave it unlabelled for the maintainer.
- **To try it:** set the variable `FACTORY_FAKE_LIMIT` to `reviewer` in the hub's `factory-ai` environment (`gh variable set FACTORY_FAKE_LIMIT --env factory-ai -R <owner>/<hub> --body reviewer`), start a run that gets a model review (a cleanup with a real diff; a version-bump-only change gets none), and delete the variable once compute's factory step has started (it's read when that step starts), or every later run pauses again. `coder:2` fakes the coder's limit at attempt 2 instead, which pauses only when a review or the build asked for that attempt. `second` fakes the second reviewer's limit: it doesn't pause, the round goes on without it, and the PR says why.

## Set up the hub

Before enabling agent runs, validate provider metadata and command and write
isolation for your environment. Deployment approval is the hub owner's decision. Keep the hub
disabled while these checks are pending. A verified workflow pin alone says
nothing about live isolation. See the maintainer's [validation checklist](option-d.md#remaining-batches).

The hub is a private repository of your own with two files, a copy of [compat-factory.yml](../.github/workflows/compat-factory.yml) and a `plugins.yml`. It runs the factory for every plugin repo in its `plugins.yml`, calling this repository's workflow pinned by commit ([design](design.md#ci-setup)); the plugin repos get no workflow, secrets or tokens.

What you need first:
- **GitHub:** the plugin repos, on an account or organisation where you can install a GitHub App, and a plan on which environments with branch rules work in a private repository (step 5 checks it). The hub's Actions policy (Settings > Actions > General) must allow actions and reusable workflows from other owners: the default on a personal account, often not in an organisation. Actions minutes count against the private hub's allowance. Most nights run only `prepare` and `codex-login`, which finish within minutes. A plugin with work can take up to 6 hours of `compute`.
- **If using Claude:** a subscription that can run `claude setup-token`. The default coder on CI is `claude:opus:medium`, and `claude:opus:high` for an attempt after a failed build or verify, or a revise; each run spends that subscription's usage limits.
- **If using Codex:** a ChatGPT plan that includes Codex. OpenAI allows this login in CI only in private repositories; the hub is one, but whether that also covers reviewing a public plugin repo from it is unsettled ([design](design.md#ci-setup)).
- **The plugins:** built with Gradle and the IntelliJ Platform Gradle Plugin 2.x on JDK 21 (the `compute` job's), with `verifyPlugin` set up to check the target build ([Verify against your setup](#verify-against-your-setup)).
- **On your machine, once:** `gh`, logged in with admin rights on the hub; Python 3.11 or later with a clone of this repository installed (`pip install -e .`); the CLI for each selected provider; a browser, for creating and installing the App.

An AI coding agent in your clone of this repository can do most steps with you: the repository, the environments, the App's two secrets, `plugins.yml`, the checks and the runs. You do steps 2 and 3 in GitHub's web pages, and sign in for the logins you use in step 6. Do the steps in this order, then [Add a plugin repo](#add-a-plugin-repo), and only then step 8.

1. **A private repository** for the hub, next to your clone of this one; steps 5 and 7 also work in it. Not a fork or a copy of this whole repository: the hub needs no factory code, and a fork can't be made private. From your clone of this repository:
   ```bash
   gh repo create <owner>/<hub> --private --add-readme
   gh repo clone <owner>/<hub> ../<hub>
   mkdir -p ../<hub>/.github/workflows
   cp .github/workflows/compat-factory.yml ../<hub>/.github/workflows/
   git -C ../<hub> add .github && git -C ../<hub> commit -m "Add the hub workflow" && git -C ../<hub> push
   ```
   Set `FACTORY_SHA` and the run, evaluate and exceptions jobs’ `uses:` references to the same reviewed commit on main ([Bump pinned versions](#bump-pinned-versions)). Private, because OpenAI allows the ChatGPT login CI uses for Codex only in private repositories, and the run's artifacts (prepare's bundle, the transcripts) hold plugin source that anyone signed in could download from a public one. The workflow refuses to run in a public repository. It can't hide runs made before a change of visibility: delete the hub's workflow runs before making it anything but private.
2. **A GitHub App** (Settings > Developer settings > GitHub Apps > New). Any unique name; the Homepage URL is required but unused, so the hub's URL will do. No webhook (untick Active). Repository permissions: Contents, Pull requests and Issues read/write, Environments read/write, Metadata read; no Workflows. An App has one set of permissions for all its installations, so each job narrows its token: prepare and publish to contents, pull requests and issues on one plugin repo, codex-login to environments on the hub. "Where can this GitHub App be installed": "Only on this account" when the hub and every plugin repo belong to one account; "Any account" when a plugin repo belongs to another (an organisation's), which then needs its own installation. Generate a private key, and note the App's Client ID (it starts with `Iv`; the numeric App ID next to it isn't used).
3. **Install the App** on "Only select repositories": the hub and each plugin repo, once per account.
4. **Required environments** in the hub (Settings > Environments) are `factory-github` and `factory-ai`, each with Deployment branches and tags set to "Selected branches and tags" and only the default branch, by its exact name. [Marketplace exceptions](#marketplace-exceptions) require a separate third environment with the same branch restriction.
5. **Check the branch rule** before any secret goes in. Push a throwaway branch that adds this as `.github/workflows/canary.yml`. Both jobs must fail with "due to environment protection rules" (in the run's annotations; the jobs have no log), not with any other error. Then delete the branch. GitHub documents environments in private repositories for paid plans; on a plan where the rule doesn't hold, every branch's workflows could read the App key. If either job runs and prints its line, stop: don't add the secrets on this plan.
   ```yaml
   on: push
   jobs:
     github:
       runs-on: ubuntu-latest
       environment:
         name: factory-github
         deployment: false
       steps:
         - run: echo "the branch rule let this run in"
     ai:
       runs-on: ubuntu-latest
       environment:
         name: factory-ai
         deployment: false
       steps:
         - run: echo "the branch rule let this run in"
   ```
6. **The secrets**, each from a file, never pasted into a chat or onto a command line (`--body` puts the value in the process list and shell history):
   ```bash
   gh secret set NAME --env <environment> -R <owner>/<hub> < file        # bash
   cmd /c "gh secret set NAME --env <environment> -R <owner>/<hub> < file"   # PowerShell: it has no <
   ```
   Don't pipe a value from Windows PowerShell 5.1, which can put a byte order mark in front of it, and don't paste into `gh secret set`'s hidden prompt, which has stored a blank value ([gotchas](gotchas.md)).
   - `factory-github`: `APP_CLIENT_ID` (the Client ID), `APP_PRIVATE_KEY` (the whole `.pem` file; delete your copy once it's set) and optional `CODEX_AUTH_JSON` (uploaded by [Log Codex in for CI](#log-codex-in-for-ci)).
   - `factory-ai`: `CLAUDE_CODE_OAUTH_TOKEN` only if Claude is selected. For Claude, run `claude setup-token` (each run of it makes a new, independent token), save only the token to a file, set the secret from it, and delete the file. When configured, CI copies `CODEX_AUTH_JSON` here automatically.
7. **`plugins.yml`** in the hub's root: copy [plugins.example.yml](../plugins.example.yml), list the plugin repos as in [Add a plugin repo](#add-a-plugin-repo), one `repo: owner/name` each (they run in that order), and commit and push it to the default branch, where the hub reads it.
8. **Turn it on** only after deployment approval and the first plugin's checks ([Add a plugin repo](#add-a-plugin-repo), steps 1-4): `gh variable set FACTORY_HUB_ENABLED -R <owner>/<hub> --body true`. The variable gates every run, manual ones too, and is read when a run's first job starts: until then, set it for a dispatch and delete it once that run's `plugins` job has started. The schedule is 22:17 UTC daily (the `cron` in [compat-factory.yml](../.github/workflows/compat-factory.yml)); pick a time that is night where you are, so runs don't use the coder's subscription limits during your day. GitHub has started scheduled runs up to 8 hours late, runs only the default branch's copy of the workflow, and reports a failed scheduled run to whoever last changed the `cron`.

For Codex only, configure both primary roles as Codex, set the second to `none` and skip Claude setup. With only a Claude login and default settings, leave `CODEX_AUTH_JSON` unset in `factory-github`. An unset secret or a blank value stored through the hidden prompt produces the same notice in the `codex-login` log, `CODEX_AUTH_JSON is not set: the reviewer defaults to Claude`. The coder and reviewer use separate Claude sessions on the same subscription, there is no second reviewer, and a PR with a completed same-vendor review says `reviewer: same vendor as the coder`. To choose the reviewers explicitly, set `FACTORY_REVIEWER`, `FACTORY_REVIEWER_FALLBACK` or `FACTORY_REVIEWER_SECOND` (`none` turns the second off) in the hub's Actions repository variables. A Codex reviewer requires the Codex login.

## Add a plugin repo

1. Check the plugin repo's own CI first, before any run of the factory pushes to it. The factory's branch pushes, `compat-checked/` tags, PRs, labels and comments start the repo's workflows, and those on the factory's branches run the agent-edited build. Such workflows (on `push`, `pull_request` or `create`) must use no secret outside an environment only the default branch may use, and get a read-only `GITHUB_TOKEN`: check the repository's default (Settings > Actions > General > Workflow permissions) and each workflow's and job's own `permissions:`, which override it. Workflows on `pull_request_target`, `workflow_run`, `issue_comment` or `issues` run on the default branch, so they pass that environment's rule: none may check out or run the factory's branch. The same goes for a CI service or GitHub App installed on the repo that builds pushed branches with credentials of its own.
2. Install the hub's App on it (the App's page > Install App > the account > add the repository).
   For both checks, configure [Marketplace exceptions](#marketplace-exceptions) and add one
   entry with `repo` and nested `exceptions.marketplace_id` to `plugins.yml` on the hub's default
   branch. For compatibility only, use just `repo`. Neither requires a plugin source change.
   Once the hub is on, the next scheduled run includes it.
3. Check the plugin's Gradle setup against [Verify against your setup](#verify-against-your-setup), then a verify-only run, and a full one only after verification passes, isolation is validated and deployment is approved. Until the hub is on (Set up the hub, step 8), each dispatch needs `FACTORY_HUB_ENABLED` set first, and deleted once its `plugins` job has started (`gh variable delete FACTORY_HUB_ENABLED -R <owner>/<hub>`); without it, the run skips everything.
   ```bash
   gh workflow run compat-factory.yml -R <owner>/<hub> -f plugin=<owner>/<repo> -f verify_only=true
   gh run view <id> -R <owner>/<hub> --log-failed
   # Only after verification, isolation checks and deployment approval:
   gh workflow run compat-factory.yml -R <owner>/<hub> -f plugin=<owner>/<repo>
   ```
   Look for `status=verified` in the verify-only run's compute job: prepare skips a build that already has its tag or a PR from its branch, and then compute doesn't run. A verify-only run exits 1 (`status=verify_problems`) on a failed build, a blocking verifier problem or no report for the target; it pushes nothing. A clean full run's compute ends with `status=publish_pending`, and its publish job with `status=already_compatible`, after pushing tag `compat-checked/<build>`.
4. Once per plugin, also run `./gradlew verifyPluginProjectConfiguration`: it warns about setup the factory doesn't check, such as a since-build below the platform the plugin compiles against.
5. Who gets notified: each new PR, pause and hand-over gets a comment from the App that mentions the plugin repo's owner. An organisation's name pings nobody, so watch an organisation's repo instead.
6. Optional: remove deprecated (or other) API usages with a manual cleanup run. It needs no new IDE build, opens a PR from `compat-cleanup/<build>`, and exits 1 (`goal_not_met`) if the agent removed nothing. `also_fix` takes any combination of the non-blocking kinds, separated by spaces or commas, or `all`:
   ```bash
   gh workflow run compat-factory.yml -R <owner>/<hub> -f plugin=<owner>/<repo> -f also_fix=deprecated
   gh workflow run compat-factory.yml -R <owner>/<hub> -f plugin=<owner>/<repo> -f also_fix="deprecated override-only"
   ```

### Log Codex in for CI

For any Codex role, the hub gets its own login, shared by all its plugins. Never copy your own `~/.codex/auth.json`: every refresh spends the refresh token, so two copies log each other out. Run this at setup if you use Codex, and again when a run fails with "Codex didn't refresh its login" or "Couldn't save the refreshed Codex login".

Linux or macOS (bash):

```bash
export CODEX_HOME="$HOME/codex-ci-hub"
mkdir -p "$CODEX_HOME" && chmod 700 "$CODEX_HOME"
echo 'cli_auth_credentials_store = "file"' > "$CODEX_HOME/config.toml"
codex login &&
  python -m factory.codex_login upload "$CODEX_HOME/auth.json" <owner>/<hub> &&
  rm -rf "$CODEX_HOME" || echo "Failed; the login, if any, is still in $CODEX_HOME"
unset CODEX_HOME
```

Windows (PowerShell):

```powershell
$env:CODEX_HOME = "$HOME\codex-ci-hub"
New-Item -ItemType Directory -Force $env:CODEX_HOME
Set-Content "$env:CODEX_HOME\config.toml" 'cli_auth_credentials_store = "file"'
codex login
if ($LASTEXITCODE -eq 0) {
  python -m factory.codex_login upload "$env:CODEX_HOME\auth.json" <owner>/<hub>
  # $?, not $LASTEXITCODE: a python that isn't found leaves codex login's 0 there.
  if ($?) { Remove-Item -Recurse $env:CODEX_HOME } else { Write-Error "Upload failed; the login is still in $env:CODEX_HOME" }
}
Remove-Item Env:\CODEX_HOME
```

Run them in the factory checkout, with its venv active. `upload` checks the login and writes it to `factory-github` (`--env` picks another environment) as one line of JSON; the next run copies it to `factory-ai`. One line, because GitHub masks a multi-line secret line by line, so codex's indented file would turn every `{` and `}` in the job's log into `***`. Don't pipe the file to `gh secret set` from Windows PowerShell 5.1, which puts a byte order mark in front of it. If `codex login` fails, stop there. Delete the folder only after a successful upload, as the `if` line does: the login now belongs to CI, and a local `codex` run on it would spend CI's refresh token. Don't `codex logout` it either, because logout revokes the token on OpenAI's side.

## Bump pinned versions

CI runs only pinned code ([design](design.md#ci-setup)).
- **The factory, in a hub:** copy `compat-factory.yml` from this repository's main into the hub again, keeping your own `cron` if you changed it. Check `FACTORY_SHA` and all three `uses:` references (`compat-plugin.yml`, `compat-evaluate.yml` and `exceptions.yml`) against the same full commit. Review inputs, secrets and action pins too. The plugins job refuses a `FACTORY_SHA` that isn't on this repository's default branch or a `uses:` pin that differs from it.
- **Actions:** merge Dependabot's PRs; each keeps the SHA and its version comment together.
- **Agent CLIs:** edit the exact version in `.github/cli/claude/package.json` or `.github/cli/codex/package.json`. In that directory with no existing `node_modules`, run `npm install --package-lock-only --ignore-scripts` and review the lock, including the Linux x64 binary. Run `npm ci` with lifecycle scripts enabled, then `node_modules/.bin/claude --version` or `node_modules/.bin/codex --version`. Check the coder, reviewer and evaluator flags and test fresh and resumed structured turns in [sessions.py](../factory/orchestration/sessions.py).
- **Python packages:** after changing `pyproject.toml`'s dependencies, or to take updates, regenerate the locks and run the tests against them on Linux with Python 3.12 in a fresh venv.

```bash
echo setuptools | uv pip compile pyproject.toml - --generate-hashes --no-header --python-version 3.12 \
  --python-platform x86_64-unknown-linux-gnu --only-binary :all: --upgrade -o requirements.lock
echo pytest | uv pip compile - --generate-hashes --no-header --python-version 3.12 \
  --python-platform x86_64-unknown-linux-gnu --only-binary :all: --upgrade -o requirements-dev.lock
pip install --require-hashes --only-binary :all: -r requirements.lock -r requirements-dev.lock
pip install --no-deps --no-build-isolation .
pytest -q
```

## Deploy options

- **GitHub Actions** (when enabled). `prepare` decides whether there is work for `compute`. When selected, `codex-login` follows `roles` independently of `prepare` and restores, refreshes when due, and copies a configured login before compute. By default the fixer starts at `claude:opus:medium` and runs `claude:opus:high` after a failed build or verify, or a revise (`FACTORY_AGENT_RETRY`, [design](design.md#coder-attempts)). With a Codex login, the required reviewer defaults to `codex:gpt-6.2-sol:medium` (fallback `codex:gpt-6-luna:high`) and the second to `claude:opus:medium`. With an empty or unset login the required one defaults to `claude:opus:high` (fallback `claude:sonnet:high`) and there is no second. With `--auto-gate`, the PR opens ready for review, or as a draft saying why when a correctness or compatibility concern [remains unresolved](#check-a-held-draft); merging is the human gate. A terminal escalation opens a draft. A coordinator escalation can instead fall back to Python and still produce a ready PR. Pushes and PRs use the App's token so their events start the plugin repo's workflows. ([design](design.md#ci-setup), [setup](#set-up-the-hub))

## Verify against your setup

These parts are deliberately thin:

1. **Verifier report layout:** `build/reports/pluginVerifier/<ide>/plugins/<id>/<version>/<category>.txt`, checked against verifier-cli 1.411. A new category goes into `REPORT_KINDS`.
2. **Which IDEs `verifyPlugin` checks.** A report for the target build or a newer build on
   the same branch is required. Missing coverage escalates as unverified. Resolving no IDE
   stops the run with `status=setup_error`. Check the oldest supported branch too.
   The factory sets `ORG_GRADLE_PROJECT_compatFactoryTargetIde` to the release version
   (including a fourth component when present) or EAP build number. The agent's Gradle runs
   and `--verify-cmd` inherit it too. Builds already using `compatFactoryTargetIde` keep their setup.

   For the default IDEA command, the factory recognizes explicit lists such as
   `pluginVerification { ides { create(IntelliJPlatformType.IntellijIdeaUltimate, "2025.2") } }`
   under `intellijPlatform` in the root `build.gradle.kts`. Fully qualified IDEA types and
   provider-based versions also work. A temporary Gradle init script adds the target for that run
   without editing the list. Check the reports for the target and the existing IDEs. Custom
   commands, other products and unrecognized layouts get no script. For those, check that
   the configured verifier already covers the target.
3. **Product code:** default `IIU`; e.g. `CL` for CLion, locally with `--product CL`. The hub always uses `IIU`: it has no setting for another product.
4. **Compatibility bounds.** The factory recognizes template properties (`pluginSinceBuild`,
   `pluginUntilBuild`, `platformVersion`). In the root `build.gradle.kts`, it supports a single
   direct `untilBuild = "263.*"` or `untilBuild.set("263.*")` on its own line inside
   `intellijPlatform { pluginConfiguration { ideaVersion { ... } } }`. Unsupported finite
   literals, ambiguous setters and chained expressions fail closed. The factory leaves
   dynamic properties and open-ended ranges alone. A numeric bound nested in a provider
   requires manual investigation. When the target exceeds the finite
   range, check the proposed `NNN.*` upper bound and verification results before merging.
   An unverified increase goes to a `[needs human]` draft. Verify the exact commit before
   marking it ready.
5. **Agent CLI flags:** CI pins Codex CLI `0.166.0` and Claude Code `2.1.337`. Check `reviewer_command` and `claude_reviewer_command` for full review and the session adapters for coordination and focused checks.
