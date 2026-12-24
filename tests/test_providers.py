import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import run
from factory import agents, providers as p, selfeval


@pytest.mark.parametrize("option", ["--agent", "--orchestrator", "--reviewer", "--reviewer-second"])
def test_bad_cli_option_names_the_flag(monkeypatch, capsys, option):
    monkeypatch.setattr(sys, "argv", ["run.py", "start", "--repo", ".", option, "codex:--help"])
    with pytest.raises(SystemExit):
        run.main()
    assert f"{option}:" in capsys.readouterr().err


def test_bad_dispatch_is_one_safe_annotation(tmp_path):
    env = {**os.environ, "INPUT_FACTORY_AGENT": "unknown%0A\n::warning::bad", "VERIFY_ONLY": "false",
           "GITHUB_OUTPUT": str(tmp_path / "output")}
    result = subprocess.run([sys.executable, "-m", "factory.providers"], env=env,
                            capture_output=True, text=True)
    assert result.returncode == 1 and result.stdout.startswith("::error::FACTORY_AGENT:")
    assert len(result.stdout.splitlines()) == 1 and "%250A" in result.stdout
    assert not (tmp_path / "output").exists()


def test_claude_only_does_not_read_codex_login(monkeypatch):
    monkeypatch.delenv("FACTORY_AGENT_CMD", raising=False)
    monkeypatch.setenv(p.AGENT, "claude")
    monkeypatch.setenv(p.REVIEWER, "claude:opus")
    monkeypatch.setattr(Path, "read_text", lambda *a, **kw: pytest.fail("unexpected login read"))
    agents.transcripts.secret_values()


def test_codex_coordinator_login_is_redacted_live_and_in_retro(monkeypatch, tmp_path):
    roles = p.resolve({p.AGENT: "claude", p.REVIEWER: "none"})
    for key, spec in roles.items():
        monkeypatch.setenv(key, spec)
    monkeypatch.setenv(p.ORCHESTRATOR, "codex:model")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    secret = "secret-coordinator-only-login"
    (tmp_path / "auth.json").write_text(json.dumps({"token": secret}))
    assert agents.transcripts.redact(secret) == "[REDACTED]"
    monkeypatch.delenv(p.ORCHESTRATOR)
    monkeypatch.setattr(selfeval.publish, "factory_sha", lambda tree: "a" * 40)
    seen = []
    monkeypatch.setattr(selfeval, "_assess", lambda *args: (seen.extend(args[-1]) or "ok", None))
    selfeval.deliver(lambda: {"agent_roles": roles, "orchestrator": "codex:model"}, tmp_path,
                     tree=tmp_path, outcome="failed", setting_override="claude:opus:high")
    assert secret in seen


@pytest.mark.parametrize("vendor,other", [("codex", "claude"), ("claude", "codex")])
@pytest.mark.parametrize("prepared", [True, False])
def test_coordinator_only_login_required_before_checkout(monkeypatch, capsys, vendor, other, prepared):
    monkeypatch.setenv(f"FACTORY_{vendor.upper()}_AVAILABLE", "false")
    monkeypatch.setenv(f"FACTORY_{other.upper()}_AVAILABLE", "true")
    argv = ["run.py", "start", "--repo", ".", "--agent", other, "--reviewer", "none",
            "--orchestrator", vendor, "--self-eval", "off"]
    if prepared:
        monkeypatch.setattr(run.prep, "read", lambda path: {"verify_only": False})
        argv.extend(["--auto-gate", "--from-prep", "prep", "--intent", "intent.json"])
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit):
        run.main()
    assert p.ORCHESTRATOR in capsys.readouterr().err


def test_custom_start_requires_explicit_coordinator(monkeypatch, capsys):
    monkeypatch.setenv("FACTORY_AGENT_CMD", "custom")
    monkeypatch.setattr(sys, "argv", ["run.py", "start", "--repo", ".", "--reviewer", "none"])
    with pytest.raises(SystemExit):
        run.main()
    assert "FACTORY_ORCHESTRATOR is required" in capsys.readouterr().err


def test_resume_inherits_only_saved_native_coder(monkeypatch):
    roles = p.resolve({p.AGENT: "codex:model", p.REVIEWER: "none"})
    monkeypatch.setenv(p.ORCHESTRATOR, "claude")
    monkeypatch.setenv("FACTORY_AGENT_CMD", "custom")
    state = {"agent_roles": roles, "custom_coder": True}
    with pytest.raises(ValueError, match=p.ORCHESTRATOR):
        p.restore_roles(state)
    state["custom_coder"] = False
    p.restore_roles(state)
    assert state["orchestrator"] == os.environ[p.ORCHESTRATOR] == "codex:model"
    assert "FACTORY_AGENT_CMD" not in os.environ


