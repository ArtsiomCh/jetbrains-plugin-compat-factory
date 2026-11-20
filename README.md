# plugin-compat-factory

A small LangGraph "software factory" that keeps a JetBrains plugin compatible with each new IDE release.
When a new build ships, it widens `pluginUntilBuild`, builds, runs tests and the Plugin Verifier,
has a coding agent fix whatever broke, reviews the change independently, waits for your approval,
and then opens a PR.

```mermaid
flowchart LR
    S([new IDE build]) --> D[detect_target]
    D -->|build checked, PR exists or pending| X([done])
    D --> W[prepare_worktree] --> B[bump_versions] --> V[verify<br/>build · test · verifyPlugin]
    V -->|clean| R[review<br/>guards + other model]
    V -->|clean, nothing committed| N[no_changes<br/>CI: push compat-checked tag]
    V -->|target build not verified| E
    V -->|problems, attempts left| F[fix<br/>coding agent]
    V -->|out of attempts| E[escalate<br/>draft PR]
    F --> V
    R -->|concerns, attempts left| F
    R --> H{{human_gate<br/>interrupt}}
    H -->|approve| P[open_pr]
    H -->|revise + note| F
    H -->|reject| X
    P -->|--codex-review-wait| C[wait_codex_review<br/>Codex GitHub review]
    C -->|inline comments| A[address_codex_review<br/>agent judges + fixes]
    A -->|changes| V
    A --> Y[reply_codex_review<br/>push or drop, reply per comment]
```

After `address_codex_review`, verify and review run again on the Codex fixes and end in `reply_codex_review` instead of opening a PR.

## Design choices

| Concern | How |
|---|---|
| Deterministic work stays deterministic | Version bump, verifier parsing and guards are plain Python (`repo_ops.py`), with no LLM involved |
| Agents are wrapped, not rebuilt | `fix` shells out to Claude Code (`claude -p`) or Codex (`codex exec`) in an isolated git worktree |
| Subscriptions, not API keys | Both the coder and the reviewer are CLIs (`claude`, `codex`) running on their own login |
| The generator doesn't grade itself | `review` runs a fresh read-only session (`codex exec`, or `claude -p` with only Read/Glob/Grep) with a JSON output schema, plus hard guards the agent can't argue with: no since-build change anywhere, no `failureLevel` change, no `.github/` or agent-config (`CLAUDE.md`, `AGENTS.md`, `.claude/`, `.codex/`) edits, no deleted, moved-out, disabled or removed tests. They are line heuristics over the diff (`guard_checks`), so they catch the obvious cases and the reviewer covers the rest. CI uses Claude for both, so Codex's GitHub PR review is the cross-vendor check |
| Second opinion is checked, not obeyed | Each Codex PR comment is judged by the agent against the code; only confirmed issues are fixed, the fixes must pass verify and review again or they are dropped, and every comment gets a reply saying which |
| Bounded loops | `max_fix_attempts` (default 3) for both build failures and review concerns, then escalate as a draft PR. One Codex review round per PR |
| Human in the loop | `human_gate` calls `interrupt()`. The run is checkpointed and can be resumed hours later |
| Every new build is checked | Targets are exact builds (`compat/263.7307.200`), not IDE versions: bugfix and EAP builds can break APIs too. A build is skipped if tag `compat-checked/<build>` exists, or a PR from its branch exists in any state (merged, closed or open), so a daily cron is safe after a merge deletes the branch. While any compat PR for the same IDE version is open, newer builds wait. When a build needs no change (e.g. open-ended `pluginUntilBuild`), CI pushes the tag at the base commit as the "already checked" marker |
| Verification must cover the target | A clean verify counts only if the verifier wrote a report for the target build or a newer one of the same version. Otherwise the run escalates instead of shipping or tagging an unchecked build |
| Agent code runs without publish rights | The agents and Gradle get an environment without the GitHub token (`untrusted_env`); CI checkouts don't persist credentials, and pushes go through `gh auth setup-git`. The Claude reviewer runs with `--safe-mode`, so hooks or CLAUDE.md written by the coder don't load |
| Auditable | Every node appends to `history`, which goes into the PR body |

## Files

```
factory/state.py      graph state (TypedDict, append-only history)
factory/repo_ops.py   gradle.properties bump, verifier report parsing, guard checks, git helpers
factory/routes.py     edge routing as pure functions
factory/agents.py     coding-agent CLI wrapper, fix prompts, Claude/Codex reviewer (structured output)
factory/codex_pr_review.py  read Codex's GitHub review of the PR, reply to its comments
factory/jetbrains.py  latest IDE build from data.services.jetbrains.com
factory/nodes.py      graph nodes
factory/graph.py      wiring; exports `graph` for LangSmith Deployment
run.py                local runner with SQLite checkpoints, interactive gate, resume
langgraph.json        `langgraph dev` / `langgraph deploy` config (adds JDK, gh, Claude Code to the image)
templates/compat-factory.yml   daily trigger; copy to .github/workflows/ in each plugin repo
                      (kept out of this repo's .github/ so it doesn't run here)
tests/                unit tests for the deterministic parts and the routing
```

## Run locally

