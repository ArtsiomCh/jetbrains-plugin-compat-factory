from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from unittest.mock import Mock

import pytest

from factory import agents, nodes, providers, routes
from factory.graph import Runner
from factory.orchestration.decisions import Boundary
from factory.orchestration.review import Assessment, Checks, Evidence, ReviewRound, Verdict
from factory.orchestration.sessions import Turn


def verdict(*kinds):
    return dict(verdict="request_changes" if kinds else "approve", summary="private summary",
                concerns=[dict(kind=k, text="original " + k) for k in kinds])


def item(n, action="accepted", target=None):
    return dict(n=n, action=action, duplicate_of=target, reason="private reason")


def check(n, confirmed=True):
    return dict(n=n, confirmed=confirmed, reason="based on the diff")


def turn(answer):
    if isinstance(answer, str):
        return Turn(None, answer, {}, 0, False)
    return Turn(answer, "", {}, 0, False)


class Flow:
    def __init__(self, *replies, **updates):
        self.replies = iter(replies)
        self.calls = []
        roles = {providers.REVIEWER: "claude", providers.SECOND: "codex"}
        state = dict(auto_gate=True, verified_sha="a", build_ok=True, problems=[], agent_roles=roles)
        self.evidence = Evidence(Boundary("verify", "a", state | updates), [], "base", "branch diff")
        self.coordinator = Mock()
        self.reserve = Mock(return_value=True)
        self.round = ReviewRound(lambda: self.evidence, self.fresh, self.coordinator, timeout=7)

    @property
    def state(self):
        return self.evidence.at.state

    @contextmanager
    def fresh(self, spec, schema):
        reply = next(self.replies)
        if isinstance(reply, Exception):
            raise reply
        member = Mock()
        if callable(reply):
            member.turn.side_effect = reply
        else:
            member.turn.return_value = turn(reply)
        self.calls.append((spec, schema, member))
        yield member

    def start(self):
        update = self.round.start()
        self.state.update(update)
        self.evidence = replace(self.evidence, at=Boundary("review", "a", self.state))
        return routes.after_review(self.state)

    def classify(self, *items):
        self.coordinator.turn.return_value = turn(dict(items=list(items)))
        return self.round.classify()

    def revise(self, *statuses):
        answers = {str(n): dict(status=s, text=f"claim {n}") for n, s in enumerate(statuses, 1)}
        self.state.update(verified_sha="b", answers=answers, attempts=1)
        self.evidence = Evidence(Boundary("verify", "b", self.state), [], "a", "revision diff")

    def recheck(self):
        return self.round.recheck(self.reserve)


def revised(reply, **updates):
    f = Flow(verdict("correctness"), verdict("compatibility"), reply, **updates)
    assert f.start() == "fix"
    f.classify(item(2, "duplicate", 1), item(1))
    f.revise("fixed", "fixed")
    return f


def test_blind_formal_review_and_closed_recheck():
    f = revised(dict(items=[check(2, False), check(1)]))
    assert f.round.assess() == Assessment((1, 2), ())
    saved = deepcopy(f.state)
    assert [c.n for c in f.recheck()] == [1, 2]
    assert f.round.assess() == Assessment((2,), ())
    assert f.state == saved and not routes.open_concerns(f.state)
    assert [(s, t) for s, t, _ in f.calls] == [("claude", Verdict), ("codex", Verdict), ("claude", Checks)]
    first, second, focused = [m.turn.call_args.args[0] for _, _, m in f.calls]
    assert first == second and "branch diff" in first and "private summary" not in first
    assert "private reason" not in focused and "branch diff" not in focused
    for text in ("original correctness", "original compatibility", "claim 1", "claim 2", "revision diff"):
        assert text in focused
    with pytest.raises(ValueError, match="reserved"):
        f.recheck()
    f.reserve.assert_called_once()


