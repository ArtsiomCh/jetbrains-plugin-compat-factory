"""The hub workflows' trust rules (docs/design.md, "Agent code runs without publish rights"), checked on the
YAML: a later edit that breaks one fails here, not on a nightly run."""
import json
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from factory import budget, providers, quota, selfeval

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"


def load(name):
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


HUB, PLUGIN, EVAL = load("compat-factory.yml"), load("compat-plugin.yml"), load("compat-evaluate.yml")
JOBS = {**HUB["jobs"], **PLUGIN["jobs"]}
TRUSTED = ("codex-login", "prepare", "publish")
CLI_DIR = ".factory/.github/cli"
HUB_WORKFLOWS = ("compat-factory.yml", "compat-plugin.yml", "compat-evaluate.yml", "exceptions.yml")


def pinned_plugin():
    """compat-plugin.yml at the hub's pin, which is what a hub run calls: a commit before this one, so only
    when the clone has it (the public repository's test run fetches the whole history)."""
    sha = HUB["jobs"]["plugins"]["env"]["FACTORY_SHA"]
    out = subprocess.run(["git", "show", f"{sha}:.github/workflows/compat-plugin.yml"], cwd=WORKFLOWS,
                         capture_output=True, text=True, encoding="utf-8")
    if out.returncode:
        pytest.skip(f"this clone hasn't the pinned commit {sha[:12]}")
    return yaml.safe_load(out.stdout)


# The hub must fit both: the pinned file runs now, the local one after the next bump.
CALLED = pytest.mark.parametrize("called", [lambda: PLUGIN, pinned_plugin], ids=["local", "pinned"])


def steps(job):
    return JOBS[job].get("steps", [])


@pytest.mark.parametrize("workflow", sorted(p.name for p in WORKFLOWS.glob("*.yml")))
def test_every_action_is_pinned_by_commit(workflow):
    """A tag can be moved to other code; a commit can't. Local workflows (./) are this repo's own."""
    for ref in re.findall(r"^\s*(?:-\s*)?uses:\s*(\S+)", (WORKFLOWS / workflow).read_text(encoding="utf-8"), re.M):
        assert ref.startswith("./") or re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", ref), ref


def test_every_cli_install_is_pinned():
    installs = []
    for path in WORKFLOWS.glob("*.yml"):
        for job, config in load(path.name)["jobs"].items():
            for step in config.get("steps", []):
                run = step.get("run", "")
                if not re.search(r"\bnpm\b", run):
                    continue
                assert run.splitlines()[:2] == [
                    "npm ci --no-audit --no-fund", 'echo "$PWD/node_modules/.bin" >> "$GITHUB_PATH"']
                assert run.count("npm ") == 1 and step["if"]
                installs.append((path.name, job, step["working-directory"]))
    expected = [("compat-plugin.yml", "codex-login", f"{CLI_DIR}/codex")]
    for job in ("compute", "confirm", "evaluate"):
        workflow = "compat-evaluate.yml" if job == "evaluate" else "compat-plugin.yml"
        expected.extend((workflow, job, f"{CLI_DIR}/{provider}") for provider in ("claude", "codex"))
    assert sorted(installs) == sorted(expected)


@pytest.mark.parametrize("provider,package", [("claude", "@anthropic-ai/claude-code"), ("codex", "@openai/codex")])
def test_provider_lock_covers_the_cli_and_linux_binary(provider, package):
    directory = WORKFLOWS.parent / "cli" / provider
    deps = json.loads((directory / "package.json").read_text(encoding="utf-8"))["dependencies"]
    packages = json.loads((directory / "package-lock.json").read_text(encoding="utf-8"))["packages"]
    assert set(deps) == {package} and re.fullmatch(r"\d+\.\d+\.\d+", deps[package])
    assert packages.pop("")["dependencies"] == deps
    cli = f"node_modules/{package}"
    assert packages[cli]["version"] == deps[package]
    assert f"{cli}-linux-x64" in packages
    for entry in packages.values():
        assert entry["resolved"].startswith("https://registry.npmjs.org/")
        assert re.fullmatch(r"sha512-[A-Za-z0-9+/]{86}==", entry["integrity"])