@pytest.mark.parametrize("available", [True, False])
def test_implicit_reviewer_uses_other_login_if_available(monkeypatch, available):
    monkeypatch.delenv("FACTORY_CLAUDE_AVAILABLE", raising=False)
    monkeypatch.setattr(p, "run", lambda cmd, **kw: (int(not available), "", ""))
    monkeypatch.setattr(selfeval, "codex_available", lambda: available)
    for coder, other in (("codex", "claude"), ("claude", "codex")):
        env = {p.AGENT: coder}
        expected = other if available else coder
        assert p.resolve(env)[p.REVIEWER] == expected
        plan = p.hub(env)
        assert plan["require_claude"] == (coder == "claude")
        roles = p.resolve(plan["roles"], available or coder == "codex", claude=available or coder == "claude")
        assert roles[p.REVIEWER].split(":")[0] == expected and roles[p.SECOND] == "none"


def test_dispatch_overrides_only_incompatible_inherited_settings(capsys):
    env = {p.AGENT: "claude", p.RETRY: "claude", p.FALLBACK: "codex", p.REVIEW_FALLBACK: "claude",
           "INPUT_FACTORY_AGENT": "codex", "INPUT_FACTORY_REVIEWER": "codex"}
    plan = p.hub(env)
    assert not plan["claude"] and plan["roles"][p.FALLBACK] == "codex"
    assert not plan["roles"][p.RETRY] and not plan["roles"][p.REVIEW_FALLBACK]
    notices = capsys.readouterr().out
    assert p.RETRY in notices and p.REVIEW_FALLBACK in notices


def test_context_suffix_only_for_claude():
    assert agents.parse_spec("claude:opus[1m]:high") == ("claude", "opus[1m]", "high")
    for model in ("codex:opus[1m]", "claude:opus[1m][1m]", "claude:[1m]", "claude:opus[2m]"):
        with pytest.raises(ValueError):
            agents.parse_spec(model)


def test_discarded_codex_attempt_keeps_redacted_events(monkeypatch, tmp_path):
    monkeypatch.delenv("FACTORY_AGENT_CMD", raising=False)
    monkeypatch.setenv("FACTORY_TRANSCRIPTS", str(tmp_path))
    secret = "long-secret-for-codex-test"
    monkeypatch.setenv("TEST_TOKEN", secret)
    homes = []

    def invoke(cmd, env, **kwargs):
        home = Path(env["GRADLE_USER_HOME"])
        assert home.is_dir() and home == Path(cmd[cmd.index("--add-dir") + 1])
        assert "sandbox_workspace_write.network_access=true" in cmd and cmd[-1] == "-"
        homes.append(home)
        return 124, json.dumps({"type": "item.completed", "item": {
            "type": "command_execution", "aggregated_output": secret}}) + '\n{"partial":', ""

    monkeypatch.setattr(agents, "run", invoke)
    for _ in range(2):
        result = agents.run_coding_agent(".", "fix", spec="codex", attempt=4)
        assert result.stopped == "timeout" and "1 command" in result.stats
    assert homes[0] != homes[1] and not any(home.exists() for home in homes)
    excerpts = selfeval._excerpts(tmp_path, [])
    assert len(excerpts) == 2
    assert all("[REDACTED]" in e and secret not in e and "partial" not in e for e in excerpts)


@pytest.mark.parametrize("run_fails", [False, True])
def test_locked_gradle_cache_preserves_codex_outcome(monkeypatch, tmp_path, caplog, run_fails):
    monkeypatch.delenv("FACTORY_AGENT_CMD", raising=False)
    monkeypatch.setattr(agents.tempfile, "tempdir", str(tmp_path))
    failure = OSError("coder failed")
    homes = []

    def invoke(cmd, env, **kwargs):
        homes.append(env["GRADLE_USER_HOME"])
        if run_fails:
            raise failure
        return 0, json.dumps({"type": "item.completed", "item": {
            "type": "agent_message", "text": "done"}}), ""

    def locked(home, **kwargs):
        assert homes == [home] and Path(home).parent == tmp_path
        raise PermissionError(f"secret in path {home}")

    monkeypatch.setattr(agents, "run", invoke)
    monkeypatch.setattr(agents, "shutil", SimpleNamespace(rmtree=locked))
    if run_fails:
        with pytest.raises(OSError) as error:
            agents.run_coding_agent(".", "fix", spec="codex")
        assert error.value is failure
    else:
        result = agents.run_coding_agent(".", "fix", spec="codex")
        assert result.rc == 0 and result.output == "done"
    assert "temporary Codex Gradle cache" in caplog.text
    assert "secret" not in caplog.text and homes[0] not in caplog.text


