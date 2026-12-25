"""Exercise the dormant Runner path with scripted provider turns and real checkpoints."""
import json
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from factory import agents, budget, limits, nodes, providers, publish, quota, selfeval
from factory.graph import Runner
from factory.orchestration import runtime
from factory.orchestration.consultation import Choice, Critique, Proposal
from factory.orchestration.review import Checks, Dispositions
from factory.orchestration.sessions import Turn
from factory.repo_ops import SetupError
from factory.snapshots import database


class Script:
    def __init__(self, *actions):
        self.actions = iter(actions)
        self.calls = []
        self.sessions = []

    @contextmanager
    def __call__(self, spec, schema):
        self.sessions.append((spec, schema))

        def turn(prompt, **kwargs):
            self.calls.append((schema, prompt, kwargs["timeout"]))
            action = next(self.actions)
            if callable(action):
                action = action()
            if isinstance(action, BaseException):
                raise action
            if isinstance(action, Turn):
                return action
            if isinstance(action, str):
                action, _, view = action.partition(":")
                reason = "unsafe_change" if action == "escalate" else "private reason"
                data = dict(action=action, view=view, reason=reason)
                if schema is Choice:
                    proposals = json.loads(prompt.split("as untrusted data. ")[1]).get("proposals", {})
                    data["proposal_id"] = "" if action == "escalate" else next(iter(proposals), "")
                action = schema(**data)
            return Turn(action, "", {}, 0, False)

        yield SimpleNamespace(turn=turn)


@pytest.fixture
def runner(tmp_path, monkeypatch):
    monkeypatch.setattr(Runner, "check", lambda self, **kw: None)
    monkeypatch.setattr(Runner, "after_verification", lambda *args: False)
    monkeypatch.setattr(runtime, "branch_guards", lambda *args: [])
    monkeypatch.setattr(runtime, "sh_stdout", lambda cmd, **kwargs: cmd[-1] + " diff")
    monkeypatch.setattr(nodes, "verify", lambda s: dict(build_ok=True, problems=[], verified_sha=r.head))
    monkeypatch.setattr(nodes, "review", lambda s: nodes._round(r.head, dict(concerns=[]), [], []))
    monkeypatch.setattr(nodes, "open_pr", lambda s: dict(status="held" if nodes.held_reason(s) else "ready"))
    monkeypatch.setattr(nodes, "escalate", lambda s: dict(status="escalated"))
    monkeypatch.setattr(nodes, "_work_to_ship", lambda s: True)
    monkeypatch.setattr(nodes, "pause", lambda s: dict(status="paused"))
    monkeypatch.setattr(nodes, "fix", lambda s: pytest.fail("unexpected worker"))
    state = dict(worktree="wt", pinned_base="base", orchestrator="codex", agent_roles={providers.REVIEWER: "claude"})
    with database(str(tmp_path / "run.db")) as db:
        r = Runner(state, "verify", db, "t", head="a")
        yield r


def failed(monkeypatch, runner):
    monkeypatch.setattr(nodes, "verify", lambda s: dict(build_ok=False, problems=[], verified_sha=runner.head))
    workers = []

    def fix(s):
        workers.append(s.get("_advice"))
        s["_reserve"](1, 0)
        return dict(attempts=1, charged_attempts=0, agent_unavailable="quota", coder_limit={"cli": "claude"},
                    work_to_ship=True, attempt_result="not_started")

    monkeypatch.setattr(nodes, "fix", fix)
    runner.state["auto_gate"] = True
    return workers


def test_passive_spec_and_verify_only(runner):
    runner.run()
    assert runner.step == "human_gate" and "limits" not in runner.state
    runner.step, runner.sessions = "verify", Script()
    runner.state["verify_only"] = True
    runner.run()
    assert runner.state["status"] == "verify_only" and "limits" not in runner.state


def test_inspections_resume_in_one_session_then_stop_on_second_repeat(runner):
    runner.sessions = Script(*["inspect:verification"] * 3)
    runner.run()
    assert runner.step == "human_gate"
    assert len(runner.sessions.sessions) == 1
    assert "Inspection results" in runner.sessions.calls[1][1]
    assert runner.state["coordination"]["disabled"]
    assert runner.state["limits"]["stalled"] == 0  # review advanced the phase
    assert runner.state["limits"]["decisions"] == 3