def test_python_packages_come_only_from_the_hashed_lock():
    root = WORKFLOWS.parents[1]
    installs = [line.strip() for name in HUB_WORKFLOWS
                for line in (WORKFLOWS / name).read_text(encoding="utf-8").splitlines() if "pip install" in line]
    assert len(installs) == 22, installs  # two installs per Python job
    for line in installs:
        assert ("--require-hashes --only-binary :all: -r " in line and line.endswith("requirements.lock")) \
            or "--no-deps --no-build-isolation " in line, line
    lock = (root / "requirements.lock").read_text(encoding="utf-8")
    pinned = {m.lower().replace("_", "-") for m in re.findall(r"^([A-Za-z0-9_.-]+)==", lock, re.M)}
    deps = re.search(r"dependencies = \[(.*?)\]", (root / "pyproject.toml").read_text(encoding="utf-8"), re.S)[1]
    wanted = {re.match(r"[A-Za-z0-9_.-]+", d)[0].lower() for d in re.findall(r'"([^"]+)"', deps)}
    assert wanted | {"setuptools"} <= pinned, (wanted | {"setuptools"}) - pinned


def test_public_tests_use_locked_wheels_and_a_time_limit():
    job = load("tests.yml")["jobs"]["pytest"]
    assert job["timeout-minutes"] == 15
    assert [line for step in job["steps"] for line in step.get("run", "").splitlines() if "pip install" in line] == [
        "pip install --require-hashes --only-binary :all: -r requirements.lock -r requirements-dev.lock",
        "pip install --no-deps --no-build-isolation .",
    ]
    lock = (WORKFLOWS.parents[1] / "requirements-dev.lock").read_text(encoding="utf-8")
    hashed = set(re.findall(r"^([\w-]+)==\S+\s+\\\s+--hash=sha256:[a-f0-9]{64}", lock, re.M))
    assert {"pytest", "iniconfig", "packaging", "pluggy", "pygments"} <= hashed


FETCH = "Fetch the factory"


@pytest.mark.parametrize("job", ("codex-login", "prepare", "compute", "confirm", "regression", "publish"))
def test_each_called_job_runs_the_factory_from_the_workflows_own_commit(job):
    """github.* names the caller; job.workflow_* names this file's repository and commit, which the hub pins."""
    names = [s.get("name") for s in steps(job)]
    assert names.count(FETCH) == 1
    at = names.index(FETCH)
    fetch = steps(job)[at]
    common = next(s for s in steps("prepare") if s.get("name") == FETCH)
    assert {k: v for k, v in fetch.items() if k != "if"} == common
    assert fetch["env"]["REPO"] == "${{ job.workflow_repository }}" and fetch["env"]["SHA"] == "${{ job.workflow_sha }}"
    assert "exit 1" in fetch["run"]  # an empty context must not fall back to anything
    assert all(".factory" not in yaml.safe_dump(s) for s in steps(job)[:at])
    for step in steps(job)[at + 1:]:  # nothing else writes the factory's code
        assert not re.search(r"git init|tar |mkdir \.factory", step.get("run", ""))
        if step.get("uses", "").startswith("actions/checkout"):  # only prepare's, of the plugin repo
            assert job == "prepare" and step["with"]["repository"] == "${{ inputs.repo }}"


def test_the_factory_comes_only_from_the_called_workflows_commit():
    for name in HUB_WORKFLOWS:
        text = (WORKFLOWS / name).read_text(encoding="utf-8")
        assert not re.search(r"factory\.tar|factory_sha|factory_artifact|factory-dl", text), name
    assert not [s for s in steps("plugins") if s.get("uses", "").startswith("actions/upload-artifact")]


def test_the_hub_matrix_and_the_called_workflow_come_from_one_pinned_commit():
    env = HUB["jobs"]["plugins"]["env"]
    assert re.fullmatch(r"[0-9a-f]{40}", env["FACTORY_SHA"])
    fetch = next(s for s in steps("plugins") if s.get("name") == FETCH)
    assert "merge-base --is-ancestor" in fetch["run"] and "exit 1" in fetch["run"]
    updates = load("../dependabot.yml")["updates"]
    actions = next(u for u in updates if u["package-ecosystem"] == "github-actions" and u["directory"] == "/")
    for job, name in (("run", "compat-plugin.yml"), ("evaluate", "compat-evaluate.yml"), ("exceptions", "exceptions.yml")):
        dependency = f"{env['FACTORY_REPO']}/.github/workflows/{name}"
        assert HUB["jobs"][job]["uses"] == f"{dependency}@{env['FACTORY_SHA']}"
        assert f'"uses: $FACTORY_REPO/.github/workflows/{name}@$FACTORY_SHA"' in fetch["run"]
        assert {"dependency-name": dependency} in actions["ignore"]
    names = [s.get("name") for s in steps("plugins")]
    assert all(".factory" not in yaml.safe_dump(s) for s in steps("plugins")[:names.index(FETCH)])
    # Not a factory/ directory in the hub's checkout.
    assert next(s for s in steps("plugins") if s.get("id") == "matrix")["run"].startswith("python -I -m factory.hub ")