@pytest.mark.parametrize("action", ["rejected", "defer", "escalate"])
@pytest.mark.parametrize("kind", routes.CONCERN_KINDS)
@pytest.mark.parametrize("status", routes.ANSWER_STATUSES)
def test_dispositions_cannot_erase_holds_or_promote_tests_to_holds(kind, action, status):
    f = Flow(verdict(kind), verdict())
    f.start()
    f.classify(item(1, action))
    f.revise(status)
    assert f.round.assess() == Assessment((1,) if kind in routes.HOLDING_KINDS else (),
                                          (1,) if action == "escalate" else ())
    with pytest.raises(ValueError, match="no accepted"):
        f.recheck()
    f.reserve.assert_not_called()


def test_mixed_kinds_do_not_inherit_confirmation_or_share_an_answer():
    f = Flow(verdict("tests", "compatibility"), verdict("correctness", "other"), dict(items=[check(1)]))
    f.start()
    f.classify(item(1), item(2, "duplicate", 1), item(3, "escalate"), item(4, "escalate"))
    f.revise("fixed", "declined", "unanswered", "declined")
    f.recheck()
    assert f.round.assess() == Assessment((2, 3), (3, 4))
    assert [c["n"] for c in routes.open_concerns(f.state)] == [2, 3]
    assert "claim 2" not in f.calls[-1][2].turn.call_args.args[0]


def test_local_gate_keeps_its_existing_authority():
    f = revised("timeout", auto_gate=False)
    assert routes.after_verify(f.state) == "human_gate"
    assert f.round.assess().held == ()
    f.state["decision"] = dict(action="reject")
    with pytest.raises(ValueError):
        f.recheck()


def test_exhausted_attempts_leave_unanswered_findings_open():
    f = Flow(verdict("correctness", "tests"), verdict(), attempts=5)
    assert f.start() == "open_pr"
    f.classify(item(1), item(2, "escalate"))
    assert f.round.assess() == Assessment((1,), (2,))
    assert f.state["answers"] is None and nodes.held_reason(f.state)


def test_reused_session_cannot_confirm_claims():
    f = revised("timeout")

    @contextmanager
    def reused(spec, response):
        yield f.calls[0][2]

    f.round.fresh = reused
    with pytest.raises(ValueError, match="failed recheck"):
        f.recheck()
    assert f.round.assess().held == (1, 2)
    f.calls[0][2].turn.assert_called_once()


def test_answer_change_during_successful_recheck_discards_all_confirmations():
    def mutate(*args, **kwargs):
        f.state["answers"]["1"]["text"] = "replaced"
        return turn(dict(items=[check(1), check(2)]))

    f = revised(mutate)
    with pytest.raises(ValueError, match="stale"):
        f.recheck()
    assert f.round.assess().held == (1, 2)


@pytest.mark.parametrize("response", ["timeout", OSError(), dict(items=[]), dict(items=[check(1)]),
                                      dict(items=[check(1), check(1)]), dict(items=[check(True), check(2)]),
                                      dict(items=[check(1), check(2), check(3)]),
                                      dict(items=[check(1), check(2) | {"kind": "other"}]),
                                      dict(items=[check(1, 1), check(2)])])
def test_failed_recheck_spends_reservation_and_holds_all(response):
    f = revised(response)
    with pytest.raises(ValueError):
        f.recheck()
    assert f.round.assess().held == (1, 2)
    with pytest.raises(ValueError, match="reserved"):
        f.recheck()
    f.reserve.assert_called_once()


def test_reservation_precedes_dispatch_and_cannot_change_evidence():
    f = revised(dict(items=[]))
    f.reserve.return_value = False
    with pytest.raises(ValueError, match="reserved"):
        f.recheck()
    assert len(f.calls) == 2
    f.reserve.side_effect = lambda: f.state["answers"]["1"].update(text="changed") or True
    with pytest.raises(ValueError, match="stale"):
        f.recheck()
    assert len(f.calls) == 2


