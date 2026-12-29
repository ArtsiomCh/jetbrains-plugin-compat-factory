"""Representative scripted outcomes with and without coordination, not historical replays."""
from pathlib import Path

import pytest

from factory import gradle_bound, graph, nodes, pause, providers, publish
from factory.graph import Runner
from factory.orchestration import runtime
from test_runtime import Script


BASE, FIX = "a" * 40, "b" * 40


@pytest.fixture(params=[False, True], ids=["python", "injected"])
def start(request, tmp_path, monkeypatch):
    monkeypatch.setattr(Runner, "check", lambda self, **kwargs: None)
    monkeypatch.setattr(graph, "worktree_edits", lambda wt: False)
    monkeypatch.setattr(runtime, "branch_guards", lambda *args: [])
    monkeypatch.setattr(runtime, "sh_stdout", lambda cmd, **kwargs: cmd[-1] + " diff")
    monkeypatch.setattr(nodes, "sh", lambda *args, **kwargs: (0, ""))
    monkeypatch.setattr(gradle_bound, "_script_at", lambda repo, ref: "")
    monkeypatch.setattr(publish, "execute", lambda *args, **kwargs: pytest.fail("live publication"))

    def begin(*turns, head=BASE, problems=(), concern=None, limited=False, **state):
        initial = dict(worktree="wt", pinned_base="0" * 40, target_build="263.1", target_version="2026.3.1",
                       branch="compat/263.1", auto_gate=True, orchestrator="codex",
                       agent_roles={providers.REVIEWER: "claude"}, intent_file=str(tmp_path / f"{head}.json"))
        runner = Runner(initial | state, "verify", head=head, sessions=Script(*turns) if request.param else None)
        monkeypatch.setattr(nodes, "head_sha", lambda wt: runner.head)

        def verify(s):
            findings = list(problems) if runner.head == BASE else []
            goal = nodes.goal_progress(s, len(findings), runner.head) if s.get("also_fix") else {}
            return dict(build_ok=True, problems=findings, verified_sha=runner.head, **goal)

        def fix(s):
            if s.get("revised"):
                assert s["decision"]["note"] == "Remove compiler artifact"
            attempt = s.get("attempts", 0) + 1
            s["_reserve"](attempt, attempt - 1)
            assert runner.head == BASE
            answers = {"1": dict(status="fixed", text="corrected")} if s.get("review") and concern else None
            return dict(attempts=attempt, charged_attempts=attempt, attempt_result="committed",
                        timeline=[{"origin": {"commit": FIX}}], answers=answers, decision={})

        def review(s):
            if limited:
                return dict(review_unavailable="quota", reviewer_limit=dict(cli="claude", resets_at=1000))
            findings = [dict(n=1, reviewer="claude", **concern)] if concern else []
            reviewer = dict(role="required", reviewer="claude", verdict="request_changes" if findings else "approve",
                            summary="Review complete")
            return nodes._round(runner.head, dict(reviews=[reviewer], concerns=findings), [], [])

        monkeypatch.setattr(nodes, "verify", verify)
        monkeypatch.setattr(nodes, "fix", fix)
        monkeypatch.setattr(nodes, "review", review)
        runner.run()
        return runner

    return begin


def outcome(runner, attempts, head, calls, recorded=None):
    assert runner.step == "end" and runner.state["status"] == publish.PENDING
    assert runner.state.get("attempts", 0) == runner.state.get("charged_attempts", 0) == attempts
    if runner.sessions is not None:
        assert len(runner.sessions.calls) == calls
        assert not runner.state["coordination"].get("disabled")
        assert not runner.state["limits"]["corrected"]
    else:
        assert "coordination" not in runner.state
    intent = publish.load(recorded or runner.state["intent_file"])
    assert intent.sha == runner.state["verified_sha"] == runner.head == head
    assert intent.attempts == attempts
    return intent