def check_secrets(job, declared):
    passed = HUB["jobs"][job]["secrets"]
    assert set(passed) == declared
    for name in declared:
        provider = {"CODEX_AUTH_JSON": "codex", "CLAUDE_CODE_OAUTH_TOKEN": "claude"}.get(name)
        expected = f"secrets.{name}"
        if provider:
            expected = f"fromJSON(needs.plugins.outputs.agents).{provider} && {expected} || ''"
        assert passed[name] == "${{ " + expected + " }}"


@CALLED
def test_secrets_are_passed_by_name_and_each_one_used_is_declared(called):
    plugin = called()
    declared = set(plugin[True]["workflow_call"]["secrets"])  # YAML 1.1 reads the key `on` as True
    used = set(re.findall(r"secrets\.(\w+)", yaml.safe_dump(plugin["jobs"])))
    assert used == declared
    check_secrets("run", declared)


def test_marketplace_token_is_passed_by_name_only_to_collect():
    wrapper = load("exceptions.yml")
    declared = wrapper[True]["workflow_call"]["secrets"]
    assert declared["MARKETPLACE_TOKEN"] == {"required": False}
    check_secrets("exceptions", set(declared))
    for name, job in HUB["jobs"].items():
        if name != "exceptions":
            assert "MARKETPLACE_TOKEN" not in str(job) and job.get("secrets") != "inherit"

    jobs = wrapper["jobs"]
    assert jobs["retrieve"]["environment"] == {"name": "factory-marketplace", "deployment": False}
    assert all("factory-marketplace" not in str(job) for name, job in jobs.items() if name != "retrieve")
    assert set(jobs["investigate"]["secrets"]) == set(declared) - {"MARKETPLACE_TOKEN"}
    collect = next(step for step in jobs["retrieve"]["steps"] if step.get("id") == "collect")
    assert collect["env"]["MARKETPLACE_TOKEN"] == "${{ secrets.MARKETPLACE_TOKEN }}"
    assert yaml.safe_dump(jobs).count("secrets.MARKETPLACE_TOKEN") == 1
    assert collect["run"].index('if [ -z "$MARKETPLACE_TOKEN" ]') < collect["run"].index("exit 1") \
        < collect["run"].index("factory.exceptions collect")


def test_compute_has_no_github_access_and_only_the_ai_logins():
    compute = PLUGIN["jobs"]["compute"]
    assert compute["permissions"] == {}
    assert compute["environment"]["name"] == "factory-ai"
    text = yaml.safe_dump(compute)
    assert "APP_PRIVATE_KEY" not in text and "actions/checkout" not in text


@pytest.mark.parametrize("job", TRUSTED)
def test_the_app_key_is_only_in_jobs_without_plugin_code(job):
    assert JOBS[job]["environment"]["name"] == "factory-github"
    text = yaml.safe_dump(JOBS[job])
    for build in ("setup-java", "gradlew", f"{CLI_DIR}/claude", "start --from-prep"):
        assert build not in text


def test_no_job_uses_a_cache():
    for job in JOBS:
        for step in steps(job):
            assert "cache" not in step.get("uses", "")
            assert "cache" not in (step.get("with") or {})


def test_nothing_from_compute_is_spliced_into_a_script():
    for job in JOBS:
        for step in steps(job):
            assert "${{" not in step.get("run", ""), f"{job}: pass values through env, not ${{{{ }}}} in run"
    for job in ("confirm", "publish"):
        guard = steps(job)[0]
        assert guard["env"] == {"PREP_ID": "${{ needs.prepare.outputs.prep_artifact }}",
                                "OUT_ID": "${{ needs.compute.outputs.out_artifact }}"}
        assert guard["run"].strip() == (
            '[[ "$PREP_ID" =~ ^[1-9][0-9]*$ && "$OUT_ID" =~ ^[1-9][0-9]*$ && "$PREP_ID" != "$OUT_ID" ]]')
        for step in steps(job)[1:]:
            if "needs.compute" in yaml.safe_dump(step):
                assert step["with"] == {"artifact-ids": guard["env"]["OUT_ID"],
                                        "path": "${{ runner.temp }}/untrusted"}


def test_every_artifact_is_downloaded_by_id_and_trusted_ones_checked_by_hash():
    for job in ("compute", "confirm", "publish"):
        downloads = [s["with"] for s in steps(job) if s.get("uses", "").startswith("actions/download-artifact")]
        assert downloads and all("artifact-ids" in d and "name" not in d for d in downloads)
        assert downloads[0] == {"artifact-ids": "${{ needs.prepare.outputs.prep_artifact }}",
                                "path": "${{ runner.temp }}/prep-dl"}
        assert any('echo "$PREP_SHA  $record" | sha256sum -c --quiet' in s.get("run", "") for s in steps(job))


