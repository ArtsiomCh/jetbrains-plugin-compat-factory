"""The coder's session transcripts: found by session id, copied with secrets redacted, summarised."""
import json
import os
from pathlib import Path

from factory import transcripts

TOKEN = "sk-ant-oat01-" + "x" * 40
S1 = "0b1c2d3e-4f50-4a6b-8c7d-9e0f1a2b3c4d"


def _session(session=S1, lines=(), subagent_lines=None) -> Path:
    project = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "projects" / "-home-runner-work-wt"
    project.mkdir(parents=True, exist_ok=True)
    main = project / f"{session}.jsonl"
    main.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
    if subagent_lines is not None:
        sub = project / session / "subagents" / "agent-a1.jsonl"
        sub.parent.mkdir(parents=True)
        sub.write_text("".join(f"{line}\n" for line in subagent_lines), encoding="utf-8")
    return main


def _tool(tool_id, name, **tool_input):
    return json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": tool_id, "name": name, "input": tool_input}]}})


def test_copies_redacted_and_summarises(monkeypatch, tmp_path):
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", TOKEN + "\n")  # pasted with a line break
    codex_token = "eyJhbGciOiJSUzI1NiJ9." + "y" * 30
    Path(os.environ["CODEX_HOME"]).mkdir(parents=True)
    Path(os.environ["CODEX_HOME"], "auth.json").write_text(json.dumps(
        {"auth_mode": "chatgpt", "tokens": {"access_token": codex_token}}))
    monkeypatch.setenv("FACTORY_TRANSCRIPTS", str(tmp_path / "out"))
    printed = json.dumps({"type": "user", "message": {"content": [
        {"type": "tool_result", "content": f"env: CLAUDE_CODE_OAUTH_TOKEN={TOKEN} auth {codex_token}"}]}})
    cut = '{"type": "user", "message": "token ' + TOKEN[:20]  # killed mid-write: no full value to match
    main = _session(lines=[_tool("t1", "Read", file_path="A.kt"), printed, cut],
                    subagent_lines=[_tool("t9", "Grep", pattern="x")])
    big = main.parent / S1 / "tool-results" / "toolu_1.txt"  # a gradlew output too large to inline
    big.parent.mkdir(parents=True)
    big.write_text(f"> Task :test\nnot json, kept\nleaked {TOKEN}\n", encoding="utf-8")
    assert transcripts.keep(S1, 2) == "Read 1"  # the main session's calls only
    out = tmp_path / "out" / "attempt-2"
    copied = (out / f"{S1}.jsonl").read_text(encoding="utf-8")
    assert TOKEN[:20] not in copied and codex_token not in copied and copied.count(transcripts.REDACTED) == 2
    assert len(copied.splitlines()) == 2  # the cut record is dropped
    assert (out / S1 / "subagents" / "agent-a1.jsonl").exists()
    assert (out / S1 / "tool-results" / "toolu_1.txt").read_text(encoding="utf-8") == \
        f"> Task :test\nnot json, kept\nleaked {transcripts.REDACTED}\n"


def test_tool_summary_dedupes_and_hides_bash_commands():
    block = {"type": "tool_use", "id": "t1", "name": "Edit", "input": {}}
    path = _session(lines=[
        json.dumps({"type": "assistant", "message": {"content": [block]}}),
        json.dumps({"type": "assistant", "message": {"content": [block]}}),  # same call, another record
        _tool("t2", "Bash", command="./gradlew --console=plain test"),
        _tool("t3", "Bash", command="sh ./gradlew -q verifyPlugin"),
        _tool("t4", "Bash", command="cat ~/.secret"),
        json.dumps({"type": "user", "message": {"content": "hi"}}),
        "not json",
    ])
    assert transcripts.tool_summary(path) == "Bash(gradlew) 2, Edit 1, Bash(other) 1"


def test_a_discarded_attempts_edits_are_kept_redacted(monkeypatch, tmp_path):
    patch = f"+val token = \"{TOKEN}\"\n"
    assert not transcripts.keep_patch(1, patch)  # FACTORY_TRANSCRIPTS unset (conftest)
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", TOKEN)
    monkeypatch.setenv("FACTORY_TRANSCRIPTS", str(tmp_path))
    assert transcripts.keep_patch(1, patch)
    assert (tmp_path / "attempt-1" / "edits.patch").read_text(encoding="utf-8") == f"+val token = \"{transcripts.REDACTED}\"\n"
    assert not transcripts.keep_patch(2, "+" + "x" * transcripts.MAX_PATCH_BYTES)  # a cut patch wouldn't apply
    assert not transcripts.keep_patch(3, "  \n")