def test_gradle_cleanup_continues_after_first_lock(monkeypatch, tmp_path, caplog):
    home = tmp_path / "private-cache"
    home.mkdir()
    for name in ("a", "b"):
        (home / name).touch()
    unlink = os.unlink
    attempted = []

    def lock_first(path, **kwargs):
        attempted.append(Path(path).name)
        if len(attempted) == 1:
            raise PermissionError(str(home))
        unlink(path, **kwargs)

    monkeypatch.setattr(os, "unlink", lock_first)
    agents._remove_gradle_cache(str(home))
    assert sorted(attempted) == ["a", "b"]
    assert list(home.iterdir()) == [home / attempted[0]]
    assert caplog.text.count("temporary Codex Gradle cache") == 1 and str(home) not in caplog.text


@pytest.mark.parametrize("coder", ["claude:opus:medium", "codex:gpt-6.2-sol:high"])
@pytest.mark.parametrize("reviewer", ["claude:sonnet:high", "codex:gpt-6-luna:high"])
def test_provider_matrix(coder, reviewer):
    env = {p.AGENT: coder, p.REVIEWER: reviewer}
    vendors = {s.split(":")[0] for s in (coder, reviewer)}
    plan = p.hub(env)
    assert {v for v in ("claude", "codex") if plan[v]} == vendors
    assert plan["require_codex"] == ("codex" in vendors)
    for roles in (p.resolve(env), p.resolve(plan["roles"], plan["codex"])):
        assert roles == {**env, p.RETRY: "", p.FALLBACK: "", p.REVIEW_FALLBACK: "", p.SECOND: "none"}
        value = selfeval.for_roles("auto", roles)
        assert value == plan["evaluation"]
        assert value == ("auto" if len(vendors) == 2 else selfeval.DEFAULT_EVALUATORS[next(iter(vendors))])


def test_defaults_and_explicit_second(monkeypatch):
    monkeypatch.setattr(selfeval, "codex_available", lambda: True)
    assert p.resolve({})[p.REVIEWER] == "codex"
    plan = p.hub({})
    assert plan["codex"] and plan["claude"] and not plan["require_codex"]
    for available in (False, True):
        roles = p.resolve(plan["roles"], available)
        assert roles == {p.AGENT: "claude:opus:medium", p.RETRY: "claude:opus:high",
                         p.FALLBACK: "claude:sonnet:high", **agents.ci_reviewer_specs(available, {})}
    plan = p.hub({p.AGENT: "codex", p.REVIEWER: "codex", p.SECOND: "claude"})
    assert plan["claude"] and plan["roles"][p.SECOND] == "claude"


@pytest.mark.parametrize("key", [p.AGENT, p.REVIEWER, p.SECOND, p.RETRY, p.FALLBACK, p.REVIEW_FALLBACK])
@pytest.mark.parametrize("bad", ["other", "codex:--help", "claude:x:xhigh:extra", "codex:x:max",
                                 "claude:a\nfoo=b", "claude:x;id", "codex:$(id)"])
def test_malformed_specs_rejected_before_use(key, bad):
    with pytest.raises(ValueError, match=key):
        p.hub({key: bad})


@pytest.mark.parametrize("key", [p.RETRY, p.FALLBACK, p.REVIEW_FALLBACK])
def test_no_cross_vendor_retry_or_fallback(key):
    with pytest.raises(ValueError, match=key):
        p.resolve({p.AGENT: "codex", p.REVIEWER: "codex", key: "claude"})


def test_implicit_ci_reviewer_checks_fallback_vendor_after_login(capsys):
    env = {p.REVIEW_FALLBACK: "claude:sonnet:high"}
    plan = p.hub(env)
    assert not plan["require_codex"]
    assert p.resolve(plan["roles"], False)[p.REVIEW_FALLBACK] == env[p.REVIEW_FALLBACK]
    assert p.resolve(plan["roles"], True)[p.REVIEW_FALLBACK] == "codex:gpt-6-luna:high"
    assert p.REVIEW_FALLBACK in capsys.readouterr().out
    with pytest.raises(ValueError, match=p.REVIEW_FALLBACK):
        p.hub({**env, p.REVIEWER: "codex"})


