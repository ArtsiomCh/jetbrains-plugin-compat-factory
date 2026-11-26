"""The Codex PR-review steps on a real git repo with a local bare remote; only the agent and the
GitHub API are faked."""
import json
import re
import sys
from pathlib import Path

import pytest

from factory import nodes, routes
from factory.agents import COMMIT_MSG_FILE, VERDICTS_FILE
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
    def run(worktree, prompt, read_dirs=(), target_ide=None):
        assert "P1: real bug" in prompt
        assert target_ide == "2026.3"  # the agent's own Gradle runs verify the factory's target
        if edit:
            Path(worktree, "src", "A.kt").write_text("val a = 2\n")
        Path(worktree, VERDICTS_FILE).write_text(json.dumps(verdicts), encoding="utf-8")
        msg_file = re.search(re.escape(COMMIT_MSG_FILE) + r"-[0-9a-f]+", prompt).group(0)
        Path(worktree, msg_file).write_text("Bump a to 2\n\nCodex found the off-by-one.\n")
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

# A passing verify must leave a verifier report for the target build (263.1), see target_verified.
VERIFY_OK = [sys.executable, "-c",
             "import os; os.makedirs('build/reports/pluginVerifier/IU-263.1', exist_ok=True)"]


def test_fix_passes_checks_is_pushed_and_replied(pr_worktree, monkeypatch):
    state, wt, remote, replies = pr_worktree
    monkeypatch.setattr(nodes, "run_coding_agent", fake_agent(VERDICTS))
    state["verify_cmd"] = VERIFY_OK
    run_codex_phase(state)

    head = git(wt, "rev-parse", "--short", "HEAD").strip()
    assert git(remote, "rev-parse", "--short", "compat/263").strip() == head
    assert not (wt / VERDICTS_FILE).exists()
    assert VERDICTS_FILE not in git(wt, "show", "--name-only", "HEAD")
    assert git(wt, "log", "-1", "--format=%B").strip() == \
        "Bump a to 2\n\nCodex found the off-by-one.\n\nFactory-Step: Codex review"
    assert not list(wt.glob(COMMIT_MSG_FILE + "*"))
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
    assert "didn't pass" in replies[0][1] and replies[1][1].endswith("Guarded already.")


def test_unverified_target_drops_fix(pr_worktree, monkeypatch):
    state, wt, remote, replies = pr_worktree
    pushed = git(remote, "rev-parse", "compat/263").strip()
    monkeypatch.setattr(nodes, "run_coding_agent", fake_agent(VERDICTS))
    state["verify_cmd"] = [sys.executable, "-c", "pass"]  # exit 0, but no report for 263.1
    state = {**state, **nodes.address_codex_review(state)}
    state = {**state, **nodes.verify(state)}
    assert [p["kind"] for p in state["problems"]] == ["unverified"]
    assert routes.after_verify(state) == "reply_codex_review"  # no fix attempts spent on it
    nodes.reply_codex_review(state)
    assert git(remote, "rev-parse", "compat/263").strip() == pushed


def test_edits_without_a_confirmed_comment_are_dropped(pr_worktree, monkeypatch):
    state, wt, remote, replies = pr_worktree
    pushed = git(remote, "rev-parse", "compat/263").strip()
    verdicts = [{"id": 11, "verdict": "not_an_issue", "reason": "No."}]  # 12: no verdict
    monkeypatch.setattr(nodes, "run_coding_agent", fake_agent(verdicts))  # but it edits anyway
    state = {**state, **nodes.address_codex_review(state)}
    assert state["codex_changed"] is False
    assert git(wt, "rev-parse", "HEAD").strip() == pushed
    assert not list(wt.glob(COMMIT_MSG_FILE + "*")) and not git(wt, "status", "--porcelain")
    nodes.reply_codex_review(state)
    assert [b for _, b in replies] == ["compat-factory: Not changed: No.",
                                       "compat-factory: No verdict on this comment. Left for a human."]


