import json
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import BaseModel

from factory import providers as p
from factory.orchestration import sessions


class Answer(BaseModel, extra="forbid"):
    count: int


ASTRA = "codex:gpt-6.3-astra:medium"


def test_coordinator_inherits_resolved_coder_and_requires_its_own_login():
    assert p.hub({})["orchestrator"] == "claude:opus:medium"
    env = {p.AGENT: "claude", p.REVIEWER: "claude", "INPUT_FACTORY_AGENT": "claude:opus:high"}
    plan = p.hub(env)
    assert plan["orchestrator"] == "claude:opus:high"
    override = p.hub({**env, p.ORCHESTRATOR: "claude", "INPUT_FACTORY_ORCHESTRATOR": ASTRA})
    assert override == {**plan, "orchestrator": ASTRA, "codex": True, "require_codex": True}
    reverse = p.hub({p.AGENT: "codex", p.REVIEWER: "none", p.ORCHESTRATOR: "claude"})
    assert reverse["claude"] and reverse["require_claude"]
    env = {"FACTORY_AGENT_CMD": "custom", p.REVIEWER: "none"}
    roles = p.resolve(env)
    with pytest.raises(ValueError, match=p.ORCHESTRATOR):
        p.orchestrator(env, roles)
    assert p.orchestrator({**env, p.ORCHESTRATOR: ASTRA}, roles) == ASTRA


@pytest.mark.parametrize("spec", ["none", "custom", "codex:--help", "claude:m:minimal", "codex:m:max"])
def test_invalid_orchestrator(spec):
    with pytest.raises(ValueError, match=p.ORCHESTRATOR):
        p.hub({p.ORCHESTRATOR: spec})


@pytest.fixture(params=["claude:opus:high", ASTRA])
def cli(request, monkeypatch):
    vendor, model, effort = request.param.split(":")
    for name in ("GH_TOKEN", "GITHUB_OUTPUT", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "CODEX_AUTH_JSON",
                 "DEPLOY_SECRET", "FACTORY_AGENT_CMD", "CLAUDE_CODE_OAUTH_TOKEN", "CODEX_HOME"):
        monkeypatch.setenv(name, "private")
    calls = []
    ids = [str(uuid4()), str(uuid4())]

    def invoke(cmd, *, cwd, input, timeout, env):
        def value(flag):
            return cmd[cmd.index(flag) + 1]

        assert cmd[0] == vendor and value("--model") == model
        assert cwd.is_dir() and cwd != Path.cwd() and 0 < timeout <= 20
        assert all(c[0] == cwd for c in calls)
        assert {k for k, v in env.items() if v == "private"} == (
            {"CODEX_HOME"} if vendor == "codex" else {"CLAUDE_CODE_OAUTH_TOKEN"})
        resume = "--resume" if vendor == "claude" else "resume"
        previous = value(resume) if resume in cmd else ""
        calls.append((cwd, input, previous))
        if vendor == "claude":
            assert cmd[1] == "-p" and "--safe-mode" in cmd and value("--tools") == ""
            assert value("--effort") == effort and value("--output-format") == "json"
            assert json.loads(value("--json-schema")) == Answer.model_json_schema()
        else:
            assert cmd[1] == "exec" and cmd[-1] == "-" and "--ephemeral" not in cmd
            assert "--json" in cmd and value("--sandbox") == "read-only"
            assert "--ignore-user-config" in cmd and "--skip-git-repo-check" in cmd
            assert f"model_reasoning_effort={effort}" in cmd
            assert {"shell_tool", "unified_exec", "apps", "hooks", "plugins", "multi_agent", "computer_use"} <= {
                cmd[i + 1] for i, arg in enumerate(cmd) if arg == "--disable"}
            if previous:
                assert cmd[-3:] == ["resume", previous, "-"]
            schema, output = Path(value("--output-schema")), Path(value("-o"))
            assert json.loads(schema.read_text()) == Answer.model_json_schema()
            assert output.is_relative_to(cwd) and not output.exists()
        mode = invoke.mode
        if mode == "partial":
            return invoke.result
        if mode == "resume stderr":
            invoke.mode = "ok"
            return 1, "", invoke.stderr
        if mode == "timeout":
            return 124, "", "private"
        if mode == "launch":
            return 127, "", "private"
        if mode in ("lost", "quota", "login"):
            message = {"lost": (f"No conversation found with session ID: {previous}" if vendor == "claude"
                                else f"no rollout found for thread id {previous}"),
                       "quota": "usage limit reached", "login": "401 Unauthorized"}[mode]
            if mode == "lost" and previous:
                invoke.mode = "ok"
            if vendor == "claude":
                return 1, json.dumps({"type": "result", "is_error": True, "result": message}), ""
            return 1, json.dumps({"type": "turn.failed", "error": {"message": message}}), ""
        sid = ids[1] if mode in ("changed", "changed malformed") else ids[0]
        if mode == "bad id":
            sid = "--last"
        if mode == "no id":
            sid = None
        answer = {"count": "9" if mode == "invalid" else 9}
        usage = {"input_tokens": 12, "output_tokens": 4, "other": "private"}
        if vendor == "claude":
            result = {"type": "result", "is_error": False, "subtype": "success",
                      "session_id": sid, "usage": usage, "structured_output": answer}
            if mode == "missing":
                del result["structured_output"]
            if mode == "failed":
                result.update(is_error=True, result="private")
            return 0, json.dumps(result), ""
        events = [{"type": "thread.started", "thread_id": sid}, {"type": "turn.completed", "usage": usage}]
        if mode != "missing":
            output.write_text("{" if "malformed" in mode else json.dumps(answer))
        if mode == "bad transport":
            return 0, "{", ""
        if mode == "failed":
            events.append({"type": "turn.failed", "message": "private"})
        return 0, "\n".join(map(json.dumps, events)), ""

    invoke.mode = "ok"
    monkeypatch.setattr(sessions, "run", invoke)
    with sessions.session(request.param, Answer) as session:
        yield session, invoke, calls, ids
    assert not calls or not calls[0][0].exists()


