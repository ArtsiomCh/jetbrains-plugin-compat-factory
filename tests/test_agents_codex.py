import json
from pathlib import Path

import pytest

from factory import agents, codex_pr_review as cpr, routes

CODEX = {"login": "chatgpt-codex-connector[bot]", "type": "Bot"}
ME = {"login": "ArtsiomCh", "type": "User"}


def test_parse_spec():
    assert agents.parse_spec("claude") == ("claude", "", "")
    assert agents.parse_spec("claude:opus:high") == ("claude", "opus", "high")
    assert agents.parse_spec("codex:gpt-5.5") == ("codex", "gpt-5.5", "")
    with pytest.raises(ValueError):
        agents.parse_spec("gemini")


def test_agent_command_passes_model_effort_and_prompt_on_stdin(monkeypatch):
    monkeypatch.delenv("FACTORY_AGENT_CMD", raising=False)
    monkeypatch.setenv("FACTORY_AGENT", "claude:opus:high")
    cmd, stdin = agents.agent_command("fix it")
    assert cmd[:2] == ["claude", "-p"] and "fix it" not in cmd and stdin == "fix it"
    assert cmd[-4:] == ["--model", "opus", "--effort", "high"]

    monkeypatch.setenv("FACTORY_AGENT", "codex::high")
    cmd, stdin = agents.agent_command("fix it")
    assert cmd == ["codex", "exec", "--full-auto", "-c", "model_reasoning_effort=high", "-"]

    monkeypatch.setenv("FACTORY_AGENT_CMD", "my-agent --task {prompt}")
    assert agents.agent_command("fix it") == (["my-agent", "--task", "fix it"], None)


def test_claude_reviewer_is_read_only_with_schema():
    cmd = agents.claude_reviewer_command("opus", "high")
    assert cmd[cmd.index("--tools") + 1] == "Read,Glob,Grep"
    assert json.loads(cmd[cmd.index("--json-schema") + 1]) == agents.REVIEW_SCHEMA
    assert cmd[-4:] == ["--model", "opus", "--effort", "high"]


def test_claude_review_reads_structured_output(monkeypatch):
    out = json.dumps({"is_error": False, "result": "...", "structured_output":
                      {"verdict": "request_changes", "concerns": ["a.kt:3 no guard"], "summary": "s"}})
    seen = {}

    def fake_sh_stdout(cmd, cwd=None, timeout=0, input=None, env=None):
        seen.update(cmd=cmd, input=input, env=env)
        return out

    monkeypatch.setattr(agents, "sh_stdout", fake_sh_stdout)
    monkeypatch.setenv("GH_TOKEN", "secret")
    monkeypatch.setenv("FACTORY_REVIEWER", "claude:opus:high")
    result = agents.review_diff("diff --git a/src/A.kt b/src/A.kt\n+x\n", {"worktree": "."})
    assert result["verdict"] == "request_changes" and result["concerns"] == ["a.kt:3 no guard"]
    assert "Diff:" in seen["input"]
    assert "--safe-mode" in seen["cmd"] and "GH_TOKEN" not in seen["env"]


def test_codex_findings_keep_top_level_codex_comments_only():
    inline = [
        {"id": 1, "user": CODEX, "path": "src/A.kt", "line": 10, "body": "P1: null check"},
        {"id": 2, "user": CODEX, "path": "src/A.kt", "line": None, "original_line": 7, "body": "P2"},
        {"id": 3, "user": ME, "path": "src/A.kt", "line": 10, "body": "mine"},
        {"id": 4, "user": CODEX, "path": "src/A.kt", "line": 10, "body": "reply", "in_reply_to_id": 1},
    ]
    assert [(f["id"], f["line"]) for f in cpr.codex_findings(inline)] == [(1, 10), (2, 7)]
    assert cpr.is_codex({"login": "openai-codex[bot]", "type": "Bot"})
    assert not cpr.is_codex({"login": "codex-fan", "type": "User"})


def test_review_finished_and_pr_number():
    assert not cpr.review_finished({"reviews": [], "comments": [], "inline": []})
    assert cpr.review_finished({"reviews": [], "comments": [{"id": 9}], "inline": []})
    assert cpr.pr_number("https://github.com/ArtsiomCh/terminalinker/pull/42\n") == 42


def test_read_verdicts_validates_and_deletes_file(tmp_path: Path):
    f = tmp_path / agents.VERDICTS_FILE
    f.write_text(json.dumps([
        {"id": 1, "verdict": "fixed", "reason": "r"},
        {"id": "2", "verdict": "not_an_issue", "reason": {"nested": True}},  # coerced
        {"id": 3, "verdict": "maybe"},  # unknown verdict
        {"id": 99, "verdict": "fixed"},  # not one of the comments
        {"verdict": "fixed"}, "junk"]), encoding="utf-8")
    assert cpr.read_verdicts(f, {1, 2, 3}) == [
        {"id": 1, "verdict": "fixed", "reason": "r"},
        {"id": 2, "verdict": "not_an_issue", "reason": "{'nested': True}"}]
    assert not f.exists()
    f.write_text("not json", encoding="utf-8")
    assert cpr.read_verdicts(f, {1}) == [] and not f.exists()
    assert cpr.read_verdicts(f, {1}) == []


def test_reply_text():
    fixed = {"verdict": "fixed", "reason": "Added the guard."}
    assert cpr.reply_text(fixed, "abc1234", None) == "compat-factory: Fixed in abc1234. Added the guard."
    assert cpr.reply_text(fixed, None, "the PR branch changed") == (
        "compat-factory: Confirmed, but the PR branch changed, so it wasn't pushed. "
        "Left for a human. Added the guard.")
    assert "no code changed" in cpr.reply_text(fixed, None, None)
    assert cpr.reply_text({"verdict": "not_an_issue", "reason": "API exists since 241."}, None, None) \
        == "compat-factory: Not changed: API exists since 241."
    assert "No verdict" in cpr.reply_text(None, "abc1234", None)


def test_codex_phase_routes():
    clean = {"build_ok": True, "problems": [], "phase": "codex_review", "has_changes": False}
    assert routes.after_verify(clean) == "review"
    broken = {"build_ok": False, "problems": [], "phase": "codex_review", "attempts": 3}
    assert routes.after_verify(broken) == "reply_codex_review"
    assert routes.after_verify({**broken, "attempts": 1}) == "fix"
    unverified = {"build_ok": True, "problems": [{"kind": "unverified", "text": "", "source": ""}]}
    assert routes.after_verify(unverified) == "escalate"
    assert routes.after_verify({**unverified, "phase": "codex_review"}) == "reply_codex_review"

    approved = {"review": {"verdict": "approve"}, "phase": "codex_review", "auto_gate": True}
    assert routes.after_review(approved) == "reply_codex_review"
    rejected = {"review": {"verdict": "request_changes"}, "phase": "codex_review", "attempts": 0}
    assert routes.after_review(rejected) == "fix"

    assert routes.after_open_pr({"codex_review_wait": 20}) == "wait_codex_review"
    assert routes.after_open_pr({}) == "done"
    assert routes.after_wait_codex({"codex_findings": [{"id": 1}]}) == "address_codex_review"
    assert routes.after_wait_codex({"codex_findings": []}) == "done"
    assert routes.after_address_codex({"codex_changed": True}) == "verify"
    assert routes.after_address_codex({"codex_changed": False}) == "reply_codex_review"