@pytest.mark.parametrize("coder, other", [("codex", "claude"), ("claude", "codex")])
def test_implicit_fallback_never_requires_missing_login(monkeypatch, capsys, coder, other):
    env = {p.REVIEW_FALLBACK: other}
    plan = p.hub({**env, "INPUT_FACTORY_AGENT": coder})
    assert plan[other] and not plan["require_" + other]
    assert not capsys.readouterr().out
    roles = p.resolve(plan["roles"], coder == "codex", claude=coder == "claude")
    assert roles[p.REVIEW_FALLBACK].startswith(coder + ":")
    assert p.REVIEW_FALLBACK in capsys.readouterr().out
    monkeypatch.setattr(p, "local_reviewer", lambda env: coder)
    assert not p.resolve(p.overrides(env, {p.AGENT: coder}))[p.REVIEW_FALLBACK]
    assert p.REVIEW_FALLBACK in capsys.readouterr().out


def test_evaluator_errors_identify_setting_or_derived_login(monkeypatch, capsys):
    with pytest.raises(ValueError, match="^FACTORY_SELF_EVAL:"):
        p.hub({selfeval.SETTING: "bad"})
    monkeypatch.setattr(selfeval, "codex_available", lambda: False)
    monkeypatch.setattr(sys, "argv", ["run.py", "start", "--repo", ".", "--agent", "codex",
                                     "--reviewer", "codex"])
    for value, message in (("bad", "FACTORY_SELF_EVAL:"), ("auto", "selected roles require a Codex login")):
        monkeypatch.setenv(selfeval.SETTING, value)
        with pytest.raises(SystemExit):
            run.main()
        assert message in capsys.readouterr().err


def test_disabled_review_ignores_inactive_roles():
    env = {p.REVIEWER: "none", p.SECOND: "codex", p.REVIEW_FALLBACK: "bad"}
    plan = p.hub(env)
    assert not plan["codex"]
    for roles in (plan["roles"], p.resolve(env), p.resolve(env, False)):
        assert roles[p.SECOND] == "none" and not roles[p.REVIEW_FALLBACK]


def test_manual_auto_retro_stays_on_checkpoint_provider(monkeypatch, tmp_path):
    monkeypatch.setattr(selfeval, "codex_available", lambda: pytest.fail("unexpected Codex probe"))
    monkeypatch.setattr(selfeval, "has_friction", lambda *a: True)
    monkeypatch.setattr(selfeval.budget, "enough", lambda *a: True)
    calls = []
    monkeypatch.setattr(selfeval.quota, "read", lambda spec, role: calls.append(spec) or SimpleNamespace(limited=True))
    state = {"agent_roles": p.resolve({p.AGENT: "claude", p.REVIEWER: "claude"})}
    monkeypatch.setattr(selfeval.publish, "factory_sha", lambda tree: "a" * 40)
    read_text = Path.read_text

    def guarded_read(path, *args, **kwargs):
        if path.name == "auth.json":
            pytest.fail("unexpected login read")
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", guarded_read)
    selfeval.deliver(lambda: state, tmp_path, tree=tmp_path, outcome="failed", setting_override="auto")
    assert calls == ["claude:opus:high"]


def test_manual_codex_retro_redacts_login_in_claude_environment(monkeypatch, tmp_path):
    roles = p.resolve({p.AGENT: "claude", p.REVIEWER: "claude"})
    for key, value in roles.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("FACTORY_AGENT_CMD", raising=False)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    secret = "secret-in-standalone-retro"
    (tmp_path / "auth.json").write_text(json.dumps({"token": secret}))
    monkeypatch.setattr(selfeval.publish, "factory_sha", lambda tree: "a" * 40)
    seen = []
    monkeypatch.setattr(selfeval, "_assess", lambda *args: (seen.extend(args[-1]) or "ok", None))
    selfeval.deliver(lambda: {"agent_roles": roles}, tmp_path, tree=tmp_path, outcome="failed",
                     setting_override="codex:model:high")
    assert secret in seen


def test_missing_codex_and_custom_command(monkeypatch):
    monkeypatch.setattr(selfeval, "codex_available", lambda: False)
    with pytest.raises(ValueError, match="FACTORY_AGENT requires Codex"):
        p.resolve({p.AGENT: "codex"}, False)
    roles = p.resolve({"FACTORY_AGENT_CMD": "my-agent", p.RETRY: "other", p.FALLBACK: "other"})
    assert not roles[p.RETRY] and not roles[p.FALLBACK]