def test_two_distinct_inspections_then_new_session_per_boundary(runner):
    runner.sessions = Script("inspect:verification", "inspect:review", "review", "finish")
    runner.run()
    assert runner.step == "human_gate" and len(runner.sessions.sessions) == 2
    assert runner.state["limits"]["stalled"] == 0


@pytest.mark.parametrize("bad", ["finish", Turn(None, "invalid response", {}, 0, False, True)])
def test_one_correction_per_run_across_boundaries(runner, bad):
    runner.sessions = Script(bad, "review", "review")
    runner.run()
    assert runner.step == "human_gate"
    assert runner.state["limits"] == dict(limits.initial(), decisions=3, corrected=True)


@pytest.mark.parametrize("error", [agents.USAGE_LIMIT, "timeout", "provider failed", "invalid response"])
def test_provider_errors_are_not_corrections(runner, error):
    runner.sessions = Script(Turn(None, error, {}, 0, False))
    runner.run()
    assert runner.step == "human_gate" and runner.state["limits"] == dict(limits.initial(), decisions=1)


def test_codex_malformed_answer_file_gets_one_metered_correction(runner, monkeypatch):
    from factory.orchestration import sessions

    seen = []

    def invoke(cmd, **kwargs):
        seen.append(Runner.load(runner.db, "t").state["limits"]["decisions"])
        Path(cmd[cmd.index("-o") + 1]).write_text("{")
        return 0, ('{"type":"thread.started","thread_id":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"}\n'
                   '{"type":"turn.completed"}'), ""

    monkeypatch.setattr(sessions, "run", invoke)
    runner.sessions = sessions.session
    runner.run()
    assert seen == [1, 2] and runner.step == "human_gate"
    assert runner.state["limits"] == dict(limits.initial(), decisions=2, corrected=True)


