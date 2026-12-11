"""The CI job's time guard: no phase starts that can't finish before GitHub kills the job."""
import time

import pytest

from factory import agents, budget, nodes, pause, publish, routes
from factory.repo_ops import TIMEOUT_RC


def minutes_left(monkeypatch, minutes: float):
    monkeypatch.setenv(budget.DEADLINE_ENV, str(int(time.time() + minutes * 60)))


def test_no_deadline_no_limit():
    assert budget.left() is None and budget.enough(10**9) and budget.cap(600, 300) == 600


def test_cap_leaves_the_reserve(monkeypatch):
    minutes_left(monkeypatch, 100)
    assert 39 * 60 <= budget.cap(agents.AGENT_TIMEOUT, 60 * 60) <= 40 * 60
    minutes_left(monkeypatch, 20)
    assert budget.cap(600, 30 * 60) == 0 and not budget.enough(30 * 60)


@pytest.fixture
def no_git(monkeypatch):
    monkeypatch.setattr(nodes, "_work_to_ship", lambda s: True)
    monkeypatch.setattr(nodes, "platform_sources", lambda s: {})
    monkeypatch.setattr(nodes, "commit_all", lambda wt, msg: False)


def test_an_attempt_that_cant_finish_isnt_started(monkeypatch, no_git):
    minutes_left(monkeypatch, 60)  # under 15 min of coding + message + verify + review + publish
    monkeypatch.setattr(nodes, "run_coding_agent", lambda *a, **k: pytest.fail("no attempt"))
    update = nodes.fix({"worktree": ".", "attempts": 2, "decision": {"note": "keep"}})
    assert update["out_of_time"] and "attempts" not in update and "decision" not in update
    assert "before agent attempt 3" in update["history"][-1]
    state = {"auto_gate": True, "attempts": 2, **update}
    assert routes.after_fix(state) == "pause"
    assert routes.after_fix({**state, "work_to_ship": False}) == "out_of_time"
    assert routes.after_fix({**state, "resume": {"number": 7}, "work_to_ship": False}) == "hand_over"


def test_an_attempt_gets_what_the_job_has_left(monkeypatch, no_git):
    minutes_left(monkeypatch, 100)
    seen = {}

    def agent(*a, timeout=None, **k):
        seen["timeout"] = timeout
        return agents.AgentRun(0, "", "", "", "")

    monkeypatch.setattr(nodes, "run_coding_agent", agent)
    monkeypatch.setattr(nodes, "head_sha", lambda wt: "h")
    monkeypatch.setattr(nodes, "stage_all", lambda wt: False)
    nodes.fix({"worktree": ".", "target_build": "263.1", "target_version": "2026.3"})
    assert 39 * 60 <= seen["timeout"] <= 40 * 60  # 100 min - (5 + 15 + 30 + 10)


def test_a_verify_cut_by_the_deadline_is_time_not_a_build_failure(monkeypatch, tmp_path):
    monkeypatch.setattr(nodes, "_work_to_ship", lambda s: True)
    minutes_left(monkeypatch, 12)  # under 5 min left after the publish reserve
    state = {"worktree": str(tmp_path), "verify_cmd": ["x"], "target_build": "263.1"}
    assert nodes.verify(state)["out_of_time"]
    minutes_left(monkeypatch, 40)
    monkeypatch.setattr(nodes, "sh", lambda cmd, timeout, **k: (TIMEOUT_RC, f"[timed out after {timeout} s]"))
    update = nodes.verify(state)
    assert update["out_of_time"] and "during the verify" in update["history"][0] and "problems" not in update


def test_a_verify_that_exits_124_itself_is_a_build_failure(monkeypatch, tmp_path):
    minutes_left(monkeypatch, 40)
    monkeypatch.setattr(nodes, "sh", lambda cmd, timeout, **k: (TIMEOUT_RC, "my own timeout wrapper gave up"))
    monkeypatch.setattr(nodes, "head_sha", lambda wt: "h")
    monkeypatch.setattr(nodes, "commits_ahead", lambda wt, b: 1)
    update = nodes.verify({"worktree": str(tmp_path), "verify_cmd": ["x"], "target_build": "263.1", "base_branch": "main"})
    assert "out_of_time" not in update and update["build_ok"] is False


