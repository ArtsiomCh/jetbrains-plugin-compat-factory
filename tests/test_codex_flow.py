"""The Codex PR-review steps on a real git repo with a local bare remote; only the agent and the
GitHub API are faked."""
import json
import sys
from pathlib import Path

import pytest

from factory import nodes, routes
from factory.agents import VERDICTS_FILE
from factory.repo_ops import sh

FINDINGS = [{"id": 11, "path": "src/A.kt", "line": 1, "body": "P1: real bug"},
            {"id": 12, "path": "src/A.kt", "line": 2, "body": "P2: false alarm"}]


def git(cwd, *args):
    return sh(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True)[1]


@pytest.fixture
def pr_worktree(tmp_path: Path, monkeypatch):
    remote, wt = tmp_path / "remote.git", tmp_path / "wt"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    git(tmp_path, "clone", "-q", str(remote), str(wt))
    (wt / "src").mkdir()
    (wt / "src" / "A.kt").write_text("val a = 1\n")
    git(wt, "add", "-A")
    git(wt, "commit", "-q", "-m", "base")
    git(wt, "push", "-q", "origin", "main")
    git(wt, "checkout", "-q", "-b", "compat/263")
    (wt / "gradle.properties").write_text("pluginUntilBuild = 263.*\n")
    git(wt, "add", "-A")
    git(wt, "commit", "-q", "-m", "bump")
    git(wt, "push", "-q", "origin", "compat/263")
    # git config for the commits the nodes make
    git(wt, "config", "user.name", "t")
    git(wt, "config", "user.email", "t@t")

    replies = []
    monkeypatch.setattr(nodes, "post_reply", lambda pr, cid, body, cwd: replies.append((cid, body)))
    monkeypatch.setenv("FACTORY_REVIEWER", "none")
    state = {"worktree": str(wt), "branch": "compat/263", "base_branch": "main",
             "target_version": "2026.3", "target_build": "263.1", "pr_url": "https://x/pull/7",
             "codex_findings": FINDINGS, "auto_gate": True, "max_fix_attempts": 1}
    return state, wt, remote, replies


def fake_agent(verdicts, edit=True):
    def run(worktree, prompt):
        assert "P1: real bug" in prompt
        if edit:
            Path(worktree, "src", "A.kt").write_text("val a = 2\n")
        Path(worktree, VERDICTS_FILE).write_text(json.dumps(verdicts), encoding="utf-8")
        return 0, "done"
    return run


def run_codex_phase(state):
    state = {**state, **nodes.address_codex_review(state)}
    nxt = routes.after_address_codex(state)
    while nxt != "reply_codex_review":
        assert nxt in ("verify", "review"), nxt
        state = {**state, **getattr(nodes, nxt)(state)}
        nxt = (routes.after_verify if nxt == "verify" else routes.after_review)(state)
    return {**state, **nodes.reply_codex_review(state)}


VERDICTS = [{"id": 11, "verdict": "fixed", "reason": "Fixed it."},
            {"id": 12, "verdict": "not_an_issue", "reason": "Guarded already."}]


def test_fix_passes_checks_is_pushed_and_replied(pr_worktree, monkeypatch):
    state, wt, remote, replies = pr_worktree
    monkeypatch.setattr(nodes, "run_coding_agent", fake_agent(VERDICTS))
    state["verify_cmd"] = [sys.executable, "-c", "pass"]
    run_codex_phase(state)

    head = git(wt, "rev-parse", "--short", "HEAD").strip()
    assert git(remote, "rev-parse", "--short", "compat/263").strip() == head
    assert not (wt / VERDICTS_FILE).exists()
    assert VERDICTS_FILE not in git(wt, "show", "--name-only", "HEAD")
    assert replies == [(11, f"compat-factory: Fixed in {head}. Fixed it."),
                       (12, "compat-factory: Not changed: Guarded already.")]


def test_fix_failing_checks_is_dropped(pr_worktree, monkeypatch):
    state, wt, remote, replies = pr_worktree
    pushed = git(remote, "rev-parse", "compat/263").strip()
    monkeypatch.setattr(nodes, "run_coding_agent", fake_agent(VERDICTS))
    state["verify_cmd"] = [sys.executable, "-c", "raise SystemExit(1)"]
    state["max_fix_attempts"] = 0  # straight from the failed verify to the reply
    run_codex_phase(state)

    assert git(remote, "rev-parse", "compat/263").strip() == pushed
    assert git(wt, "rev-parse", "HEAD").strip() == pushed
    assert "wasn't pushed" in replies[0][1] and replies[1][1].endswith("Guarded already.")


def test_no_code_change_goes_straight_to_replies(pr_worktree, monkeypatch):
    state, wt, remote, replies = pr_worktree
    verdicts = [{"id": 11, "verdict": "not_an_issue", "reason": "No."},
                {"id": 12, "verdict": "not_an_issue", "reason": "No."}]
    monkeypatch.setattr(nodes, "run_coding_agent", fake_agent(verdicts, edit=False))
    state = {**state, **nodes.address_codex_review(state)}
    assert routes.after_address_codex(state) == "reply_codex_review"
    nodes.reply_codex_review(state)
    assert [b for _, b in replies] == ["compat-factory: Not changed: No."] * 2