def turn(session):
    return session.turn("next", compact_state="state", timeout=20)


def test_continuity_and_recovery(cli):
    session, fake, calls, ids = cli
    result = turn(session)
    assert result.answer == Answer(count=9) and not result.error
    assert result.usage == {"input_tokens": 12, "output_tokens": 4} and result.seconds >= 0
    assert not result.recovered and ids[0] not in repr(result)
    assert turn(session).answer == result.answer
    fake.mode = "lost"
    restored = turn(session)
    assert restored.answer == result.answer and restored.recovered
    assert [(prompt, sid) for _, prompt, sid in calls] == [
        ("state\n\nnext", ""), ("next", ids[0]), ("next", ids[0]), ("state\n\nnext", "")]


@pytest.mark.parametrize("cli", [ASTRA], indirect=True)
@pytest.mark.parametrize("rc,out,err,error", [
    (1, '{', '401 Unauthorized', 'login failed'),
    (1, '{"type":"thread.started"}', 'usage limit reached', 'usage limit'),
    (1, '{"type":"turn.failed","error":{}}', '401 Unauthorized', 'login failed'),
    (1, '{"type":"error","message":"private"}\n{', '401 Unauthorized', 'provider failed'),
    (1, '{\n{"type":"turn.failed","error":{"message":"usage limit reached"}}', '401 Unauthorized', 'usage limit'),
    (1, '{"type":"thread.started"}', 'no rollout found for thread id ID', 'provider failed'),
    (1, '{"type":"error","message":"no rollout found for thread id ID"}\n{', '', 'provider failed'),
    (1, '{"type":"error","message":"no rollout found for thread id ID"}', '401 Unauthorized', 'login failed'),
    (1, '{"type":"error","message":"no rollout found for thread id ID"}', 'usage limit reached', 'usage limit'),
    (0, '{"type":"error","message":"no rollout found for thread id ID"}', '', 'provider failed'),
    (1, '{\n{"type":"item.started","item":{"type":"command_execution"}}', '401 Unauthorized', 'invalid response'),
    (0, '{', '401 Unauthorized', 'invalid response'),
])
def test_codex_partial_output_never_replays(cli, rc, out, err, error):
    session, fake, calls, ids = cli
    assert turn(session).answer
    fake.mode = "partial"
    fake.result = rc, out.replace("ID", ids[0]), err.replace("ID", ids[0])
    result = turn(session)
    assert result.error == error and not result.malformed and not result.recovered
    assert len(calls) == 2


