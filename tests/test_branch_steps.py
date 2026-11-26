"""verify and review on a real git branch with a local bare remote; only the reviewer is faked."""
import sys
from pathlib import Path

import pytest

from factory import nodes, routes
from factory.repo_ops import sh


def git(cwd, *args):
    return sh(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True)[1]


@pytest.fixture
def branch_worktree(tmp_path: Path, monkeypatch):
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
    monkeypatch.setenv("FACTORY_REVIEWER", "none")
    state = {"worktree": str(wt), "branch": "compat/263", "base_branch": "main",
             "target_version": "2026.3", "target_build": "263.1", "auto_gate": True}
    return state, wt


def test_review_is_given_the_branch_commit_messages(branch_worktree, monkeypatch):
    state, wt = branch_worktree
    seen = {}
    monkeypatch.setattr(nodes, "review_diff", lambda diff, st, commits: seen.update(commits=commits, diff=diff)
                        or {"verdict": "approve", "concerns": [], "summary": ""})
    update = nodes.review(state)
    head = git(wt, "rev-parse", "--short", "HEAD").strip()
    assert seen["commits"] == f"commit {head}\nbump" and "gradle.properties" in seen["diff"]
    assert "platform_sources" not in update  # FACTORY_REVIEWER=none: guard checks need no sources


def test_a_failed_first_build_keeps_the_first_verifier_notices(branch_worktree):
    state, wt = branch_worktree
    build = {"kind": "build", "text": "compile error", "source": "gradle"}
    state.update(start_problems=[build], verify_cmd=[sys.executable, "-c", "\n".join([
        "import os",
        "d = 'build/reports/pluginVerifier/IU-263.1/plugins/p/1'",
        "os.makedirs(d, exist_ok=True)",
        "open(d + '/deprecated-usages.txt', 'w').write('use A\\n')"])])
    update = nodes.verify(state)
    assert [p["text"] for p in update["start_problems"]] == ["compile error", "use A"]
    assert "start_problems" not in nodes.verify({**state, **update})  # set once it has notices


def test_a_clean_build_without_a_target_report_escalates(branch_worktree):
    state, wt = branch_worktree
    state["verify_cmd"] = [sys.executable, "-c", "pass"]  # exit 0, but no report for 263.1
    state = {**state, **nodes.verify(state)}
    assert [p["kind"] for p in state["problems"]] == ["unverified"]
    assert routes.after_verify(state) == "escalate"  # attempts left, none spent on it
