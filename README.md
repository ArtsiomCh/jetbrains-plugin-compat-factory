# plugin-compat-factory

A small LangGraph "software factory" that keeps a JetBrains plugin compatible with each new IDE release.
When a new build ships, it widens `pluginUntilBuild`, builds, runs tests and the Plugin Verifier,
has a coding agent fix whatever broke, reviews the change independently, waits for your approval,
and then opens a PR.

```mermaid
flowchart LR
    S([new IDE build]) --> D[detect_target]
    D -->|branch or PR exists| X([done])
    D --> W[prepare_worktree] --> B[bump_versions] --> V[verify<br/>build · test · verifyPlugin]
    V -->|clean| R[review<br/>guards + other model]
    V -->|clean, nothing committed| N[no_changes<br/>CI: push marker branch]
    V -->|problems, attempts left| F[fix<br/>coding agent]
    V -->|out of attempts| E[escalate<br/>draft PR]
    F --> V
    R -->|concerns, attempts left| F
    R --> H{{human_gate<br/>interrupt}}
    H -->|approve| P[open_pr]
    H -->|revise + note| F
    H -->|reject| X
```

## Design choices

| Concern | How |
|---|---|
| Deterministic work stays deterministic | Version bump, verifier parsing and guards are plain Python (`repo_ops.py`), with no LLM involved |
| Agents are wrapped, not rebuilt | `fix` shells out to Claude Code (`claude -p`) or Codex (`codex exec`) in an isolated git worktree |
| Subscriptions, not API keys | Both the coder and the reviewer are CLIs (`claude`, `codex`) running on their own login |
| The generator doesn't grade itself | `review` runs `codex exec` (a different vendor from the default Claude coder) read-only in the worktree, with a JSON output schema, plus hard guards the agent can't argue with: no `pluginSinceBuild` change, no `.github/` edits, no deleted or `@Disabled` tests |
| Bounded loops | `max_fix_attempts` (default 3) for both build failures and review concerns, then escalate as a draft PR |
| Human in the loop | `human_gate` calls `interrupt()`. The run is checkpointed and can be resumed hours later |
| Idempotent triggers | Skips a target if `compat/<branch>` exists on the remote or a PR from it exists in any state (merged, closed or open), so a daily cron is safe after a merge deletes the branch. When the target needs no change (e.g. open-ended `pluginUntilBuild`), CI pushes `compat/<branch>` at the base commit, without a PR, as the "already checked" marker |
| Auditable | Every node appends to `history`, which goes into the PR body |

## Files

```
factory/state.py      graph state (TypedDict, append-only history)
factory/repo_ops.py   gradle.properties bump, verifier report parsing, guard checks, git helpers
factory/routes.py     edge routing as pure functions
factory/agents.py     coding-agent CLI wrapper, fix prompt, Codex reviewer (structured output)
factory/jetbrains.py  latest IDE build from data.services.jetbrains.com
factory/nodes.py      graph nodes
factory/graph.py      wiring; exports `graph` for LangSmith Deployment
run.py                local runner with SQLite checkpoints, interactive gate, resume
langgraph.json        `langgraph dev` / `langgraph deploy` config (adds JDK, gh, Claude Code to the image)
.github/workflows/compat-factory.yml   daily trigger to drop into each plugin repo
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
python run.py resume --thread compat-1a2b3c4d --action revise --note "use the new ProjectActivity API"
pytest
```

`langgraph dev` opens the same graph in LangGraph Studio, where you can step through nodes and resume the interrupt from the UI.

## Deploy options

- **GitHub Actions** (simplest). Use the included workflow with `--auto-gate`: there's no interactive pause, and the PR is opened as a draft, so reviewing the PR is the human gate. Use a PAT for `GH_TOKEN`, because PRs opened with the default `GITHUB_TOKEN` don't trigger your other workflows.
- **LangSmith Deployment**. Run `langgraph deploy`. Start runs with `repo_url` instead of `repo_path`, and the interrupt shows up in Studio or through `langgraph-sdk` (`client.runs.create(..., command={"resume": {...}})`). The image needs a JDK, `gh` and the agent CLIs (see `dockerfile_lines`), logged in, and Gradle builds are heavy for a shared runtime.
- **AWS Bedrock AgentCore Runtime**. Each session gets its own isolated environment, which suits a Gradle and coding-agent workload. Wrap `graph` in a `BedrockAgentCoreApp` entrypoint and pass a Postgres or DynamoDB checkpointer for the gate.

## Verify against your setup before trusting it

These parts are deliberately thin and easy to adjust:

1. **Verifier report layout.** The parser reads `build/reports/pluginVerifier/<ide>/plugins/<id>/<version>/<category>.txt` (`compatibility-problems.txt`, `invalid-plugin.txt`, `deprecated-usages.txt`, ...). The names were checked against verifier-cli 1.411 and a real TerminaLinker run; if a newer verifier adds a category, add it to `REPORT_KINDS`.
2. **Which IDEs `verifyPlugin` checks.** With IntelliJ Platform Gradle Plugin 2.x and `pluginVerification { ides { recommended() } }`, the new build is covered once `untilBuild` includes it. For EAP builds, add an explicit `ide(...)` or pass `verify_cmd`.
3. **Product code.** The default is `IIU`. Use whatever product your plugins target (e.g. `CL` for CLion).
4. **gradle.properties keys.** These follow the IntelliJ Platform Plugin Template (`pluginSinceBuild`, `pluginUntilBuild`, `platformVersion`). An empty `pluginUntilBuild` is treated as open-ended and left alone.
5. **Agent CLI flags.** Flags for `claude -p` and `codex exec` change between versions. Override the coder with `FACTORY_AGENT_CMD`; the reviewer's flags are in `reviewer_command` (checked against codex-cli 0.166).
6. **Subscription auth in CI.** The workflow passes `CLAUDE_CODE_OAUTH_TOKEN` (from `claude setup-token`) and restores `~/.codex/auth.json` from a secret. Codex refreshes that token, so the secret goes stale eventually; set `FACTORY_REVIEWER: none` if that becomes a chore.

## Next steps

- **Fan out over all plugins.** Add a parent graph that uses `Send` to run one subgraph per repo (TerminaLinker, GitHub Actions Helper, GitHub PRs Monitor).
- **Control room in the IDE.** Build a small JetBrains plugin that lists paused threads through `langgraph-sdk` and resumes them, with the diff shown in the IDE's diff viewer.
- **Evals.** Replay past platform migrations (known before/after commits) as a dataset in LangSmith to compare agents and models.
