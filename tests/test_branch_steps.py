"""verify and review on a real git branch with a local bare remote; only the reviewer is faked."""
import json
import os
import sys
from pathlib import Path

import pytest

from factory import agents, nodes, routes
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
    (wt / "gradle.properties").write_text("pluginUntilBuild = 253.*\n")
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
    monkeypatch.setattr(nodes, "review_diff", lambda diff, st, commits, **k: seen.update(commits=commits, diff=diff)
                        or {"verdict": "approve", "concerns": [], "summary": ""})
    update = nodes.review(state)
    head = git(wt, "rev-parse", "--short", "HEAD").strip()
    assert seen["commits"] == f"commit {head}\nbump" and "gradle.properties" in seen["diff"]
    assert "platform_sources" not in update  # FACTORY_REVIEWER=none: guard checks need no sources


def test_a_bump_only_change_skips_the_model_review(branch_worktree, monkeypatch):
    state, wt = branch_worktree
    monkeypatch.setenv("FACTORY_REVIEWER", "codex:gpt-6.2-astra:high")
    monkeypatch.setattr(nodes, "platform_sources", lambda s: pytest.fail("no sources for a bump"))
    monkeypatch.setattr(agents, "_codex_review", lambda *a: pytest.fail("no model review for a bump"))
    review = nodes.review(state)["review"]
    assert review["verdict"] == "approve" and "version bump" in review["summary"]

    reviewed = []
    monkeypatch.setattr(nodes, "platform_sources", lambda s: {})
    monkeypatch.setattr(agents, "_codex_review", lambda *a: reviewed.append(1) or agents.Review(
        verdict="approve", summary="ok", stats="1k in"))
    assert nodes.review({**state, "attempts": 1})["review"]["verdict"] == "approve" and reviewed  # an agent ran
    (wt / "gradle.properties").write_text("pluginUntilBuild = 263.*\nkotlin.stdlib.default.dependency = false\n")
    git(wt, "commit", "-qam", "more than the bump, in the same file")
    update = nodes.review(state)
    assert len(reviewed) == 2
    assert update["history"][-1].splitlines()[:2] == ["Review of attempt 0: approve (0 concerns)", "Usage: 1k in"]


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


def test_review_verdict_stands_until_the_commits_or_reasons_change(branch_worktree, monkeypatch):
    state, wt = branch_worktree
    reviews = iter([{"verdict": "request_changes", "concerns": ["A.kt:1 wrong"], "summary": ""},
                    {"verdict": "approve", "concerns": [], "summary": ""},
                    {"verdict": "request_changes", "concerns": ["reason doesn't hold"], "summary": ""}])
    monkeypatch.setattr(nodes, "review_diff", lambda diff, st, commits, **k: next(reviews))
    state = {**state, **nodes.review(state)}
    again = nodes.review(state)  # a second look must not approve the rejected diff
    assert set(again) == {"history"} and "(request_changes) stands" in again["history"][0]
    (wt / "src" / "A.kt").write_text("val a = 2\n")
    git(wt, "commit", "-qam", "change")
    state = {**state, **nodes.review(state)}
    assert state["review"]["verdict"] == "approve"
    state["leftover_reasons"] = {"use A": "missing on 233"}  # a reason-only retry reaches the reviewer
    assert nodes.review(state)["review"]["verdict"] == "request_changes"


def test_a_re_review_sees_what_changed_since_a_rejection(branch_worktree, monkeypatch):
    state, wt = branch_worktree
    state["attempts"] = 1
    seen = []
    verdicts = iter([{"verdict": "request_changes", "concerns": ["A.kt:1 wrong"], "summary": "", "model_reviewed": True},
                     {"verdict": "request_changes", "concerns": ["still"], "summary": "", "model_reviewed": False},
                     {"verdict": "approve", "concerns": [], "summary": "", "model_reviewed": True},
                     {"verdict": "approve", "concerns": [], "summary": "", "model_reviewed": True}])
    monkeypatch.setattr(nodes, "review_diff", lambda diff, st, commits, previous=None, **k:
                        seen.append(previous) or next(verdicts))

    def commit(text):
        (wt / "src" / "A.kt").write_text(text)
        git(wt, "commit", "-qam", text)

    state = {**state, **nodes.review(state)}
    assert seen[-1] is None  # the first review sees the whole branch
    commit("val a = 2\n")
    state = {**state, **nodes.review(state)}
    assert seen[-1].concerns == ["A.kt:1 wrong"] and "+val a = 2" in seen[-1].since
    assert "gradle.properties" not in seen[-1].since and "gradle.properties" in seen[-1].files
    assert "src/A.kt" in seen[-1].touched and "gradle.properties" not in seen[-1].touched
    assert state["earlier_concerns"] == ["A.kt:1 wrong"]
    commit("val a = 3\n")  # the last verdict was the guards' alone: no model saw the branch then
    state = {**state, **nodes.review(state)}
    assert seen[-1] is None and state["earlier_concerns"] == []
    state["review"] = {"verdict": "request_changes", "concerns": ["x"], "model_reviewed": True}
    git(wt, "commit", "-q", "--amend", "-m", "rewritten")  # reviewed commit no longer in the branch
    nodes.review(state)
    assert seen[-1] is None and len(seen) == 4