def test_only_a_factory_session_id_is_looked_up(tmp_path):
    _session(lines=[_tool("t1", "Read")])
    assert transcripts.keep(S1, 1) == "Read 1"  # FACTORY_TRANSCRIPTS unset (conftest): nothing copied
    assert transcripts.keep("*", 1) == "" and transcripts.keep("s1", 1) == "" and transcripts.keep("", 1) == ""
    assert transcripts.keep("1" * 8 + "-1111-4111-8111-" + "1" * 12, 1) == ""  # no such session


def test_the_reviewers_events_are_kept_redacted_and_summarised(monkeypatch, tmp_path):
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", TOKEN)
    events = "\n".join([
        json.dumps({"type": "item.completed", "item": {"type": "command_execution", "command": "rg x",
                                                         "aggregated_output": f"abc {TOKEN}"}}),
        json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "hi"}}),
        "not json",
        json.dumps({"type": "turn.completed", "usage": {}}),
    ])
    summary = f"1 command, {len('abc ' + TOKEN)} chars of output"
    assert transcripts.keep_review(2, events, "required") == summary  # FACTORY_TRANSCRIPTS unset: nothing copied
    monkeypatch.setenv("FACTORY_TRANSCRIPTS", str(tmp_path))
    assert transcripts.keep_review(2, events, "required") == summary
    transcripts.keep_review(2, events, "required")  # a retried review of the same attempt goes beside it
    transcripts.keep_review(2, events, "second")    # the round's other reviewer, at the same time
    first = (tmp_path / "review-2-required" / "codex-events.jsonl").read_text(encoding="utf-8")
    assert TOKEN not in first and transcripts.REDACTED in first and "not json" not in first
    cut = events + '\n{"type": "item.started", "item": {"aggregated_output": "' + TOKEN[:20]  # timed out mid-record
    transcripts.keep_review(4, cut, "required")
    assert TOKEN[:20] not in (tmp_path / "review-4-required" / "codex-events.jsonl").read_text(encoding="utf-8")
    assert (tmp_path / "review-2-required-2" / "codex-events.jsonl").is_file()
    assert (tmp_path / "review-2-second" / "codex-events.jsonl").is_file()
    assert transcripts.keep_review(3, "", "required") == "" and not (tmp_path / "review-3-required").exists()


def test_codex_events_bound_whole_redacted_records_on_lf(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("FACTORY_TRANSCRIPTS", str(tmp_path))
    monkeypatch.setenv("TEST_TOKEN", TOKEN)
    output = "a\u2028b\u2029c\x85" + TOKEN
    line = json.dumps({"type": "item.completed", "item": {"type": "command_execution",
                                                         "aggregated_output": output}}, ensure_ascii=False)
    expected = (line.replace(TOKEN, transcripts.REDACTED) + "\n{}\n").encode()
    monkeypatch.setattr(transcripts, "MAX_EVENTS_BYTES", len(expected))
    events = "\n".join([json.dumps({"large": "x" * 500}), line, "{}", "{}", '{"cut":"' + TOKEN[:16]])
    assert transcripts.keep_events(1, events) == f"1 command, {len(output)} chars of output"
    assert (tmp_path / "attempt-1" / transcripts.REVIEW_EVENTS).read_bytes() == expected
    log = capsys.readouterr().out
    assert "Omitted 3" in log and TOKEN[:16] not in log and "xxx" not in log


def test_credentials_named_as_such_are_redacted_too(monkeypatch, tmp_path):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))  # no auth.json
    key = "-----BEGIN KEY-----\nabcdefghijklmnop\n-----END KEY-----"
    monkeypatch.setenv("SIGNING_PRIVATE_KEY", key)
    monkeypatch.setenv("PUBLISH_TOKEN", "p" * 20)
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_URL", "https://example.com/" + "u" * 20)  # points at one
    monkeypatch.setenv("TOKENIZER_MODEL", "t" * 20)  # not the whole word
    secrets = transcripts.secret_values()
    assert "p" * 20 in secrets and key in secrets
    assert json.dumps(key)[1:-1] in secrets  # as it appears inside a JSON transcript
    assert not any(s.startswith(("https://", "ttt")) for s in secrets)
    text = f"token {'p' * 20}, key {json.dumps(key)}"
    assert transcripts.redact(text) == f"token {transcripts.REDACTED}, key \"{transcripts.REDACTED}\""