@pytest.mark.parametrize("event, rc, expected", [
    ({"type": "error", "message": "You've hit your usage limit"}, 1, agents.USAGE_LIMIT),
    ({"type": "turn.failed", "error": {"message": "usage limit reached"}}, 1, agents.USAGE_LIMIT),
    ({"type": "turn.failed", "error": {"plugin": "usage limit reached"}}, 1, "exit 1"),
    ({"type": "item.completed", "item": {"aggregated_output": "usage limit reached"}}, 1, "exit 1"),
    ({"type": "error", "message": "usage limit reached"}, 0, ""),
])
def test_codex_quota_only_from_failed_cli_events(monkeypatch, event, rc, expected):
    monkeypatch.delenv("FACTORY_AGENT_CMD", raising=False)
    monkeypatch.setattr(agents, "run", lambda *a, **k: (rc, json.dumps(event), "usage limit reached"))
    assert agents.run_coding_agent(".", "fix", spec="codex").stopped == expected


@pytest.mark.parametrize("rc, out", [
    (2, ""),
    (1, json.dumps({"type": "turn.failed", "error": {"message": "unexpected status 401 Unauthorized"}})),
    (1, json.dumps({"type": "error", "message": "Not logged in"})),
])
def test_codex_setup_failure(monkeypatch, rc, out):
    monkeypatch.delenv("FACTORY_AGENT_CMD", raising=False)
    monkeypatch.setattr(agents, "run", lambda *a, **k: (rc, out, ""))
    with pytest.raises(agents.SetupError, match="Codex"):
        agents.run_coding_agent(".", "fix", spec="codex")


@pytest.mark.parametrize("rc", [0, 1, 2])
def test_codex_final_message_is_output_only(monkeypatch, rc):
    monkeypatch.delenv("FACTORY_AGENT_CMD", raising=False)
    final = "401 Unauthorized, usage limit reached"
    out = "\n".join(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": msg}})
                    for msg in ("initial", final))
    monkeypatch.setattr(agents, "run", lambda *a, **k: (rc, out, "Not logged in"))
    result = agents.run_coding_agent(".", "fix", spec="codex")
    assert result.output == final
    assert result.stopped == (f"exit {rc}" if rc else "")


@pytest.mark.usefixtures("plugin_cwd")
def test_local_overrides_survive_resume(monkeypatch, tmp_path):
    monkeypatch.setenv("FACTORY_CODEX_AVAILABLE", "true")
    for key in (*p.ROLES, selfeval.SETTING):
        monkeypatch.setenv(key, "")
    monkeypatch.setenv(p.AGENT, "codex")
    monkeypatch.setenv(p.SECOND, "codex")
    monkeypatch.setenv("FACTORY_AGENT_CMD", "my-agent")
    monkeypatch.setenv(p.ORCHESTRATOR, "claude")
    state = {}
    args = ["run.py", "--db", str(tmp_path / "db")]
    monkeypatch.setattr(sys, "argv", [*args, "start", "--repo", ".", "--agent", "claude:opus:medium",
                                      "--reviewer", "claude", "--reviewer-second", "none",
                                      "--orchestrator", "codex:gpt-6.3-astra:medium"])

    def drive(runner, *args):
        assert runner.sessions is run.sessions.session
        assert os.environ[p.ORCHESTRATOR] == runner.state["orchestrator"] == "codex:gpt-6.3-astra:medium"
        state.update(runner.state)
        return "done"

    monkeypatch.setattr(run, "drive_local", drive)
    assert run.main() == 0
    assert state["self_eval"] == "claude:opus:high"
    assert state["orchestrator"] == "codex:gpt-6.3-astra:medium"
    assert not state["custom_coder"] and "FACTORY_AGENT_CMD" not in os.environ
    monkeypatch.setenv(p.AGENT, "codex")
    monkeypatch.setenv(p.REVIEWER, "codex")
    monkeypatch.setenv(p.RETRY, "codex")
    with run.snapshots.database(args[2]) as db:
        run.Runner(state, "human_gate", db, "t").save()
    monkeypatch.setenv(p.ORCHESTRATOR, "claude")
    monkeypatch.setattr(sys, "argv", [*args, "resume", "--thread", "t", "--action", "revise"])
    with monkeypatch.context() as unavailable:
        unavailable.setenv("FACTORY_CODEX_AVAILABLE", "false")
        with pytest.raises(SystemExit) as error:
            run.main()
        assert error.value.code == 2
    assert run.main() == 0
    assert (agents.agent_spec(), agents.reviewer_spec(), agents.second_reviewer_spec()) == (
        "claude:opus:medium", "claude", "none")
    assert not os.environ[p.RETRY]