def test_an_attempt_cut_at_the_deadline_isnt_counted(monkeypatch, no_git, tmp_path):
    minutes_left(monkeypatch, 100)  # the attempt gets 40 min, under its own 70
    monkeypatch.setattr(nodes, "run_coding_agent", lambda *a, **k: agents.AgentRun(124, "", "timeout"))
    monkeypatch.setattr(nodes, "head_sha", lambda wt: "h")
    saved = []
    monkeypatch.setattr(nodes, "_save_edits", lambda wt, n: saved.append(n) or " (kept)")
    monkeypatch.setattr(nodes, "discard_changes", lambda wt: None)
    update = nodes.fix({"worktree": ".", "attempts": 1, "target_build": "263.1", "target_version": "2026.3"})
    assert update["out_of_time"] and "attempts" not in update and saved == [2]
    assert any("cut at the job's deadline, edits discarded (kept)" in h for h in update["history"])


def test_spent_attempts_pause_even_on_a_bump_only_branch():
    """Starting over each night would repeat a build too hard for one job forever."""
    state = {"auto_gate": True, "out_of_time": True, "work_to_ship": False, "has_changes": True, "attempts": 4}
    assert routes.after_verify(state) == "pause"
    assert routes.after_verify({**state, "attempts": 0}) == "out_of_time"
    assert routes.after_verify({**state, "has_changes": False}) == "out_of_time"  # no commit: no PR to open


def test_a_review_that_cant_finish_isnt_started(monkeypatch, tmp_path):
    monkeypatch.setenv("FACTORY_REVIEWER", "codex:gpt-6.2-astra:high")
    monkeypatch.setattr(nodes, "_work_to_ship", lambda s: True)
    monkeypatch.setattr(nodes, "head_sha", lambda wt: "h")
    monkeypatch.setattr(nodes, "_is_factory_bump", lambda s, b: False)
    monkeypatch.setattr(nodes, "_previous_review", lambda s, b: None)
    monkeypatch.setattr(nodes, "sh", lambda cmd, **k: (0, "diff --git a/A.kt b/A.kt\n+val a = 2\n"))
    monkeypatch.setattr(nodes, "sh_stdout", lambda cmd, **k: " A.kt | 2 +-")
    monkeypatch.setattr(nodes, "added_paths", lambda wt, range_: [])
    monkeypatch.setattr(nodes, "platform_sources", lambda s: {})
    monkeypatch.setattr(nodes, "review_diff", lambda *a, **k: pytest.fail("no review"))
    minutes_left(monkeypatch, 30)
    update = nodes.review({"worktree": str(tmp_path), "attempts": 1, "auto_gate": True})
    assert update["out_of_time"] and "review" not in update
    assert routes.after_review({"auto_gate": True, **update}) == "pause"


def test_a_time_pause_says_so(monkeypatch):
    monkeypatch.setattr(nodes, "head_sha", lambda wt: "c" * 40)
    monkeypatch.setattr(publish, "add_label", lambda *a, **k: None)
    monkeypatch.setattr(publish, "update_pr", lambda *a, **k: None)
    opened = []
    monkeypatch.setattr(publish, "_push_and_pr", lambda i, lease=None: opened.append(i.body) or "https://x/pull/4")
    state = {"worktree": ".", "branch": "compat/263.1", "base_branch": "main", "target_build": "263.1",
             "target_version": "2026.3", "attempts": 2, "out_of_time": True, "work_to_ship": True, "history": [],
             "verified_sha": "b" * 40}
    update = nodes.pause(state)
    assert update["status"] == "paused" and opened[0].startswith(f"Paused: {budget.REASON}.")
    assert "latest commit isn't verified" in opened[0] and "from bbbbbbb" in opened[0]
    p = pause.parse(opened[0])
    assert (p.role, p.cli, p.attempts) == ("time", "", 2)
    assert nodes.out_of_time({})["status"] == "out_of_time"