def test_artifact_names_are_unique_per_plugin_and_attempt_and_unguessable_where_plugin_code_ran_before():
    for job in JOBS:
        for step in steps(job):
            if step.get("uses", "").startswith("actions/upload-artifact"):
                name = step["with"]["name"]
                assert "github.run_attempt" in name
                assert "inputs.key" in name and "nonce" in name


def test_prepare_requests_writes_only_for_runs_that_can_hand_over_a_paused_pr():
    app = next(s["with"] for s in steps("prepare") if s.get("id") == "app")
    assert {k: v for k, v in app.items() if k.startswith("permission-")} == {
        f"permission-{name}": "${{ (inputs.verify_only || inputs.exception != '') && 'read' || 'write' }}"
        for name in ("contents", "pull-requests", "issues")
    }


def test_compute_needs_a_successful_prepare_and_publish_a_nonempty_id():
    assert "needs.prepare.result == 'success'" in PLUGIN["jobs"]["compute"]["if"]
    assert "needs.prepare.outputs.prep_artifact != ''" in PLUGIN["jobs"]["compute"]["if"]
    assert PLUGIN["jobs"]["publish"]["if"] == (
        "${{ !cancelled() && !inputs.verify_only && needs.prepare.result == 'success' && needs.compute.result == 'success' "
        "&& needs.compute.outputs.status == 'publish_pending' "
        "&& needs.prepare.outputs.prep_artifact != '' && needs.compute.outputs.out_artifact != '' }}"
    )


def test_confirmation_allows_setup_time_before_the_full_review():
    assert JOBS["confirm"]["timeout-minutes"] * 60 >= budget.REVIEW + 15 * 60


def test_confirmation_has_one_login_and_no_app_or_plugin_execution():
    job = JOBS["confirm"]
    assert job["permissions"] == {} and job["environment"] == {"name": "factory-ai", "deployment": False}
    assert set(job["needs"]) == {"roles", "codex-login", "prepare", "compute"}
    text = yaml.safe_dump(job)
    for forbidden in ("APP_", "GH_TOKEN", "github.token", "create-github-app-token", "actions/checkout",
                      "setup-java", "gradlew", "start --from-prep", "FACTORY_REVIEWER_FALLBACK"):
        assert forbidden not in text
    assert set(re.findall(r"secrets\.(\w+)", text)) == {"CODEX_AUTH_JSON", "CLAUDE_CODE_OAUTH_TOKEN"}
    restore = next(s for s in steps("confirm") if "CODEX_AUTH_JSON" in s.get("env", {}))
    assert restore["if"] == "${{ steps.primary.outputs.vendor == 'codex' }}"
    confirm = next(s for s in steps("confirm") if s.get("id") == "confirm")
    assert confirm["env"]["CLAUDE_CODE_OAUTH_TOKEN"] == (
        "${{ steps.primary.outputs.vendor == 'claude' && secrets.CLAUDE_CODE_OAUTH_TOKEN || '' }}")
    assert confirm["env"]["FACTORY_REVIEWER"] == "${{ steps.primary.outputs.spec }}"
    assert 'python -I -m factory.confirmation --intent "$intent" --prep "$(dirname "$record")"' in confirm["run"]
    assert '--bundle "$intent.bundle" --repo "$RUNNER_TEMP/confirm/plugin"' in confirm["run"]


@pytest.mark.parametrize("coder,configured,codex,claude,expected", [
    ("", "", "true", "true", "codex:gpt-6.2-sol:medium"), ("", "", "false", "true", "claude:opus:high"),
    ("codex", "", "true", "true", "claude:opus:high"), ("codex", "", "true", "false", "codex:gpt-6.2-sol:medium"),
    ("", "claude:sonnet:high", "true", "true", "claude:sonnet:high"), ("", "codex", "false", "true", None),
])
def test_confirmation_selects_only_the_trusted_primary(coder, configured, codex, claude, expected, monkeypatch, capsys):
    primary = next(s for s in steps("confirm") if s.get("id") == "primary")
    assert primary["env"] == {
        "FACTORY_AGENT": "${{ fromJSON(needs.roles.outputs.agents).roles.FACTORY_AGENT }}",
        "FACTORY_REVIEWER": "${{ fromJSON(needs.roles.outputs.agents).roles.FACTORY_REVIEWER }}",
        "CLAUDE_AVAILABLE": "${{ secrets.CLAUDE_CODE_OAUTH_TOKEN != '' }}",
        "CODEX_AVAILABLE": "${{ needs.codex-login.outputs.codex }}"}
    monkeypatch.setenv("FACTORY_AGENT", coder)
    monkeypatch.setenv("FACTORY_REVIEWER", configured)
    monkeypatch.setenv("CODEX_AVAILABLE", codex)
    monkeypatch.setenv("CLAUDE_AVAILABLE", claude)
    code = "\n".join(primary["run"].splitlines()[1:-1])
    if expected is None:
        with pytest.raises(ValueError, match="requires Codex"):
            exec(code, {})
    else:
        exec(code, {})
        assert capsys.readouterr().out.splitlines() == [f"vendor={expected.split(':')[0]}", f"spec={expected}"]