def test_agent_own_commit_counts_as_change(pr_worktree, monkeypatch):
    state, wt, remote, replies = pr_worktree

    def committing_agent(worktree, prompt, read_dirs=(), target_ide=None):
        fake_agent(VERDICTS)(worktree, prompt, read_dirs, target_ide)
        Path(worktree, VERDICTS_FILE).rename(Path(worktree).parent / "v.json")  # keep it out of the commit
        git(worktree, "commit", "-qam", "agent's own commit")
        Path(worktree).parent.joinpath("v.json").rename(Path(worktree, VERDICTS_FILE))
        return 0, "done"

    monkeypatch.setattr(nodes, "run_coding_agent", committing_agent)
    state = {**state, **nodes.address_codex_review(state)}
    assert state["codex_changed"] is True and routes.after_address_codex(state) == "verify"


def test_push_rejected_when_pr_moved(pr_worktree, monkeypatch, tmp_path):
    state, wt, remote, replies = pr_worktree
    monkeypatch.setattr(nodes, "run_coding_agent", fake_agent(VERDICTS))
    state["verify_cmd"] = VERIFY_OK
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", "-b", "compat/263", str(remote), str(other))
    (other / "README").write_text("maintainer edit\n")
    git(other, "add", "-A")
    git(other, "commit", "-q", "-m", "maintainer")
    git(other, "push", "-q", "origin", "compat/263")
    moved = git(remote, "rev-parse", "compat/263").strip()

    run_codex_phase(state)
    assert git(remote, "rev-parse", "compat/263").strip() == moved
    assert "PR branch changed" in replies[0][1]


def test_cleanup_fix_adding_a_goal_usage_is_dropped_with_its_own_reason(pr_worktree, monkeypatch):
    state, wt, remote, replies = pr_worktree
    pushed = git(remote, "rev-parse", "compat/263").strip()
    monkeypatch.setattr(nodes, "run_coding_agent", fake_agent(VERDICTS))
    state.update(also_fix=["deprecated"], goal_at_pr=["use A"], verify_cmd=[sys.executable, "-c", "\n".join([
        "import os",
        "d = 'build/reports/pluginVerifier/IU-263.1/plugins/p/1'",
        "os.makedirs(d, exist_ok=True)",
        "open(d + '/deprecated-usages.txt', 'w').write('use A\\nuse Z\\n')"])])
    run_codex_phase(state)
    assert git(remote, "rev-parse", "compat/263").strip() == pushed
    assert "reports 1 deprecated usage(s) the PR didn't have" in replies[0][1]


def test_review_is_given_the_branch_commit_messages(pr_worktree, monkeypatch):
    state, wt, remote, replies = pr_worktree
    seen = {}
    monkeypatch.setattr(nodes, "review_diff", lambda diff, st, commits: seen.update(commits=commits, diff=diff)
                        or {"verdict": "approve", "concerns": [], "summary": ""})
    update = nodes.review(state)
    head = git(wt, "rev-parse", "--short", "HEAD").strip()
    assert seen["commits"] == f"commit {head}\nbump" and "gradle.properties" in seen["diff"]
    assert "platform_sources" not in update  # FACTORY_REVIEWER=none: guard checks need no sources


def test_a_failed_first_build_keeps_the_first_verifier_notices(pr_worktree):
    state, wt, remote, replies = pr_worktree
    build = {"kind": "build", "text": "compile error", "source": "gradle"}
    state.update(start_problems=[build], verify_cmd=[sys.executable, "-c", "\n".join([
        "import os",
        "d = 'build/reports/pluginVerifier/IU-263.1/plugins/p/1'",
        "os.makedirs(d, exist_ok=True)",
        "open(d + '/deprecated-usages.txt', 'w').write('use A\\n')"])])
    update = nodes.verify(state)
    assert [p["text"] for p in update["start_problems"]] == ["compile error", "use A"]
    assert "start_problems" not in nodes.verify({**state, **update})  # set once it has notices
    assert "start_problems" not in nodes.verify({**state, "phase": "codex_review"})


def test_no_code_change_goes_straight_to_replies(pr_worktree, monkeypatch):
    state, wt, remote, replies = pr_worktree
    verdicts = [{"id": 11, "verdict": "not_an_issue", "reason": "No."},
                {"id": 12, "verdict": "not_an_issue", "reason": "No."}]
    monkeypatch.setattr(nodes, "run_coding_agent", fake_agent(verdicts, edit=False))
    state = {**state, **nodes.address_codex_review(state)}
    assert routes.after_address_codex(state) == "reply_codex_review"
    nodes.reply_codex_review(state)
    assert [b for _, b in replies] == ["compat-factory: Not changed: No."] * 2