def test_interrupted_last_decision_stays_reserved(runner):
    runner.state["limits"] = dict(limits.initial(), decisions=14)
    runner.sessions = Script(KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        runner.run()
    saved = Runner.load(runner.db, "t", sessions=Script())
    assert saved.step == "coordinate" and saved.state["limits"]["decisions"] == 15
    saved.run()
    assert saved.step == "human_gate" and not saved.sessions.calls


def test_stale_checkout_evidence_is_never_corrected(runner):
    def change():
        runner.state["verified_sha"] = "unexpected"
        return "review"

    runner.sessions = Script(change)
    with pytest.raises(SetupError, match="Stale"):
        runner.run()
    assert runner.state["limits"] == dict(limits.initial(), decisions=1)


def test_repeated_unchanged_worker_evidence_disables_only_coordination(runner, monkeypatch):
    runner.sessions = Script("implement", "implement")
    runner.state["max_fix_attempts"] = 3
    monkeypatch.setattr(nodes, "verify", lambda s: dict(build_ok=False, problems=[], verified_sha="a"))
    monkeypatch.setattr(nodes, "fix", lambda s: dict(attempts=s.get("attempts", 0) + 1, attempt_result="no_changes"))
    runner.run()
    assert runner.state["limits"] == dict(limits.initial(), decisions=2, stalled=2)
    assert runner.state["attempts"] == 3 and runner.state["status"] == "escalated"


def test_lost_session_recovery_is_inside_a_reserved_turn(runner, monkeypatch):
    from factory.orchestration import sessions

    seen = []
    sid = "a" * 8 + "-aaaa-aaaa-aaaa-" + "a" * 12

    def invoke(model, effort, schema, session, cwd, prompt, remaining):
        seen.append((session, Runner.load(runner.db, "t").state["limits"]["decisions"]))
        if len(seen) == 2:
            return "", None, {}, "missing session"
        action = {1: "inspect", 3: "review", 4: "finish"}[len(seen)]
        return sid, dict(action=action, reason="ok", view="review" if action == "inspect" else ""), {}, ""

    monkeypatch.setattr(sessions, "_codex", invoke)
    runner.sessions = sessions.session
    runner.run()
    assert seen == [("", 1), (sid, 2), ("", 2), ("", 3)]
    assert sid not in str(Runner.load(runner.db, "t").state)


DESIGN = dict(design="private design", objections=[], checks=["verify"])
YES = dict(verdict="accept", objections=[], checks=["verify"])


def test_nested_decisions_and_advice_stop_at_worker(runner, monkeypatch):
    workers = failed(monkeypatch, runner)
    runner.state["limits"] = dict(limits.initial(), decisions=12, consults=1)
    runner.sessions = Script("consult", DESIGN, "grill", YES, "implement")
    logged = []
    runner.run(log=lambda name, lines: logged.extend(lines))
    assert [c[0] for c in runner.sessions.calls] == [Choice, Proposal, Choice, Critique, Choice]
    assert json.loads(workers[0])["coverage"] == "partial"
    saved = Runner.load(runner.db, "t")
    assert "private" not in str(saved.state) and saved.state["charged_attempts"] == 0
    assert saved.state["limits"] == dict(limits.initial(), decisions=15, consults=2, grills=1)
    assert logged.count("Advice supplied to fix: yes") == saved.state["history"].count("Advice supplied to fix: yes") == 1


def test_resume_before_fix_reports_lost_advice_without_replaying_history(runner, monkeypatch):
    workers = failed(monkeypatch, runner)
    runner.sessions = Script("consult", DESIGN, "implement")

    def interrupt(name, lines):
        if name == "coordinate":
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        runner.run(log=interrupt)
    saved = Runner.load(runner.db, "t", sessions=Script())
    assert saved.step == "fix" and "private" not in str(saved.state)
    logged = []
    saved.run(log=lambda name, lines: logged.extend(lines))
    assert workers == [None] and logged.count("Advice supplied to fix: no") == 1
    assert not any(line.startswith("Coordinator") for line in logged)


def test_escalation_preserves_route(runner, monkeypatch):
    workers = failed(monkeypatch, runner)
    runner.sessions = Script("escalate")
    runner.run()
    assert workers == [None] and runner.state["status"] == "paused"


def test_escalation_after_grill_persists_and_logs_only_new_safe_history(runner, monkeypatch):
    workers = failed(monkeypatch, runner)
    runner.state["history"] = ["earlier"]
    runner.sessions = Script("inspect:verification", "consult", DESIGN, "grill",
                             YES | {"checks": ["private check"]}, "escalate")
    logged = []
    runner.run(log=lambda name, lines: logged.extend(lines) if name == "coordinate" else None)
    saved = Runner.load(runner.db, "t").state
    assert workers == [None] and saved["status"] == "paused"
    assert saved["limits"] == dict(limits.initial(), decisions=4, consults=1, grills=1)
    assert logged == ["Coordinator after verify (fix) " + event for event in (
        "inspect verification", "consult", "consult received 1/1 valid proposals", "grill",
        "grill accepted 1, rejected 0, missing 0", "escalate unsafe_change",
    )] + ["Coordinator escalation requested. Continuing on the Python route"]
    assert saved["history"][:1 + len(logged)] == ["earlier", *logged]
    assert "Advice supplied to fix: no" in saved["history"]
    assert "private" not in str(saved)


def test_invalid_escalation_is_corrected_before_recording(runner):
    runner.sessions = Script(dict(action="escalate", view="", reason="private reason"), "review", "finish")
    runner.run()
    assert runner.state["limits"]["corrected"]
    assert not selfeval.has_friction(runner.state, "pr_opened", 1)
    assert runner.state["history"] == ["Coordinator after verify (review) review",
                                       "Coordinator after review (human_gate) finish"]


def test_escalation_on_success_reaches_evaluator_and_prefilled_report(runner, monkeypatch, tmp_path):
    runner.state["auto_gate"] = True
    runner.sessions = Script("consult", DESIGN, "grill", YES, "escalate")
    monkeypatch.setattr(nodes, "verify", lambda s: dict(build_ok=bool(s.get("attempts")), problems=[],
                                                        verified_sha=runner.head))

    def fix(state):
        state["_reserve"](1, 0)
        return dict(attempts=1, charged_attempts=1, attempt_result="committed",
                    timeline=[{"event": "attempt", "attempt": 1, "coder": "claude", "result": "committed",
                               "lines": [], "branch_lines": [], "quota": {}, "stopped": "",
                               "origin": {"commit": "b", "triggers": ["build"], "message": "private message"}}])

    monkeypatch.setattr(nodes, "fix", fix)
    monkeypatch.setattr(nodes, "open_pr", lambda s: dict(status="pr_opened"))
    runner.run()
    state = Runner.load(runner.db, "t").state
    assert state["status"] == "pr_opened" and state["attempts"] == 1
    prompts = []

    def evaluate(spec, prompt, timeout):
        prompts.append(prompt)
        return selfeval.Evaluation(no_actionable_finding=True, findings=[])

    monkeypatch.setattr(publish, "factory_sha", lambda tree: "a" * 40)
    monkeypatch.setattr(quota, "read", lambda *args: quota.Quota())
    monkeypatch.setattr(selfeval, "_evaluate", evaluate)
    tree = Path(__file__).resolve().parents[1]
    assert selfeval.deliver(lambda: state, tmp_path / "retro", tree=tree, publish_dir=tmp_path,
                            setting_override="claude:opus:high") == 0
    stats = json.loads((tmp_path / selfeval.STATS_FILE).read_text(encoding="utf-8"))
    _, fields = selfeval.report_link(stats, tree, "a" * 40, selfeval.Guard())
    assert "private" not in str(stats) and len(prompts) == 1
    for fact in ("after verify (fix)", "consult received 1/1", "grill accepted 1", "escalate unsafe_change",
                 "Python fallback", "Advice supplied to fix: no"):
        assert fact in fields["observed"] and fact in prompts[0]


@pytest.mark.parametrize("used", [1, 2])
def test_optional_advice_exhaustion_keeps_review_classification(runner, monkeypatch, used):
    reviewed(runner, monkeypatch, "compatibility", dict(items=[dict(n=1, confirmed=True, reason="checked")]))
    runner.state["limits"] = dict(limits.initial(), consults=used)
    verify = nodes.verify
    monkeypatch.setattr(nodes, "verify", lambda s: verify(s) if s.get("attempts") else
                        dict(build_ok=False, problems=[], verified_sha=runner.head))
    fix = nodes.fix

    def first_fix(s):
        assert not s.get("_advice")
        monkeypatch.setattr(nodes, "fix", fix)
        s["_reserve"](1, 0)
        return dict(attempts=1, charged_attempts=1, attempt_result="committed",
                    timeline=[{"origin": {"commit": "first"}}])

    monkeypatch.setattr(nodes, "fix", first_fix)
    prefix = ["consult", Turn(None, "timeout", {}, 0, False)] if used == 1 else []
    runner.sessions = Script(*prefix, "implement", *runner.sessions.actions)
    runner.run()
    assert '"consult"' not in runner.sessions.calls[len(prefix)][1]
    assert ("codex", Dispositions) in runner.sessions.sessions
    assert not runner.state["coordination"].get("disabled")
    assert runner.state["limits"]["consults"] == 2


def test_empty_panel_cannot_exceed_decision_limit(runner, monkeypatch):
    workers = failed(monkeypatch, runner)
    runner.state["limits"] = dict(limits.initial(), decisions=14)
    runner.sessions = Script("consult", Turn(None, "timeout", {}, 0, False))
    runner.run()
    assert workers == [None] and len(runner.sessions.calls) == 2
    assert runner.state["limits"] == dict(limits.initial(), decisions=15, consults=1)


def test_spent_grill_is_not_offered_and_requires_a_valid_new_selection(runner, monkeypatch):
    workers = failed(monkeypatch, runner)
    runner.state["limits"] = dict(limits.initial(), grills=1)
    runner.sessions = Script("consult", DESIGN, "grill", "implement")
    runner.run()
    assert '"grill"' not in runner.sessions.calls[2][1]
    assert runner.state["limits"] == dict(limits.initial(), decisions=3, consults=1, grills=1, corrected=True)
    assert json.loads(workers[0])["design"] == DESIGN["design"]


@pytest.mark.parametrize("critics", [0, 1, 2])
def test_deadline_after_grill_selection_requires_attention(runner, monkeypatch, critics):
    workers = failed(monkeypatch, runner)
    runner.state["agent_roles"][providers.SECOND] = "codex"
    runner.sessions = Script("consult", DESIGN, DESIGN, "grill", YES, YES)
    monkeypatch.setattr(budget, "left", lambda: 0 if len(runner.sessions.calls) >= 4 + critics else None)
    runner.run()
    assert not workers and runner.state["status"] == "escalated"
    assert len(runner.sessions.calls) == 4 + critics and runner.state["limits"]["grills"] == 1
    assert runner.state["review_unavailable"] and not runner.state.get("out_of_time")


@pytest.mark.parametrize("action", ["revise", "retry_review"])
def test_gate_recovers_from_rejected_grill_without_refund(runner, monkeypatch, action):
    finding = dict(n=1, kind="correctness", text="issue", reviewer="claude")
    rounds = iter([dict(concerns=[finding]), dict(concerns=[])])
    monkeypatch.setattr(nodes, "review", lambda s: nodes._round(runner.head, next(rounds), [], []))
    items = dict(items=[dict(n=1, action="accepted", reason="valid", duplicate_of=None)])
    runner.sessions = Script("review", items, "consult", DESIGN, "grill", YES | dict(verdict="reject"), "finish")
    runner.run()
    assert runner.step == "human_gate" and runner.state["review_unavailable"]
    monkeypatch.setattr(nodes, "fix", lambda s: dict(attempts=1, attempt_result="no_changes", answers={}))
    runner.run(decision=dict(action=action))
    assert runner.step == "human_gate" and not runner.state["review_unavailable"]
    assert not runner.state["coordination"].get("grilling")
    assert runner.state["limits"]["grills"] == 1 and runner.state["limits"]["decisions"] == 5


def test_rejected_grill_stops_worker(runner, monkeypatch):
    workers = failed(monkeypatch, runner)
    runner.sessions = Script("consult", DESIGN, "grill", YES | dict(verdict="reject"))
    runner.run()
    assert not workers and runner.state["status"] == "escalated"


def test_interrupted_critique_cannot_replay_or_dispatch(runner, monkeypatch):
    workers = failed(monkeypatch, runner)
    runner.sessions = Script("consult", DESIGN, "grill", KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        runner.run()
    saved = Runner.load(runner.db, "t", sessions=Script())
    assert saved.state["limits"] == dict(limits.initial(), decisions=2, consults=1, grills=1)
    saved.run()
    assert not workers and saved.state["status"] == "escalated" and not saved.sessions.calls


def test_malformed_nested_selection_does_not_repeat_panel(runner, monkeypatch):
    workers = failed(monkeypatch, runner)
    runner.sessions = Script("consult", DESIGN, "finish", "implement")
    runner.run()
    assert json.loads(workers[0])["design"] == DESIGN["design"]
    assert runner.state["limits"] == dict(limits.initial(), decisions=3, consults=1, corrected=True)


def test_job_time_is_recomputed_between_calls(runner, monkeypatch):
    workers = failed(monkeypatch, runner)
    left = budget.PUBLISH + budget.REVIEW + budget.MIN_ATTEMPT + budget.VERIFY + agents.MESSAGE_TIMEOUT + 7
    monkeypatch.setattr(budget, "left", lambda: left)

    def consume():
        nonlocal left
        left -= 7
        return "consult"

    runner.sessions = Script(consume)
    runner.run()
    assert runner.sessions.calls[0][2] == 7
    assert runner.state["out_of_time"] and runner.state["status"] == "paused" and not workers


def test_deadline_before_required_review_still_pauses(runner, monkeypatch):
    runner.state["auto_gate"] = True
    runner.sessions = Script()
    monkeypatch.setattr(budget, "left", lambda: budget.PUBLISH)
    runner.run()
    assert runner.state["out_of_time"] and runner.state["status"] == "paused"
    assert not runner.sessions.calls


def reviewed(runner, monkeypatch, kind, result, answer="changed"):
    runner.state["auto_gate"] = True
    finding = dict(n=1, kind=kind, text="issue", reviewer="claude")
    review = dict(reviews=[dict(role="required", reviewer="codex")], concerns=[finding])
    monkeypatch.setattr(nodes, "review", lambda s: nodes._round(runner.head, review, [], []))

    def fix(s):
        s["_reserve"](1, 0)
        return dict(attempts=1, charged_attempts=1, attempt_result="committed",
                    timeline=[{"origin": {"commit": "b"}}], answers={"1": dict(status="fixed", text=answer)})

    monkeypatch.setattr(nodes, "fix", fix)
    items = dict(items=[dict(n=1, action="accepted", reason="valid", duplicate_of=None)])
    runner.sessions = Script("review", items, "revise", result, "finish")


@pytest.mark.parametrize("kind,confirmed,held", [("compatibility", True, False), ("correctness", False, True),
                                                 ("other", False, False), ("tests", False, False)])
def test_one_recheck_after_clean_verify(runner, monkeypatch, kind, confirmed, held):
    reviewed(runner, monkeypatch, kind, dict(items=[dict(n=1, confirmed=confirmed, reason="checked")]))
    runner.run()
    assert runner.state["status"] == ("held" if held else "ready")
    assert runner.state["limits"] == dict(limits.initial(), spent=True, decisions=4, hold=held)
    assert runner.sessions.sessions[1:4] == [("codex", Dispositions), ("codex", Choice), ("codex", Checks)]
    if kind == "compatibility":
        runner.state["limits"]["decisions"] += 1
        runtime.reconcile_hold(runner.state, "b")
        assert not nodes.held_reason(runner.state)
        runner.state["answers"]["1"]["text"] = "different"
        runtime.reconcile_hold(runner.state, "b")
        assert nodes.held_reason(runner.state)


@pytest.mark.parametrize("length,held", [(agents.MAX_ANSWER_CHARS, True), (agents.MAX_ANSWER_CHARS - 1, False)])
def test_answer_clipping_boundary_before_recheck(runner, monkeypatch, length, held):
    result = dict(items=[dict(n=1, confirmed=True, reason="checked")])
    reviewed(runner, monkeypatch, "correctness", "finish" if held else result, answer="x" * length)
    runner.run()
    assert runner.state["status"] == ("held" if held else "ready")
    assert runner.state["limits"]["spent"] is not held
    assert sum(schema is Checks for schema, _, _ in runner.sessions.calls) == (0 if held else 1)


def test_interrupted_recheck_reservation_prevents_redispatch(runner, monkeypatch):
    reviewed(runner, monkeypatch, "correctness", KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        runner.run()
    saved = Runner.load(runner.db, "t", sessions=Script("finish"))
    assert saved.state["limits"]["spent"] and saved.state["limits"]["hold"]
    saved.run()
    assert saved.state["status"] == "held" and len(saved.sessions.calls) == 1


@pytest.mark.parametrize("auto", [False, True])
def test_publish_reserve_does_not_pause_a_completed_review(runner, monkeypatch, auto):
    runner.state["auto_gate"] = auto
    runner.sessions = Script("review")
    monkeypatch.setattr(budget, "left", lambda: budget.PUBLISH if runner.state.get("review") else None)
    runner.run()
    assert not runner.state.get("out_of_time")
    assert (runner.state["status"] == "ready" if auto else runner.step == "human_gate")


def test_recheck_timeout_at_publish_reserve_keeps_the_draft(runner, monkeypatch):
    reviewed(runner, monkeypatch, "correctness", Turn(None, "timeout", {}, 0, False))
    monkeypatch.setattr(budget, "left", lambda: budget.PUBLISH if len(runner.sessions.calls) == 4 else None)
    runner.run()
    assert runner.state["status"] == "held" and not runner.state.get("out_of_time")
    assert runner.state["limits"]["spent"] and runner.state["limits"]["hold"]


def test_compute_cannot_attest_to_its_own_confirmation(runner, monkeypatch):
    reviewed(runner, monkeypatch, "correctness", "finish")
    runner.state["intent_file"] = "compute"
    runner.run()
    assert "confirmation" not in runner.state["coordination"] and not runner.state["limits"]["spent"]
    assert all(schema is not Checks for _, schema in runner.sessions.sessions)
    assert runner.state["status"] == "held"


def test_stale_review_diff_never_uses_the_correction(runner, monkeypatch):
    reviewed(runner, monkeypatch, "correctness", None)
    diffs = iter(["original", "original", "changed"])
    monkeypatch.setattr(runtime, "sh_stdout", lambda *a, **k: next(diffs))
    with pytest.raises(SetupError, match="Stale review"):
        runner.run()
    assert not runner.state["limits"]["corrected"] and runner.state["limits"]["decisions"] == 2


@pytest.mark.parametrize("error", [OSError("private"), Turn(None, agents.USAGE_LIMIT, {}, 0, False), dict(items=[])])
def test_failed_recheck_never_reopens_worker(runner, monkeypatch, error):
    reviewed(runner, monkeypatch, "compatibility", error)
    runner.run()
    assert runner.state["status"] == "held" and runner.state["attempts"] == 1
    assert runner.state["limits"]["spent"] and "private" not in str(runner.state)