def test_publish_survives_skipped_or_failed_confirmation_but_discards_its_receipt():
    confirm = JOBS["confirm"]
    assert JOBS["compute"]["outputs"]["attempt"] == "${{ github.run_attempt }}"
    for condition in ("!inputs.verify_only", "needs.compute.outputs.attempt == github.run_attempt",
                      "needs.compute.result == 'success'", "needs.compute.outputs.status == 'publish_pending'",
                      "needs.prepare.outputs.prep_artifact != ''", "needs.compute.outputs.out_artifact != ''"):
        assert condition in confirm["if"]
    assert confirm["outputs"] == {"receipt": "${{ steps.confirm.outputs.receipt }}"}
    assert set(JOBS["publish"]["needs"]) == {"prepare", "compute", "confirm", "regression"}
    for job in ("confirm", "publish"):
        env = next(s["env"] for s in steps(job) if s.get("id") == job)
        assert env["PREP_SHA"] == "${{ needs.prepare.outputs.prep_sha }}"
        assert env["FACTORY_WORKFLOW_SHA"] == "${{ job.workflow_sha }}"
    assert env["FACTORY_CONFIRMATION"] == (
        "${{ needs.confirm.result == 'success' && needs.confirm.outputs.receipt || '' }}")


def test_codex_login_and_prepare_follow_role_validation_independently():
    prepare, login, compute = (JOBS[name] for name in ("prepare", "codex-login", "compute"))
    gate, probe, *setup = login["steps"]
    assert gate["name"] == "Refuse a public hub"
    assert probe["id"] == "codex"
    assert login["environment"]["name"] == prepare["environment"]["name"] == "factory-github"
    assert probe["env"]["CODEX_AUTH_JSON"] == "${{ secrets.CODEX_AUTH_JSON }}"
    assert "available=true" in probe["run"] and "available=false" in probe["run"]
    assert "::notice::CODEX_AUTH_JSON is not set: the reviewer defaults to Claude" in probe["run"]
    assert login["outputs"]["codex"] == "${{ steps.codex.outputs.available }}"
    assert "CODEX_AUTH_JSON" not in yaml.safe_dump(prepare)
    assert "codex" not in prepare["outputs"] and login["needs"] == "roles"
    assert prepare["needs"] == "roles"
    assert login["if"] == "${{ !cancelled() && needs.roles.result == 'success' && !inputs.verify_only && fromJSON(needs.roles.outputs.agents).codex }}"
    restore = next(s for s in setup if s.get("id") == "codex_login")
    assert restore["env"]["CODEX_AUTH_JSON"] == probe["env"]["CODEX_AUTH_JSON"]
    assert "require_codex" in probe["env"]["REQUIRED"] and "exit 1" in probe["run"]
    before_restore = setup[:setup.index(restore) + 1]
    assert all(s["if"] == "steps.codex.outputs.available == 'true'" for s in before_restore)
    assert all("steps.codex_login." in s["if"] for s in setup[len(before_restore):])

    assert set(compute["needs"]) == {"roles", "prepare", "codex-login"}
    assert "needs.codex-login.result == 'success'" in compute["if"]
    assert "inputs.verify_only || !fromJSON(needs.roles.outputs.agents).codex) && needs.codex-login.result == 'skipped'" in compute["if"]
    assert "outputs.codex" not in compute["if"]
    validate = compute["steps"][1]
    assert validate["name"] == "Validate Codex availability"
    assert validate["if"] == "${{ !inputs.verify_only && fromJSON(needs.roles.outputs.agents).codex }}"
    flag = "${{ needs.codex-login.outputs.codex }}"
    assert validate["env"]["FACTORY_CODEX_AVAILABLE"] == flag
    assert 'case "$FACTORY_CODEX_AVAILABLE" in' in validate["run"]
    assert "true|false)" in validate["run"] and "::error::" in validate["run"] and "exit 1" in validate["run"]
    codex_steps = [s for s in compute["steps"] if s.get("name") in ("Restore Codex login", "Install Codex")]
    configured = "${{ !inputs.verify_only && needs.codex-login.outputs.codex == 'true' }}"
    assert len(codex_steps) == 2 and all(s["if"] == configured for s in codex_steps)
    env = next(s["env"] for s in compute["steps"] if s.get("id") == "factory")
    assert env["FACTORY_CODEX_AVAILABLE"] == "${{ needs.codex-login.outputs.codex || 'false' }}"
    for name in providers.ROLES:
        assert env[name] == f"${{{{ fromJSON(needs.roles.outputs.agents).roles.{name} }}}}"
    assert env[providers.ORCHESTRATOR] == "${{ fromJSON(needs.roles.outputs.agents).orchestrator }}"