```bash
pip install -e ".[dev]"
claude /login && codex login    # once; both run on your subscription
cp .env.example .env            # GH_TOKEN, FACTORY_REVIEWER, ...
export $(grep -v '^#' .env | xargs)

python run.py start --repo ../terminalinker --base master                # latest release; asks you at the gate
python run.py start --repo ../terminalinker --base master --channel eap  # track EAP builds instead
python run.py start --repo ../terminalinker --base master --no-wait      # pause at the gate and exit
python run.py start --repo ../terminalinker --base master --verify-cmd "./gradlew verifyPlugin"   # custom verification
python run.py resume --thread compat-1a2b3c4d --action revise --note "use the new ProjectActivity API"
pytest
```

Gradle needs a JDK the plugin builds with: set `JAVA_HOME` first if `java` isn't on `PATH`. If Gradle can't even start, the run stops with `status=setup_error` (exit 2) instead of handing the error to the fixer.

`langgraph dev` opens the same graph in LangGraph Studio, where you can step through nodes and resume the interrupt from the UI.

## Deploy options

- **GitHub Actions** (simplest). Copy `templates/compat-factory.yml` to `.github/workflows/` in the plugin repo and add the secrets `CLAUDE_CODE_OAUTH_TOKEN` (from `claude setup-token`) and `FACTORY_GH_TOKEN` (a fine-grained PAT: Contents and Pull requests read/write on the plugin repo, Contents read on this repo). It runs with `--auto-gate`: there's no interactive pause, the PR is opened ready for review, and merging it is the human gate (escalations are still drafts). It runs `claude:opus:high` as both fixer and reviewer, then waits up to 20 minutes for Codex's automatic GitHub review and addresses it. Use a PAT for `GH_TOKEN`, because PRs opened with the default `GITHUB_TOKEN` don't trigger your other workflows.
- **LangSmith Deployment**. Run `langgraph deploy`. Start runs with `repo_url` instead of `repo_path`, and the interrupt shows up in Studio or through `langgraph-sdk` (`client.runs.create(..., command={"resume": {...}})`). The image needs a JDK, `gh` and the agent CLIs (see `dockerfile_lines`), logged in, and Gradle builds are heavy for a shared runtime.
- **AWS Bedrock AgentCore Runtime**. Each session gets its own isolated environment, which suits a Gradle and coding-agent workload. Wrap `graph` in a `BedrockAgentCoreApp` entrypoint and pass a Postgres or DynamoDB checkpointer for the gate.

## Verify against your setup before trusting it

These parts are deliberately thin and easy to adjust:

1. **Verifier report layout.** The parser reads `build/reports/pluginVerifier/<ide>/plugins/<id>/<version>/<category>.txt` (`compatibility-problems.txt`, `invalid-plugin.txt`, `deprecated-usages.txt`, ...). The names were checked against verifier-cli 1.411 and a real TerminaLinker run; if a newer verifier adds a category, add it to `REPORT_KINDS`.
2. **Which IDEs `verifyPlugin` checks.** With IntelliJ Platform Gradle Plugin 2.x and `pluginVerification { ides { recommended() } }`, the new build is covered once `untilBuild` includes it. For EAP builds, add an explicit `ide(...)` or pass `verify_cmd`.
3. **Product code.** The default is `IIU`. Use whatever product your plugins target (e.g. `CL` for CLion).
4. **gradle.properties keys.** These follow the IntelliJ Platform Plugin Template (`pluginSinceBuild`, `pluginUntilBuild`, `platformVersion`). An empty `pluginUntilBuild` is treated as open-ended and left alone.
5. **Agent CLI flags.** Flags for `claude -p` and `codex exec` change between versions. Override the coder with `FACTORY_AGENT_CMD`; the reviewers' flags are in `reviewer_command` (checked against codex-cli 0.166) and `claude_reviewer_command` (claude 2.1.329).
6. **Subscription auth in CI.** The workflow passes `CLAUDE_CODE_OAUTH_TOKEN` (from `claude setup-token`). Codex is not run in CI: its ChatGPT login uses single-use refresh tokens, so a copy of `~/.codex/auth.json` in CI and on your machine log each other out ([CI/CD auth docs](https://developers.openai.com/codex/auth/ci-cd-auth)). Codex reviews the PR through its GitHub integration instead.
7. **Codex PR review.** Turn on Code review and Automatic reviews for each plugin repo in Codex settings. Unconfirmed until the first real run: the Codex app's login (`FACTORY_CODEX_BOT`, default `chatgpt-codex-connector[bot]`; any Bot with "codex" in its login also matches) and that it posts inline comments as a PR review. Without a review in 20 minutes the run ends and notes it.

## Next steps

- **Fan out over all plugins.** Add a parent graph that uses `Send` to run one subgraph per repo (TerminaLinker, GitHub Actions Helper, GitHub PRs Monitor).
- **Control room in the IDE.** Build a small JetBrains plugin that lists paused threads through `langgraph-sdk` and resumes them, with the diff shown in the IDE's diff viewer.
- **Evals.** Replay past platform migrations (known before/after commits) as a dataset in LangSmith to compare agents and models.
