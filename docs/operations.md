# Operations

## Run locally

```bash
pip install -e ".[dev]"
claude /login && codex login    # once; both run on your subscription
cp .env.example .env            # FACTORY_AGENT, FACTORY_REVIEWER, ...
export $(grep -v '^#' .env | xargs)

python run.py start --repo ../my-plugin --base main --verify-only   # check only: no agent, no PR
python run.py start --repo ../my-plugin --base main                 # full run; asks you at the gate
python run.py start --repo ../my-plugin --base main --no-wait       # pause at the gate and exit
python run.py start --repo ../my-plugin --base main --channel eap   # track EAP builds instead
python run.py start --repo ../my-plugin --base main --verify-cmd "./gradlew verifyPlugin"
python run.py start --repo ../my-plugin --base main --also-fix deprecated   # cleanup PR from compat-cleanup/<build>
python run.py resume --thread compat-1a2b3c4d --action revise --note "use the new ProjectActivity API"
python run.py resume --thread compat-1a2b3c4d --action retry_review   # the reviewer failed; try it again
pytest
```

- **JDK:** Gradle needs one. If `java` isn't on `PATH`, set `JAVA_HOME` first; otherwise the run stops with `status=setup_error` (exit 2).
- **Don't set `ANTHROPIC_API_KEY`:** `claude -p` then bills the API instead of the subscription.
- **Side effects of a full run:** approving at the gate opens a PR, and running out of fix attempts pushes a draft "[needs human]" PR without asking; local escalation doesn't go through the gate yet. Locally a clean build pushes nothing.
- **Usage limits:** before each coder attempt and review the factory reads that CLI's quota (one Haiku turn for claude, none for codex) and logs it. At `FACTORY_QUOTA_THRESHOLD` percent (default 75) the coder uses `FACTORY_AGENT_FALLBACK` if set. Each review runs once, on `FACTORY_REVIEWER`; on `FACTORY_REVIEWER_DEEP`, if set, when the coder left a `deep-review:` question and the limits have room; on `FACTORY_REVIEWER_FALLBACK`, if set, at 95% of a window (thresholds: [design](design.md#an-unavailable-ai-never-loses-the-work)). The log line before each review names the model and why. If the reviewer fails, the run stops at the gate with the reason; if the coder hits its limit, no more attempts run (`status=agent_unavailable`, exit 1, when there is nothing to ship). Pausing at a limit ([Paused PRs](#paused-prs)) needs `--auto-gate`.
- **Platform sources:** before an agent runs, the factory downloads the IntelliJ IDEA sources jar for the target and for the oldest supported branch. Each is ~190 MB, unpacked read-only to ~340 MB under `FACTORY_PLATFORM_SOURCES` (default `~/.cache/compat-factory/platform-sources`) and reused after that; delete a folder there to drop it. `FACTORY_PLATFORM_SOURCES=none` turns this off. A build JetBrains doesn't publish sources for (EAP builds, other IDEs' build numbers) falls back to the IDE version, and otherwise the run goes on without sources, noted in the factory log.
- **Stopping a run on Windows:** stopping the parent shell leaves `python run.py` and a running `claude -p` agent alive; find them by command line and stop them by process ID.
- Worktrees go to `<plugin repo>/../.compat-worktrees/<repo>-<build>` (cleanup runs: `<repo>-cleanup-<build>`), recreated on every new run. `start --thread` takes only a new thread ID; continue an existing one with `resume`.
- **A split run** ([design](design.md#agent-code-runs-without-publish-rights)): `run.py prepare --repo ../my-plugin --target-build <build> --out prep/` does the GitHub part (without `--base` it asks GitHub for the default branch) and publishes a hand-over itself. Then `run.py start --from-prep prep/ --repo <new dir>/my-plugin --auto-gate --intent w.json` continues offline in a repository rebuilt from `prep/work.bundle`, and writes `w.json.bundle` next to the intent when the write pushes a commit. `run.py publish --intent w.json --prep prep/ --bundle w.json.bundle --repo <another new dir>/my-plugin` (a new directory each attempt) does the write as the record allows it (exit 2, `status=publish_refused`, when it doesn't fit); plain `publish --intent w.json` would also work from the run's repository, unchecked. The new directory and the worktree next to it (`<new dir>/.compat-worktrees/my-plugin-<build>`) must not exist or must be empty.
- `langgraph dev` opens the same graph in LangGraph Studio, where you can step through nodes and resume the interrupt.

## Replay a past PR locally

To see what the factory makes of a change a human already fixed, without touching GitHub:

1. A bare clone of the plugin with its default branch set to the PR's base, and a working clone of that:
   ```bash
   git clone --bare ../my-plugin origin.git
   git -C origin.git update-ref refs/heads/main <PR base commit>
   git clone origin.git my-plugin
   ```
2. A wrapper next to them that stubs GitHub and calls the runner: `nodes.open_prs` and `nodes.branch_prs` return `[]`, `publish.execute` raises (every push and PR call goes through it), then `sys.exit(run.main())` (put the factory repo on `sys.path` first).
3. Run it like CI, from Git Bash: `JAVA_HOME` set, `FACTORY_AGENT=claude:opus:high`, `FACTORY_REVIEWER=codex:gpt-6.2-sol:high`, `FACTORY_REVIEWER_DEEP=codex:gpt-6.2-astra:medium`, then `python replay.py --db replay.sqlite start --repo my-plugin --base main --target-build <build> --target-version <version> --also-fix deprecated --no-wait`.
4. It stops at `human_gate` with nothing pushed; compare `git diff origin/main...HEAD` in the worktree (`.compat-worktrees/` next to the clone) and the commit messages with the human fix.

A replay costs ~40 min of Opus usage. The local coder also loads your user-level CLAUDE.md, which CI doesn't ([gotchas](gotchas.md)).

## Replay a past PR on CI

The real workflow on the plugin repo, with its own secrets, Codex login and Codex review. Don't rewind the default branch instead: that's two force-pushes of published history.

1. A branch at the PR's base with the current workflow, pushed: `git worktree add ../<repo>-replay-base <PR base> -b replay-base`, then in it `git checkout <default branch> -- .github/workflows/compat-factory.yml`, commit and push.
2. Add `replay-base` to the `compat-factory` environment's deployment branches (Settings > Environments), then `gh repo edit <owner>/<repo> --default-branch replay-base`: detect takes the base from the default branch.
3. `gh workflow run compat-factory.yml -R <owner>/<repo> --ref replay-base -f also_fix=deprecated -f target_build=<build>`.
4. Once the compat job's "Anything to do?" step has finished, set the default branch back. The base is in `FACTORY_ARGS` by then and the factory passes it explicitly; the nightly schedule then stays on the real default branch.
5. After the run: remove the environment rule, close the PR (it targets `replay-base`), delete the `compat-cleanup/<build>` and `replay-base` branches, and remove the local worktree.

A replay with 3 attempts and 3 Codex reviews took 47 min of Claude and ChatGPT usage; run it at night when you can.

## Rerun a build, keeping its PR

A PR from `compat/<build>` in any state marks the build handled, and GitHub can't delete a PR. To check the build again, for example after a factory change, while keeping the old PR to compare with:

1. `gh label create compat-factory-ignore -R <owner>/<repo>` (once per repo), then `gh api -X POST repos/<owner>/<repo>/issues/<n>/labels -f "labels[]=compat-factory-ignore"` (`gh pr edit --add-label` needs a `read:project` scope; see [gotchas](gotchas.md)).
2. Rename its branch, which keeps the old commits under another name and closes the PR (GitHub closes a PR whose head branch is renamed; the PR keeps its description, commits and diff): `gh api -X POST repos/<owner>/<repo>/branches/compat%2F<build>/rename -f new_name=reference/compat-<build>-run1`. Don't close the PR by hand instead: detect refuses to rerun while `compat/<build>` still exists, since the run would push over it.
3. Check: `gh pr view <n> -R <owner>/<repo> --json state` says `CLOSED`, and `git ls-remote origin refs/heads/compat/<build>` prints nothing. The rename can take a moment to finish.
4. `gh workflow run compat-factory.yml -R <owner>/<repo> -f target_build=<build>`, at night if you can. The nightly run targets the latest release, so it reruns the build only while that is still this one.

Only a closed, unmerged PR with the label stops counting: an open one still blocks its build, and a merged one keeps its build handled. Newer builds of the same IDE version don't wait for an open labelled PR. Once a run tags the build `compat-checked/<build>`, the tag decides and the label no longer helps.

## See what the coder and the reviewer did on CI

The run log gives each attempt's usage and tool counts, and each Codex review's usage and command count. The full sessions (what the coder read, ran and wrote, with known secrets redacted) are the run's `coder-transcripts` artifact, kept 7 days: `gh run download <run id> -R <owner>/<repo> -n coder-transcripts`. There is one folder per attempt, holding `<session>.jsonl`, any subagents' transcripts (`<session>/subagents/`) and tool outputs too large for the transcript (`<session>/tool-results/`). A wrap-up after the turn limit continues the same file. An attempt whose edits were discarded (stopped, or no commit message) also leaves `edits.patch`; `git apply` it in a checkout of the branch to pick the work up, after fixing any `[REDACTED]` line. Each Codex review leaves `review-<attempt>/codex-events.jsonl` there (`review-<attempt>-2` for a retry): its `--json` events, whose `command_execution` items show every command it ran and its output.

## Paused PRs

A draft labelled `compat-factory-paused` holds work an AI's usage limit stopped (its first line says which AI and until when, UTC), or work the CI job's 6 hours didn't leave time for.
- **It continues itself:** the first nightly run after the reset with no new build to check picks it up, merges a moved default branch in, and finishes it (marked ready), escalates it, or pauses it again. To continue it now, run the workflow by hand with no inputs.
- **To take it over:** remove the label (or close it, or mark it ready). The factory leaves it alone from then on. It also hands it over itself, with a comment and a mention, on a merge conflict, a push it didn't make, or after 7 days.
- **Don't edit the hidden `compat-factory-state` block** at the end of the body; an unreadable one hands the PR over.
- **To try it:** set the repository variable `FACTORY_FAKE_LIMIT` to `reviewer`, start a run that gets a model review (a cleanup with a real diff; a version-bump-only change gets none), and delete the variable before the next run, or it pauses again. `coder:2` fakes the coder's limit at attempt 2 instead, which pauses only when a review or the build asked for that attempt. The first CI pause also checks that the PAT can create the label and mark a PR ready.

## Set up a plugin repo

1. Copy [templates/compat-factory.yml](../templates/compat-factory.yml) to `.github/workflows/` in the plugin repo. Copies don't update themselves: when the template changes, update each copy. If your factory isn't `ArtsiomCh/jetbrains-plugin-compat-factory`, edit the `repository:` line of the factory checkout in your copy (not a variable: see the comment there). Each new PR gets a comment from github-actions[bot] mentioning the repo owner; in an organization repo, put a person's login in the "Notify the maintainer" step.
2. Create the environment: repo Settings > Environments > New environment `compat-factory`. Under Deployment branches and tags, pick "Selected branches and tags" and add only the default branch. The job uses `deployment: false`, so runs don't show up under Deployments.
3. Add the secrets to that environment, not to the repo (`gh secret set NAME --env compat-factory -R <owner>/<repo>` asks for the value):
   - `CLAUDE_CODE_OAUTH_TOKEN`: from `claude setup-token`. Each run of it makes a new, independent token.
   - `FACTORY_GH_TOKEN`: a fine-grained PAT with Contents and Pull requests read/write on this plugin repo only. A fine-grained PAT has one set of permissions for all the repos it covers, so one that also covers the factory or another plugin lets a run push there.
   - `FACTORY_READ_TOKEN`: a fine-grained PAT with only Contents read on plugin-compat-factory, while the factory is private; one token can serve every plugin repo. A public factory needs none.
   - `CODEX_AUTH_JSON`: CI's own Codex login ([below](#log-codex-in-for-ci)).
   - `CODEX_SECRET_WRITER_TOKEN`: a fine-grained PAT with only Environments read/write on the plugin repo. The workflow writes the refreshed Codex login back with it; before that, it writes a `CODEX_SAVE_PROBE` secret to check the PAT still works.
   - Personal accounts have no account-wide Actions secrets, so each repo needs its own copies. Delete any repository secrets with these names after the move.
4. First run in verify-only mode, then a full run:
   ```bash
   gh workflow run compat-factory.yml -R <owner>/<repo> -f verify_only=true
   gh workflow run compat-factory.yml -R <owner>/<repo>
   gh run view <id> -R <owner>/<repo> --log-failed
   ```
   A verify-only run exits 1 (`status=verify_problems`) on a failed build, a blocking verifier problem or no report for the target. A clean full run's factory step ends with `status=publish_pending`, and its `Publish` step with `status=already_compatible`, after pushing tag `compat-checked/<build>`.
   Once per plugin, also run `./gradlew verifyPluginProjectConfiguration`: it warns about setup the factory doesn't check, such as a since-build below the platform the plugin compiles against.
5. Check the plugin repo's own CI. The factory's branch pushes, `compat-checked/` tags, PRs, labels and comments start the repo's workflows, and those on the factory's branches run the agent-edited build. Such workflows (on `push`, `pull_request` or `create`) must use no secret outside an environment only the default branch may use, and get a read-only `GITHUB_TOKEN`: check the repository's default (Settings > Actions > General > Workflow permissions) and each workflow's and job's own `permissions:`, which override it. Workflows on `pull_request_target`, `workflow_run`, `issue_comment` or `issues` run on the default branch, so they pass that environment's rule: none may check out or run the factory's branch. The same goes for a CI service or GitHub App installed on the repo that builds pushed branches with credentials of its own.
6. Optional: remove deprecated (or other) API usages with a manual cleanup run. It needs no new IDE build, opens a PR from `compat-cleanup/<build>`, and exits 1 (`goal_not_met`) if the agent removed nothing. `also_fix` takes any combination of the non-blocking kinds, separated by spaces or commas, or `all`:
   ```bash
   gh workflow run compat-factory.yml -R <owner>/<repo> -f also_fix=deprecated
   gh workflow run compat-factory.yml -R <owner>/<repo> -f also_fix="deprecated override-only"
   ```

The template's schedule is 22:17 UTC daily; pick a time that is night where you are, so runs don't use the coder's subscription limits during your day. GitHub has started scheduled runs up to 8 hours late, and they use only the default branch's copy of the workflow.

### Log Codex in for CI

Each plugin repo gets its own login. Never copy your own `~/.codex/auth.json`: every refresh spends the refresh token, so two copies log each other out. Needed at setup, and again when a run fails with "Codex didn't refresh its login" or "Couldn't save the refreshed Codex login".

Linux or macOS (bash):

```bash
export CODEX_HOME="$HOME/codex-ci-<repo>"
mkdir -p "$CODEX_HOME" && chmod 700 "$CODEX_HOME"
echo 'cli_auth_credentials_store = "file"' > "$CODEX_HOME/config.toml"
codex login &&
  python -m factory.codex_login upload "$CODEX_HOME/auth.json" <owner>/<repo> &&
  rm -rf "$CODEX_HOME" || echo "Failed; the login, if any, is still in $CODEX_HOME"
unset CODEX_HOME
```

Windows (PowerShell):

```powershell
$env:CODEX_HOME = "$HOME\codex-ci-<repo>"
New-Item -ItemType Directory -Force $env:CODEX_HOME
Set-Content "$env:CODEX_HOME\config.toml" 'cli_auth_credentials_store = "file"'
codex login
if ($LASTEXITCODE -eq 0) {
  python -m factory.codex_login upload "$env:CODEX_HOME\auth.json" <owner>/<repo>
  # $?, not $LASTEXITCODE: a python that isn't found leaves codex login's 0 there.
  if ($?) { Remove-Item -Recurse $env:CODEX_HOME } else { Write-Error "Upload failed; the login is still in $env:CODEX_HOME" }
}
Remove-Item Env:\CODEX_HOME
```

Run them in the factory checkout, with its venv active. `upload` checks the login and writes it as one line of JSON: GitHub masks a multi-line secret line by line, so codex's indented file would turn every `{` and `}` in the job's log into `***`. Don't pipe the file to `gh secret set` from Windows PowerShell 5.1, which puts a byte order mark in front of it. If `codex login` fails, stop there. Delete the folder only after a successful upload, as the `if` line does: the login now belongs to CI, and a local `codex` run on it would spend CI's refresh token. Don't `codex logout` it either, because logout revokes the token on OpenAI's side. Repo private only (OpenAI's rule).

## Deploy options

- **GitHub Actions** (in use). A `run.py detect` step decides first whether there is a build to check, and the factory run checks the build it found; freeing disk, Java and the factory run only then, so a day with nothing new takes ~30 s instead of ~2 min. The Claude login check still runs daily, so a blank secret shows up the next day. `--auto-gate`: no interactive pause, the PR is opened ready for review, and merging it is the human gate (escalations are drafts). The fixer is `claude:opus:high` and the reviewer `codex:gpt-6.2-sol:high` (`codex:gpt-6.2-astra:medium` for a coder's `deep-review:` question, `codex:gpt-6-luna:high` near a limit), on CI's own Codex login, which a separate `codex-login` job restores daily, refreshes when due and saves back before the factory job starts ([design](design.md#ci-setup)). Pushes and PRs use the PAT, because events made with `GITHUB_TOKEN` don't trigger other workflows.
- **LangSmith Deployment.** `langgraph deploy`; start runs with `repo_url` instead of `repo_path`, and resume the interrupt in Studio or through `langgraph-sdk`. The image needs a JDK, `gh` and the agent CLIs (`dockerfile_lines` in `langgraph.json`), logged in; Gradle builds are heavy for a shared runtime.
- **AWS Bedrock AgentCore Runtime.** Each session gets its own isolated environment. Wrap `graph` in a `BedrockAgentCoreApp` entrypoint and pass a Postgres or DynamoDB checkpointer for the gate.

## Verify against your setup

These parts are deliberately thin:

1. **Verifier report layout:** `build/reports/pluginVerifier/<ide>/plugins/<id>/<version>/<category>.txt`, checked against verifier-cli 1.411. A new category goes into `REPORT_KINDS`.
2. **Which IDEs `verifyPlugin` checks:** the target build (or a newer one of its version) must be in `pluginVerification { ides { ... } }`, or the run escalates as unverified; when it resolves no IDE at all, the run stops with `status=setup_error`. Include the since-build's branch too, so problems on the oldest supported IDE show up. IntelliJ Platform Gradle Plugin 2.4.0, which has no unified IDEA type, verifies 2026.3 as `IntellijIdeaUltimate`.
   The factory sets the Gradle property `compatFactoryTargetIde` (environment variable `ORG_GRADLE_PROJECT_compatFactoryTargetIde`, so the agent's own Gradle runs and `--verify-cmd` get it too) to the target: a release's version (`2026.3.0.1`, looked up in the releases feed when a run gets only `--target-build`), an EAP's build number. Verify `providers.gradleProperty("compatFactoryTargetIde")`, with a fallback for builds outside the factory. Plugin 2.4.0 has no `ide` overload taking a plain type with a Provider version, so wrap the type too: `ide(provider { IntelliJPlatformType.IntellijIdeaUltimate }, providers.gradleProperty("compatFactoryTargetIde").orElse(fallback))`. A fixed pin falls behind new builds, and a newest-release lookup in Gradle (`ProductReleasesValueSource`) drops a version's fourth part: 2026.3.0.1 becomes 2026.3, which resolves 263.7307.200.
3. **Product code:** default `IIU`; e.g. `CL` for CLion.
4. **gradle.properties keys:** IntelliJ Platform Plugin Template names (`pluginSinceBuild`, `pluginUntilBuild`, `platformVersion`). An empty `pluginUntilBuild` is open-ended and left alone.
5. **Agent CLI flags:** override the coder with `FACTORY_AGENT_CMD`; the reviewers' flags are in `reviewer_command` (codex-cli 0.166) and `claude_reviewer_command` (claude 2.1.329).