def test_dispatch_and_scheduled_roles_reach_both_reusable_workflows():
    inputs = HUB[True]["workflow_dispatch"]["inputs"]
    for job in (JOBS["plugins"], JOBS["roles"], EVAL["jobs"]["gather"]):
        selection = next(step for step in job["steps"] if step.get("id") == "providers")
        assert "python -I -m factory.providers" in selection["run"]
        assert job["outputs"]["agents"] == "${{ steps.providers.outputs.agents }}"
        prefix = "inputs" if job == JOBS["plugins"] else "github.event.inputs"
        for field, variable in (("agent", providers.AGENT), ("reviewer", providers.REVIEWER),
                                ("reviewer_second", providers.SECOND)):
            assert inputs[field]["type"] == "string"
            assert selection["env"][variable] == f"${{{{ vars.{variable} }}}}"
            assert selection["env"]["INPUT_" + variable] == f"${{{{ {prefix}.{field} }}}}"
        if job != EVAL["jobs"]["gather"]:
            assert inputs["orchestrator"]["type"] == "string"
            assert selection["env"][providers.ORCHESTRATOR] == "${{ vars.FACTORY_ORCHESTRATOR }}"
            assert selection["env"]["INPUT_FACTORY_ORCHESTRATOR"] == f"${{{{ {prefix}.orchestrator }}}}"
            assert "inputs.verify_only" in selection["env"]["VERIFY_ONLY"]


def test_hub_and_plugin_require_provider_selection():
    for job in ("plugins", "roles"):
        assert next(s for s in steps(job) if s.get("id") == "providers")["run"] == "python -I -m factory.providers"


def test_claude_setup_and_evaluation_respect_provider_selection():
    compute = steps("compute")
    for step in compute:
        if step.get("working-directory") == f"{CLI_DIR}/claude" or step.get("name") == "Check Claude login":
            assert step["if"] == "${{ !inputs.verify_only && fromJSON(needs.roles.outputs.agents).claude }}"
        if step.get("id") == "factory" or step.get("name") == "Evaluate the run":
            assert "fromJSON(needs.roles.outputs.agents).claude" in step["env"]["CLAUDE_CODE_OAUTH_TOKEN"]
            assert step["env"]["FACTORY_SELF_EVAL"] == "${{ fromJSON(needs.roles.outputs.agents).evaluation }}"
    evaluation = EVAL["jobs"]["evaluate"]["steps"]
    selector = "fromJSON(needs.gather.outputs.agents).evaluation"
    probe = next(step for step in evaluation if step.get("id") == "codex")
    install = next(step for step in evaluation if step.get("working-directory") == f"{CLI_DIR}/claude")
    assert probe["if"] == f"{selector} == 'auto' || startsWith({selector}, 'codex:')"
    assert install["if"] == f"{selector} == 'auto' || startsWith({selector}, 'claude:')"
    env = next(step for step in evaluation if step.get("name") == "Evaluate closed PRs")["env"]
    assert env["FACTORY_SELF_EVAL"] == "${{ " + selector + " }}"
    assert f"!startsWith({selector}, 'codex:')" in env["CLAUDE_CODE_OAUTH_TOKEN"]


def test_verify_only_keeps_the_claude_login_off_the_build_runner():
    factory = next(s for s in steps("compute") if s.get("id") == "factory")
    assert factory["env"]["CLAUDE_CODE_OAUTH_TOKEN"].startswith("${{ !inputs.verify_only && ")