def test_a_re_review_falls_back_to_a_full_one(branch_worktree, monkeypatch):
    state, wt = branch_worktree
    seen = []
    monkeypatch.setattr(nodes, "review_diff", lambda diff, st, commits, previous=None, **k:
                        seen.append(previous) or {"verdict": "request_changes", "concerns": ["c"], "summary": "",
                                                  "model_reviewed": True})
    state = {**state, "attempts": 1, **nodes.review({**state, "attempts": 1})}
    (wt / "src" / "Big.kt").write_text("x" * (nodes.MAX_DIFF_CHARS + 1))  # a cut re-review would judge part
    git(wt, "add", "-A")
    git(wt, "commit", "-qm", "big")
    state = {**state, **nodes.review(state)}
    assert seen[-1] is None
    git(wt, "checkout", "-q", "-b", "side", "main")  # a merge brings in commits that aren't the coder's
    (wt / "src" / "Other.kt").write_text("class Other\n")
    git(wt, "add", "-A")
    git(wt, "commit", "-qm", "upstream")
    git(wt, "checkout", "-q", "compat/263")
    git(wt, "merge", "-q", "--no-edit", "side")
    nodes.review(state)
    assert seen[-1] is None and len(seen) == 3


def _agent(write=None, stopped="", session="", commit=False, wrapped=False):
    def run(worktree, prompt, read_dirs=(), target_ide=None, wrap_up="", wrap_up_writes=()):
        msg_file = next(w for w in prompt.split() if w.startswith(".factory-commit-msg-"))
        (Path(worktree) / "src" / "A.kt").write_text("val a = 2\n")
        (Path(worktree) / "src" / "New.kt").write_text("class New\n")
        if write is not None:
            (Path(worktree) / msg_file).write_text(write)
        if commit:  # a coder with git access, as codex --full-auto has
            git(worktree, "add", "src")
            git(worktree, "commit", "-qm", "wip")
        return agents.AgentRun(1 if stopped else 0, "summary", stopped, session, "12 turns", wrapped)
    return run


@pytest.mark.parametrize("agent, recovered, committed", [
    (_agent("Guard the read\n\nCalled from the EDT, so it needs a read action."), None, True),
    (_agent("Guard the read\n\nwhy", stopped="turn limit", session="s"), None, False),    # capped
    (_agent("Guard the read\n\nwhy", stopped="error_during_execution"), None, False),     # failed mid-run
    (_agent("Guard the read\n\nwhy", stopped="timeout", commit=True), None, False),       # its own commit too
    (_agent(None, commit=True), None, False),                                            # own commit, no why
    (_agent("Guard the read\n\nwhy", commit=True), None, True),                          # folded into ours
    (_agent("Guard the read", session="s"), "Guard the read\n\nAsked again: why.", True),  # recovered
    (_agent(None, session="s"), "", False),                                              # recovery failed
    (_agent("Guard the read"), None, False),                                             # no session to ask
])
def test_fix_commits_only_finished_work_with_a_what_and_why(branch_worktree, monkeypatch, agent, recovered, committed):
    state, wt = branch_worktree
    before = git(wt, "rev-parse", "HEAD").strip()
    (wt / "build").mkdir()  # build output the repo doesn't ignore: a discard keeps it
    (wt / "build" / "report.txt").write_text("verified IU-263.1\n")
    monkeypatch.setattr(nodes, "run_coding_agent", agent)
    asked = []
    monkeypatch.setattr(nodes, "recover_commit_message", lambda w, s, diff: asked.append(diff) or recovered)
    update = nodes.fix(state)
    assert bool(asked) == (recovered is not None)
    assert asked == [] or "val a = 2" in asked[0]  # the staged diff
    head = git(wt, "rev-parse", "HEAD").strip()
    assert (head != before) == committed
    assert git(wt, "rev-list", "--count", f"{before}..HEAD").strip() == ("1" if committed else "0")
    assert git(wt, "status", "--porcelain", "--", "src") == ""  # nothing half-done left behind
    assert (wt / "build" / "report.txt").exists()
    log = next(h for h in update["history"] if h.startswith("Agent attempt 1:"))
    assert log.splitlines()[-1] == "Usage: 12 turns"  # off the first line, which the PR body shows
    if committed:
        message = git(wt, "log", "-1", "--format=%B").strip()
        assert message.splitlines()[0] == "Guard the read" and message.endswith("Factory-Attempt: 1")
        assert len([ln for ln in message.splitlines() if ln.strip()]) >= 3  # subject, why, trailer
    else:
        assert "discarded" in log and (wt / "src" / "A.kt").read_text() == "val a = 1\n"