@pytest.mark.parametrize("bad", [[], [item(1)], [item(1), item(1)], [item(1), item(3)],
                                 [item(1), item(2, "duplicate", 2)], [item(1), item(2, "duplicate", 3)],
                                 [item(1, "duplicate", 2), item(2, "duplicate", 1)],
                                 [item(1, "duplicate", 2), item(2, "accepted", 1)],
                                 [item(1), item(2) | {"kind": "tests"}], [item(1), item(2, "publish")],
                                 [item(1), item(2) | {"reason": " "}], [item(1), item(2) | {"reason": "a" * 501}],
                                 [item(True), item(2)], [item(1.0), item(2)], [item("1"), item(2)],
                                 [item(1), item(2, "duplicate", True)]])
def test_hostile_dispositions(bad):
    f = Flow(verdict("tests"), verdict("other"))
    f.start()
    with pytest.raises(ValueError):
        f.classify(*bad)


def test_no_duplicate_chains_even_across_reviewers():
    f = Flow(verdict("tests", "other"), verdict("correctness"))
    f.start()
    with pytest.raises(ValueError, match="duplicate"):
        f.classify(item(1), item(2, "duplicate", 1), item(3, "duplicate", 2))


@pytest.mark.parametrize("failure,auto,route", [("timeout", True, "escalate"),
                                                (agents.USAGE_LIMIT, True, "pause"),
                                                ("timeout", False, "human_gate"),
                                                (verdict() | {"verdict": "request_changes"}, True, "escalate")])
def test_required_failure_cannot_be_replaced(failure, auto, route):
    f = Flow(failure, verdict(), auto_gate=auto)
    assert f.start() == route and not routes.round_done(f.state)
    assert len(f.calls) == 1


def test_exact_diff_cap_reaches_both_reviewers():
    f = Flow(verdict(), verdict())
    diff = "x" * (agents.MAX_DIFF_CHARS - 1) + "!"
    f.evidence = replace(f.evidence, diff=diff)
    assert f.start() == "open_pr"
    assert [spec for spec, _, _ in f.calls] == ["claude", "codex"]
    assert all(diff in member.turn.call_args.args[0] for _, _, member in f.calls)


@pytest.mark.parametrize("auto,route", [(True, "escalate"), (False, "human_gate")])
@pytest.mark.parametrize("suffix", ["!", "\ndiff --git a/last b/last\n+unseen change"])
def test_oversized_diff_requires_human_review_before_dispatch(auto, route, suffix):
    f = Flow(verdict(), verdict(), auto_gate=auto)
    f.evidence = replace(f.evidence, diff="x" * agents.MAX_DIFF_CHARS + suffix)
    assert f.start() == route
    assert not f.calls and not f.state.get("review") and not routes.round_done(f.state)
    assert "human review required" in f.state["review_unavailable"]
    assert f.state["reviewer_limit"] is None
    with pytest.raises(ValueError, match="untrusted"):
        f.round.assess()


def test_focused_recheck_keeps_full_revision_beyond_formal_cap():
    f = revised(dict(items=[check(1), check(2)]))
    diff = "x" * agents.MAX_DIFF_CHARS + "revision tail"
    f.evidence = replace(f.evidence, diff=diff)
    f.recheck()
    assert diff in f.calls[-1][2].turn.call_args.args[0]


def test_optional_failure_is_skipped():
    f = Flow(verdict(), "timeout")
    assert f.start() == "open_pr"
    assert f.state["review"]["skipped"] and len(f.state["review"]["reviews"]) == 1
    assert f.classify() == ()
    f.coordinator.turn.assert_not_called()


@pytest.mark.parametrize("bump", [True, False])
def test_guards_only(bump):
    f = Flow()
    f.evidence = replace(f.evidence, diff="x" * (agents.MAX_DIFF_CHARS + 1))
    if bump:
        f.evidence = replace(f.evidence, bump_only=True)
    else:
        f.state["agent_roles"][providers.REVIEWER] = "none"
    assert f.start() == "open_pr" and f.state["review"]["guards_only"]
    assert not f.calls


def test_guards_precede_every_reviewer_and_the_bump_exception():
    f = Flow()
    f.evidence = replace(f.evidence, guards=[dict(kind="guard", text="blocked", source="diff")], bump_only=True)
    assert f.start() == "fix" and not f.calls and not routes.round_done(f.state)