def test_retro_runs_after_compute_and_keeps_its_private_output_out_of_publish():
    compute = steps("compute")
    factory = next(i for i, step in enumerate(compute) if step.get("id") == "factory")
    retro = compute[factory + 1]
    assert retro["name"] == "Evaluate the run"
    assert retro["if"] == "${{ !cancelled() && !inputs.verify_only && inputs.exception == '' }}"
    assert retro["continue-on-error"] is True
    assert retro["timeout-minutes"] * 60 > quota.PROBE_TIMEOUT + selfeval.TIMEOUT + 60
    assert retro["env"]["FACTORY_AGENT"] == compute[factory]["env"]["FACTORY_AGENT"]
    assert retro["env"]["FACTORY_ORCHESTRATOR"] == compute[factory]["env"]["FACTORY_ORCHESTRATOR"]
    assert retro["env"]["FACTORY_SELF_EVAL"] == "${{ fromJSON(needs.roles.outputs.agents).evaluation }}"
    assert retro["env"]["FACTORY_CODEX_AVAILABLE"] == compute[factory]["env"]["FACTORY_CODEX_AVAILABLE"]
    assert "GH_TOKEN" not in retro["env"] and "GITHUB_TOKEN" not in retro["env"]
    assert 'retro --thread compute' in retro["run"]
    upload = next(step for step in compute if step.get("id") == "out")
    out = upload["with"]["path"]
    assert "retro-stats.json" in out and "retro.md" not in out and "retro.json" not in out
    # Independent of the retro step's result, which a step timeout can turn into a cancellation.
    assert upload["if"].startswith("${{ !cancelled() && steps.factory.outcome == 'success'") and "retro" not in upload["if"]
    notify = next(step for step in steps("publish") if step.get("name") == "Notify the maintainer")
    assert notify["env"]["FACTORY_SELF_EVAL"] == "${{ vars.FACTORY_SELF_EVAL }}"
    # The report's texts are cleaned against the workflow's own repository input and hub, not compute's.
    assert notify["run"].endswith('notify "$RUNNER_TEMP/untrusted" .factory')
    publish = next(step for step in steps("publish") if step.get("id") == "publish")
    assert '--repo "$RUNNER_TEMP/publish/plugin"' in publish["run"]


def test_the_coder_starts_at_medium_and_raises_its_effort_only_after_a_failed_verify_or_a_revise():
    defaults = providers.resolve(providers.hub({})["roles"], True)
    assert defaults["FACTORY_AGENT"] == "claude:opus:medium"
    assert defaults["FACTORY_AGENT_RETRY"] == "claude:opus:high"


def test_plugins_run_one_at_a_time_and_only_when_enabled():
    assert HUB["concurrency"] == {"group": "compat-factory-hub", "cancel-in-progress": False}
    assert HUB["jobs"]["plugins"]["if"] == "vars.FACTORY_HUB_ENABLED == 'true'"
    assert HUB["jobs"]["run"]["strategy"]["max-parallel"] == 1


GATE = "Refuse a public hub"


@pytest.mark.parametrize("job", ("plugins", "codex-login", "prepare"))
def test_a_public_hub_is_refused_before_anything_else(job):
    first = steps(job)[0]
    assert first == steps("prepare")[0]  # one check, copied
    assert first["name"] == GATE and first["env"] == {"GH_TOKEN": "${{ github.token }}"}
    assert first["run"].startswith('[ "$(gh api "repos/$GITHUB_REPOSITORY" --jq .visibility)" = private ] || {')
    assert "exit 1" in first["run"]


def test_every_job_with_secrets_or_uploads_runs_only_behind_the_check():
    gated = set()
    for name, job in PLUGIN["jobs"].items():  # in file order, so a job's needs come first
        cond = job.get("if", "")
        needs = job.get("needs", [])
        if (steps(name) and steps(name)[0].get("name") == GATE) or "needs.prepare.result == 'success'" in cond \
                or (set([needs] if isinstance(needs, str) else needs) & gated
                    and not re.search(r"always\(\)|cancelled\(\)|failure\(\)", cond)):
            gated.add(name)
        elif re.search(r"secrets\.|upload-artifact", yaml.safe_dump(job)):
            pytest.fail(f"{name} reaches secrets or uploads without the public-hub check")
    assert {"codex-login", "prepare", "compute", "confirm", "publish"} <= gated


def test_the_job_clock_stays_5_minutes_under_the_compute_timeout():
    compute = PLUGIN["jobs"]["compute"]
    clock = steps("compute")[0]["run"]
    assert int(re.search(r"\+ (\d+) \* 60", clock)[1]) == compute["timeout-minutes"] - 5


@CALLED
def test_the_called_workflow_gets_every_input_it_requires(called):
    given = set(HUB["jobs"]["run"]["with"])
    declared = called()[True]["workflow_call"]["inputs"]
    assert given <= set(declared)
    assert {k for k, v in declared.items() if v.get("required")} <= given


def test_evaluate_leaves_codex_alone_when_its_login_is_due_for_a_refresh():
    """The job saves nothing back, so a refresh here would spend the stored login."""
    jsteps = EVAL["jobs"]["evaluate"]["steps"]
    named = {s.get("name"): s for s in jsteps}
    assert named["Restore Codex login"]["id"] == "restore"
    gate = "steps.codex.outputs.available == 'true' && steps.restore.outputs.due == 'false'"
    assert named["Install Codex"]["if"] == gate
    assert named["Evaluate closed PRs"]["env"]["FACTORY_CODEX_AVAILABLE"] == f"${{{{ {gate} }}}}"