def test_cleanup_pauses_and_resumes_same_draft(start, monkeypatch):
    # docs/case-study.md:103-109, reviewer quota after removing both deprecated calls.
    monkeypatch.setattr(pause, "now", lambda: 900)
    usages = [dict(kind="deprecated", text=name) for name in ("filter", "click")]
    first = start("implement", "review", also_fix=["deprecated"], problems=usages,
                  branch="compat-cleanup/263.1", limited=True)
    draft = outcome(first, 1, FIX, 2)
    assert draft.kind == "pr" and draft.draft and draft.label == pause.LABEL and not draft.held
    pr = dict(number=3, url="https://example.org/pull/3", headRefOid=draft.sha, body=draft.body,
              baseRefName="main", headRefName=draft.branch)
    restored = nodes._resume_update(pr, "main", 1100, False)
    assert restored["goal_baseline"] == 2 and restored["goal_count"] == 0
    resumed = start("review", "finish", head=draft.sha, **restored)
    final = outcome(resumed, 1, FIX, 2)
    assert final.kind == "resumed" and final.number == 3 and final.lease == draft.sha
    assert final.ready and not final.held and final.block is None


def test_narrow_compatibility_fix(start):
    # docs/case-study.md:114-130, a missing default method on the oldest supported build.
    problem = dict(kind="compatibility", text="Missing interface default method")
    runner = start("implement", "review", "finish", problems=[problem])
    intent = outcome(runner, 1, FIX, 3)
    assert runner.state["reviewed_sha"] == FIX
    assert intent.kind == "pr" and publish.is_ready(intent) and not intent.held


@pytest.mark.parametrize("action", ["approve", "reject"])
def test_human_revision_returns_to_gate(start, action):
    # README.md:9-17, the maintainer spotted a compiler artifact after review.
    runner = start("review", "finish", "finish", auto_gate=False)
    path = Path(runner.state["intent_file"])
    assert runner.step == "human_gate" and not path.exists()
    runner.run(dict(action="revise", note="Remove compiler artifact"))
    assert runner.step == "human_gate" and not path.exists()
    assert runner.state["reviewed_sha"] == BASE and runner.state["verified_sha"] == FIX
    runner.run(dict(action=action))
    if action == "reject":
        assert runner.step == "end" and runner.state["status"] == "rejected" and not path.exists()
    else:
        assert publish.is_ready(outcome(runner, 1, FIX, 3))


def test_clean_unchanged_build_records_checked_tag(start):
    intent = outcome(start(has_changes=False), 0, BASE, 0)
    assert intent.kind == "tag" and intent.tag == "compat-checked/263.1"


def test_missing_verification_escalates_without_worker(start):
    runner = start(problems=[dict(kind="unverified", text="Target missing from verifier coverage")])
    intent = outcome(runner, 0, BASE, 0)
    assert intent.kind == "pr" and intent.draft and not intent.held and not intent.label


@pytest.mark.parametrize("kind,confirmed,compute,requires_hold", [
    ("correctness", False, False, True), ("correctness", False, True, True),
    ("compatibility", False, True, True),
    ("compatibility", True, False, False), ("compatibility", True, True, True),
    ("tests", False, True, False), ("other", False, True, False),
])
def test_revision_confirmation_policy(start, tmp_path, monkeypatch, kind, confirmed, compute, requires_hold):
    path = tmp_path / "publication.json"

    def record(intent, lease):
        publish.record(intent, path)
        return dict(status=publish.PENDING)

    monkeypatch.setattr(publish, "ready_issues", lambda *args: [])
    monkeypatch.setattr(publish, "execute", record)
    dispositions = dict(items=[dict(n=1, action="accepted", reason="valid", duplicate_of=None)])
    checks = dict(items=[dict(n=1, confirmed=confirmed, reason="checked")])
    runner = start("review", dispositions, "revise", *([] if compute else [checks]), "finish",
                   concern=dict(kind=kind, text="issue"),
                   intent_file=str(path) if compute else "")
    intent = outcome(runner, 1, FIX, 4 if compute else 5, path)
    assert runner.state["reviewed_sha"] == BASE
    assert runner.state["answers"]["1"]["status"] == "fixed"
    # Confirmation can clear the local hold, but a compute job cannot attest to its own proof.
    if runner.sessions is not None:
        assert runner.state["limits"]["spent"] == (not compute)
        assert bool(runner.state["coordination"].get("confirmation")) == (confirmed and not compute)
        assert bool(intent.evidence) == (compute and requires_hold)
    held = runner.sessions is not None and requires_hold
    assert intent.kind == "pr" and intent.draft == intent.held == held
    assert publish.is_ready(intent) == (not held)