@pytest.mark.parametrize("stage", ["required", "second", "classify", "recheck"])
def test_deep_change_during_turn_rejected_even_on_failure(stage):
    def mutate(*args, **kwargs):
        f.state["agent_roles"][providers.SECOND] = "none"
        return turn("timeout")

    f = Flow(mutate if stage == "required" else verdict("tests"), mutate if stage == "second" else verdict(), mutate)
    with pytest.raises(ValueError, match="stale"):
        f.start()
        if stage == "classify":
            f.coordinator.turn.side_effect = mutate
        f.classify(item(1))
        f.revise("fixed")
        f.recheck()


@pytest.mark.parametrize("changes", [dict(verified_sha="a"), dict(reviewed_sha="b"), dict(review_trusted=False),
                                     dict(auto_gate=False), dict(run_id="other"), dict(branch="other"),
                                     dict(build_ok=False), dict(out_of_time=True), dict(verify_only=True),
                                     dict(review_unavailable="failed"), dict(revised=True), dict(answers={}),
                                     dict(problems=[dict(kind="guard")]), dict(answers={"1": {}, "2": {}})])
def test_ineligible_revision(changes):
    f = revised("timeout")
    f.state.update(changes)
    with pytest.raises(ValueError):
        f.recheck()
    f.reserve.assert_not_called()


@pytest.mark.parametrize("changes", [dict(diff_from="other"), dict(diff=""), dict(guards=[dict(kind="guard")])])
def test_revision_requires_a_guarded_diff_from_reviewed_head(changes):
    f = revised("timeout")
    f.evidence = replace(f.evidence, **changes)
    with pytest.raises(ValueError):
        f.recheck()
    f.reserve.assert_not_called()


def test_same_head_does_not_support_a_claimed_fix():
    f = revised("timeout")
    f.state["verified_sha"] = "a"
    f.evidence = replace(f.evidence, at=Boundary("verify", "a", f.state))
    with pytest.raises(ValueError):
        f.recheck()
    assert f.round.assess().held == (1, 2)


def test_confirmation_expires_with_answers_diff_head_or_review():
    f = revised(dict(items=[check(1), check(2)]))
    f.recheck()
    assert not f.round.assess().held
    saved = deepcopy(f.evidence)
    f.state["answers"]["1"]["text"] = "new claim"
    assert f.round.assess().held == (1, 2)
    f.evidence = replace(saved, diff="changed")
    assert f.round.assess().held == (1, 2)
    f.evidence = replace(saved, at=Boundary("verify", "c", f.state | {"verified_sha": "c"}))
    assert f.round.assess().held == (1, 2)
    f.state["review"]["concerns"][0]["n"] = True
    with pytest.raises(ValueError, match="stale"):
        f.round.assess()


def test_cleanup_losing_progress_cannot_finish_or_recheck():
    f = revised("timeout", also_fix=["deprecated"], goal_count=0, goal_baseline=3)
    f.state["goal_count"] = 3
    assert routes.after_verify(f.state) == "cleanup_done"
    for call in (f.recheck, f.round.assess):
        with pytest.raises(ValueError):
            call()
    f.reserve.assert_not_called()


def test_no_activation(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("live call")

    for module, name in [(nodes, "review"), (nodes, "fix"), (nodes, "open_pr"), (agents, "run_reviewer")]:
        monkeypatch.setattr(module, name, forbidden)
    f = revised(dict(items=[check(1), check(2)]))
    f.recheck()
    assert not f.round.assess().held


def test_runner_still_uses_nodes_review(monkeypatch):
    live = Mock(return_value=nodes._round("a", dict(reviews=[], concerns=[], skipped=""), [], []))
    monkeypatch.setattr(nodes, "review", live)
    monkeypatch.setattr(ReviewRound, "start", lambda self: pytest.fail("offline review activated"))
    runner = Runner(Flow(orchestrator="codex", auto_gate=False, history=[], timeline=[]).state, "review")
    runner.run(log=lambda *args: None)
    live.assert_called_once()
    assert runner.step == "human_gate" and runner.state["reviewed_sha"] == "a"