def test_evaluate_workflow_secret_split_and_job_wiring():
    gather, evaluate, comment = (EVAL["jobs"][k] for k in ("gather", "evaluate", "comment"))

    # Secrets declared, used, and passed by name from the hub
    declared = set(EVAL[True]["workflow_call"]["secrets"])
    used = set(re.findall(r"secrets\.(\w+)", yaml.safe_dump(EVAL["jobs"])))
    assert used == declared
    check_secrets("evaluate", declared)
    # Inputs fit
    given = set(HUB["jobs"]["evaluate"]["with"])
    eval_inputs = EVAL[True]["workflow_call"]["inputs"]
    assert given <= set(eval_inputs) and {k for k, v in eval_inputs.items() if v.get("required")} <= given

    # Public hub gate first on gather; evaluate and comment require gather success
    assert gather["steps"][0] == steps("prepare")[0]
    assert "needs.gather.result == 'success'" in evaluate["if"]
    assert "needs.gather.result == 'success'" in comment["if"]
    assert "needs.evaluate.result == 'skipped'" in comment["if"]

    # Every job fetches the factory from job.workflow_*, uses no cache, no ${{ }} in run
    common_fetch = next(s for s in steps("prepare") if s.get("name") == FETCH)
    for name, job in EVAL["jobs"].items():
        jsteps = job["steps"]
        fetches = [s for s in jsteps if s.get("name") == FETCH]
        assert len(fetches) == 1 and fetches[0] == common_fetch, name
        for s in jsteps:
            assert "${{" not in s.get("run", ""), name
            assert "cache" not in s.get("uses", "") and "cache" not in (s.get("with") or {}), name
            if s.get("uses", "").startswith("actions/upload-artifact"):
                assert "inputs.key" in s["with"]["name"] and "github.run_attempt" in s["with"]["name"] and "nonce" in s["with"]["name"]
            if s.get("uses", "").startswith("actions/download-artifact"):
                assert "artifact-ids" in s["with"] and "name" not in s["with"]

    # Strict secret split:
    # 1. gather: read-only GitHub token, no AI login
    assert gather["environment"]["name"] == "factory-github"
    assert gather["permissions"] == {"contents": "read", "actions": "read"}
    gather_text = yaml.safe_dump(gather)
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in gather_text and "CODEX_AUTH_JSON" not in gather_text
    gather_app = next(s for s in gather["steps"] if s.get("id") == "app")["with"]
    assert gather_app["permission-pull-requests"] == "read" and gather_app["permission-issues"] == "read"
    assert all("write" not in str(v) for v in gather_app.values())
    # No plugin code or run output: review rounds come from the PR's marker or the App's run-end comment.
    assert "permission-contents" not in gather_app
    assert not any("download-artifact" in str(s.get("uses", "")) for s in gather["steps"])

    # 2. evaluate: AI logins only, NO GitHub token
    assert evaluate["environment"]["name"] == "factory-ai"
    assert evaluate["permissions"] == {}
    eval_text = yaml.safe_dump(evaluate)
    assert "APP_PRIVATE_KEY" not in eval_text and "APP_CLIENT_ID" not in eval_text and "actions/checkout" not in eval_text
    assert "GATHERED_SHA" in eval_text

    # 3. comment: GitHub write token (issues:write, pull-requests:write), NO AI login, no plugin code or checkout
    assert comment["environment"]["name"] == "factory-github"
    assert comment["permissions"] == {}
    comment_text = yaml.safe_dump(comment)
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in comment_text and "CODEX_AUTH_JSON" not in comment_text
    assert "GATHERED_SHA" in comment_text
    for build in ("setup-java", "gradlew", f"{CLI_DIR}/claude", "actions/checkout", "setup-git"):
        assert build not in comment_text
    comment_app = next(s for s in comment["steps"] if s.get("id") == "app")["with"]
    assert comment_app["permission-issues"] == "write" and "permission-contents" not in comment_app
    assert comment_app["permission-pull-requests"] == "write"

    # Hub wiring: evaluate runs after run (even if run had no new build or was skipped via evaluate_only)
    hub_eval = HUB["jobs"]["evaluate"]
    assert set(hub_eval["needs"]) == {"plugins", "run"}
    assert hub_eval["strategy"]["max-parallel"] == 1
    assert "needs.run.result == 'success'" not in hub_eval["if"]
    assert "vars.FACTORY_SELF_EVAL != 'off'" in hub_eval["if"]
    assert "!inputs.verify_only" in hub_eval["if"]
    assert "evaluate_only" in HUB[True]["workflow_dispatch"]["inputs"]