@pytest.mark.parametrize("stopped, outcome", [
    ("", "committed after a turn-limit wrap-up: Guard the read"),
    ("timeout", "unfinished (turn limit, then the wrap-up: timeout), edits discarded"),
])
def test_fix_logs_a_wrap_up(branch_worktree, monkeypatch, stopped, outcome):
    state, wt = branch_worktree
    monkeypatch.setattr(nodes, "run_coding_agent", _agent("Guard the read\n\nwhy", stopped=stopped, wrapped=True))
    update = nodes.fix(state)
    assert any(h.startswith(f"Agent attempt 1: exit {1 if stopped else 0}, {outcome}") for h in update["history"])


def test_fix_logs_the_coders_tool_use(branch_worktree, monkeypatch, tmp_path):
    state, wt = branch_worktree
    sid = "0b1c2d3e-4f50-4a6b-8c7d-9e0f1a2b3c4d"
    session = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "projects" / "D--wt" / f"{sid}.jsonl"
    session.parent.mkdir(parents=True)
    session.write_text(json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "t1", "name": "Read", "input": {}}]}}) + "\n")
    monkeypatch.setenv("FACTORY_TRANSCRIPTS", str(tmp_path / "artifact"))
    monkeypatch.setattr(nodes, "run_coding_agent", _agent("Guard the read\n\nwhy", session=sid))
    log = next(h for h in nodes.fix(state)["history"] if h.startswith("Agent attempt 1:"))
    assert log.splitlines()[-2:] == ["Usage: 12 turns", "Tools: Read 1"]
    assert (tmp_path / "artifact" / "attempt-1" / f"{sid}.jsonl").exists()


def test_fix_keeps_edits_made_before_the_attempt(branch_worktree, monkeypatch):
    state, wt = branch_worktree
    (wt / "src" / "A.kt").write_text("val a = 3  // maintainer\n")
    (wt / "src" / "Note.kt").write_text("// maintainer\n")
    monkeypatch.setattr(nodes, "run_coding_agent", _agent("x\n\ny", stopped="turn limit"))
    update = nodes.fix(state)
    assert "Committed edits found in the worktree" in update["history"][1]
    assert (wt / "src" / "A.kt").read_text() == "val a = 3  // maintainer\n" and (wt / "src" / "Note.kt").exists()
    assert git(wt, "log", "-1", "--format=%s").startswith("Keep edits made in the worktree before agent attempt 1")


def test_bump_commit_says_what_and_why(branch_worktree):
    state, wt = branch_worktree
    (wt / "gradle.properties").write_text("pluginUntilBuild = 253.*\n")
    git(wt, "commit", "-qam", "older range")
    nodes.bump_versions(state)
    message = git(wt, "log", "-1", "--format=%B").strip()
    assert message.startswith("Widen compatibility to 2026.3 (263.1)\n\npluginUntilBuild 253.* -> 263.*\n\nSo ")


def test_a_clean_build_without_a_target_report_escalates(branch_worktree):
    state, wt = branch_worktree
    state["verify_cmd"] = [sys.executable, "-c", "pass"]  # exit 0, but no report for 263.1
    state = {**state, **nodes.verify(state)}
    assert [p["kind"] for p in state["problems"]] == ["unverified"]
    assert routes.after_verify(state) == "escalate"  # attempts left, none spent on it