@pytest.mark.parametrize("cli", [ASTRA], indirect=True)
@pytest.mark.parametrize("other", [
    {"type": "item.completed", "item": {"type": "agent_message"}},
    {"type": "item.started", "item": {"type": "reasoning"}},
    {"type": "turn.started"}, {"type": "turn.completed"}, {"type": "thread.started"},
    {"type": "error"}, {"type": "unknown"},
])
def test_codex_mixed_failure_never_replays(cli, other):
    session, fake, calls, ids = cli
    assert turn(session).answer
    fake.mode = "partial"
    missing = {"type": "error", "message": f"no rollout found for thread id {ids[0]}"}
    fake.result = 1, "\n".join(map(json.dumps, [other, missing])), ""
    result = turn(session)
    assert result.error == "provider failed" and not result.recovered and len(calls) == 2


@pytest.mark.parametrize("cli", [ASTRA], indirect=True)
@pytest.mark.parametrize("prefix,wrong_id,suffix,error", [
    ("", False, "", ""),
    ("WARNING: CLI warning\r\n", False, "\r\n", ""),
    ("", True, "", "provider failed"),
    ("unrelated text\n", False, "", "provider failed"),
    ("", False, "\nError: other failure", "provider failed"),
    ("WARNING: 401 Unauthorized\n", False, "", "login failed"),
    ("WARNING: usage limit reached\n", False, "", "usage limit"),
])
def test_codex_resume_stderr(cli, prefix, wrong_id, suffix, error):
    session, fake, calls, ids = cli
    assert turn(session).answer
    fake.mode = "resume stderr"
    fake.stderr = (f"{prefix}Error: thread/resume: thread/resume failed: no rollout found "
                   f"for thread id {ids[1] if wrong_id else ids[0]} (code -32600){suffix}")
    result = turn(session)
    assert result.error == error
    assert [(prompt, sid) for _, prompt, sid in calls[1:]] == (
        [("next", ids[0])] + ([] if error else [("state\n\nnext", "")]))
    assert result.recovered == bool(result.answer) == (not error)


def test_optional_session(cli):
    session, fake, calls, _ = cli
    fake.mode = "no id"
    assert turn(session).answer and turn(session).answer
    assert all(prompt.startswith("state") and not sid for _, prompt, sid in calls)


@pytest.mark.parametrize("cli", [ASTRA], indirect=True)
@pytest.mark.parametrize("mode,error,malformed", [
    ("malformed", "invalid response", True), ("bad transport", "invalid response", False),
    ("changed malformed", "session changed", False)])
def test_codex_only_malformed_answer_is_correctable(cli, mode, error, malformed):
    session, fake, calls, _ = cli
    assert turn(session).answer
    fake.mode = mode
    result = turn(session)
    assert result.error == error and result.malformed is malformed
    assert len(calls) == 2 and not result.recovered


@pytest.mark.parametrize("mode,error", [
    ("timeout", "timeout"), ("launch", "launch failed"), ("changed", "session changed"),
    ("bad id", "invalid response"), ("missing", "invalid response"), ("invalid", "invalid response"),
    ("failed", "provider failed"), ("quota", "usage limit"), ("login", "login failed")])
def test_fail_closed_without_replay_or_leaking_diagnostics(cli, mode, error):
    session, fake, calls, _ = cli
    assert turn(session).answer
    fake.mode = mode
    result = turn(session)
    assert not result.answer and result.error == error and not result.recovered
    assert len(calls) == 2 and "private" not in repr(result)
