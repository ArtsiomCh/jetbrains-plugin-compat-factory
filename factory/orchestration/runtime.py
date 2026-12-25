"""Runner coordination for normal starts and resumes, with isolated sessions supplied by the CLI."""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import asdict

from .. import agents, budget, limits, nodes, routes
from ..repo_ops import SetupError, branch_guards, sh_stdout
from .consultation import Choice, coordinate_fix
from .decisions import Boundary, Decision, _choose, _eligible, authorize
from .review import Dispositions, Evidence, ReviewRound, StaleReview, confirmation_id, fingerprint, round_id
from .sessions import Session


class Stop(Exception):
    """A bounded exit, never a provider's raw diagnostic."""


class Deadline(Stop):
    pass


def evidence(state):
    return {k: v for k, v in state.items() if k not in ("limits", "coordination", "history", "timeline")}


def holding(state):
    return any(c["kind"] in routes.HOLDING_KINDS for c in (state.get("review") or {}).get("concerns", []))


def reconcile_hold(state, head):
    if "limits" not in state or not state.get("auto_gate"):
        return
    local = state.get("coordination", {})
    counts = state["limits"]
    if holding(state) or local.get("confirmation"):
        valid = (not state.get("intent_file") and not local.get("inherited_hold") and counts["spent"]
                 and state.get("review_trusted") is True and local.get("round") == round_id(state)
                 and local.get("confirmation") == confirmation_id(state, head))
        counts["hold"] = not valid


def schedule(runner, completed):
    state = runner.state
    at = Boundary(completed, runner.head, state)
    local = state.setdefault("coordination", {})
    if completed == "review" and state.get("review") and not state.get("review_unavailable"):
        local.pop("items", None)
        local.pop("confirmation", None)
        local["round"] = round_id(state)
    reconcile_hold(state, runner.head)
    if _eligible(at):
        local["completed"] = completed
        runner.step = "coordinate"


class Runtime:
    def __init__(self, runner):
        self.runner = runner
        self.state = runner.state
        self.counts = self.state["limits"]
        self.local = self.state["coordination"]
        self.completed = self.local["completed"]
        self.at = deepcopy(self.read())
        self.route = (routes.after_review if self.completed == "review" else routes.after_verify)(self.state)
        self.reserve = budget.PUBLISH
        if self.route == "review":
            self.reserve += budget.REVIEW
        if self.route == "fix":
            self.reserve += budget.MIN_ATTEMPT + agents.MESSAGE_TIMEOUT + budget.VERIFY
            if not routes.round_done(self.state):
                self.reserve += budget.REVIEW
        self.advice = ""
        self.inspection = ""

    def read(self):
        self.runner.check()
        return Boundary(self.completed, self.runner.head, evidence(self.state))

    def check(self):
        if fingerprint(asdict(self.at)) != fingerprint(asdict(self.read())):
            raise SetupError("Stale orchestration evidence. Inspect the saved checkout.")

    def timeout(self):
        self.check()
        seconds = budget.cap(budget.REVIEW, self.reserve)
        if seconds <= 0:
            raise Deadline("job time")
        return seconds

    def charge(self, key):
        # Persist a requested critique even if the selection consumed the remaining time.
        if key != "grills":
            self.timeout()
        if self.counts[key] >= limits.CAPS[key] or self.counts["stalled"] >= limits.CAPS["stalled"]:
            raise Stop("limit")
        self.counts[key] += 1
        if key == "grills":
            self.local["grilling"] = True
        self.runner.save()

    def correct(self, call):
        before = self.counts["decisions"]
        try:
            return call()
        except StaleReview as e:
            raise SetupError("Stale review evidence. Inspect the saved checkout.") from e
        except ValueError:
            self.check()
            if (self.counts["decisions"] == before or self.counts["corrected"]
                    or self.counts["decisions"] >= limits.CAPS["decisions"]):
                raise Stop("invalid decision") from None
            self.counts["corrected"] = True
            self.runner.save()
            return call()

    @contextmanager
    def fresh(self, spec, schema):
        self.timeout()
        if schema in (Choice, Decision, Dispositions) and (
                self.counts["decisions"] >= limits.CAPS["decisions"]
                or self.counts["stalled"] >= limits.CAPS["stalled"]):
            raise Stop("limit")
        with self.runner.sessions(spec, schema) as provider:
            if any(provider is p for p in self.runner.used_sessions):
                raise Stop("session reused")
            self.runner.used_sessions.append(provider)
            if isinstance(provider, Session):
                provider.before_recovery = self.timeout
            try:
                yield Metered(self, provider, schema)
            finally:
                if isinstance(provider, Session):
                    provider.before_recovery = None
        self.check()

    def review_evidence(self):
        at = self.read()
        wt = self.state["worktree"]
        base = self.state["pinned_base"]
        start = base if self.completed == "review" else self.state["reviewed_sha"]
        diff = sh_stdout(["git", "diff", "--no-ext-diff", "--no-textconv", "--binary",
                          f"{start}..{at.head}"], cwd=wt)
        return Evidence(at, branch_guards(wt, base), start, diff)

    def classify(self):
        if "items" in self.local or self.local.get("round") != round_id(self.state):
            return
        with self.fresh(self.state["orchestrator"], Dispositions) as session:
            review = ReviewRound(self.review_evidence, self.fresh, session, timeout=budget.REVIEW)
            review.restore(self.local["round"])
            items = self.correct(review.classify)
            self.local["items"] = [item.model_dump() for item in items]
            self.runner.save()

    def recheck(self):
        if (not self.local.get("items") or self.counts["spent"] or not self.state.get("answers")
                or self.state.get("reviewed_sha") == self.at.head or self.state.get("revised")
                or self.local.get("round") != round_id(self.state)):
            return

        def spend():
            self.timeout()
            self.counts["spent"] = True
            self.runner.save()
            return True

        review = ReviewRound(self.review_evidence, self.fresh, None, timeout=budget.REVIEW)
        try:
            review.restore(self.local["round"], self.local["items"])
            review.recheck(spend)
            if holding(self.state) and not review.assess().held:
                self.local["confirmation"] = confirmation_id(self.state, self.at.head)
        except Deadline:
            raise
        except SetupError:
            raise
        except (ValueError, Stop, KeyError, TypeError, OSError, RuntimeError):
            self.state.setdefault("history", []).append("No fresh confirmation for the revision")
        finally:
            self.check()
            reconcile_hold(self.state, self.at.head)
            self.runner.save()

    def record(self, event):
        self.state.setdefault("history", []).append(f"Coordinator after {self.completed} ({self.route}) {event}")
        action, _, detail = event.partition(" ")
        self.trace(action, detail)

    def trace(self, action, detail):
        self.state.setdefault("timeline", []).append(dict(event="coordinator", phase=self.completed,
                                                          route=self.route, action=action, detail=detail))

    def decide(self):
        allowed = _eligible(self.at)
        worker = self.route == "fix"
        with self.fresh(self.state["orchestrator"], Choice if worker else Decision) as session:
            while True:
                if worker:
                    tasks = []
                    fresh = self.fresh if self.counts["consults"] < limits.CAPS["consults"] else None
                    intent = coordinate_fix(session, self.read, fresh=fresh, dispatch_fresh=tasks.append,
                                            consequential=False, timeout=budget.REVIEW, reserve_panel=self.charge,
                                            grill_available=self.counts["grills"] < limits.CAPS["grills"],
                                            inspection=self.inspection, correct=self.correct, record=self.record)
                    if tasks:
                        self.advice = tasks[0].advice
                    self.local.pop("grilling", None)
                else:
                    intent = self.correct(lambda: authorize(self.at, _choose(
                        session, self.read, self.at, allowed, budget.REVIEW, self.inspection), record=self.record))
                if intent.action != "inspect":
                    if intent.action == "escalate":
                        raise Stop("escalation requested")
                    return
                self.inspection = "\nInspection results: " + intent.evidence
                seen = self.local.setdefault("inspected", [])
                if intent.evidence in seen:
                    self.counts["stalled"] += 1
                else:
                    self.counts["stalled"] = 0
                    seen.append(intent.evidence)
                self.runner.save()

    def run(self):
        if self.local.get("grilling"):
            return self.attention()
        try:
            self.check()
            if not _eligible(self.at):
                raise SetupError("Ineligible saved coordination boundary.")
            token = fingerprint([self.completed, self.at.head, self.route, self.state.get("problems"),
                                 self.state.get("review"), self.state.get("answers")])
            if self.local.get("boundary") != token:
                if "boundary" in self.local:
                    self.counts["stalled"] = 0
                self.local.update(boundary=token, inspected=[], dispatched=False)
            elif self.local.pop("dispatched", False):
                self.counts["stalled"] = min(2, self.counts["stalled"] + 1)
            if not self.state.get("intent_file") and self.completed == "verify" and "finish" in _eligible(self.at):
                self.recheck()
            if self.local.get("disabled"):
                return self.route, ""
            if self.completed == "review" and routes.owes_answer(self.state):
                self.classify()
            self.decide()
            self.local["dispatched"] = self.route == "fix"
            return self.route, self.advice
        except SetupError:
            raise
        except Deadline:
            self.check()
            if self.local.get("grilling"):
                return self.attention()
            if self.route in ("open_pr", "human_gate"):
                return self.route, ""
            update = nodes._out_of_time(self.state, "before orchestration")
            self.state.setdefault("history", []).extend(update.pop("history"))
            self.state.update(update)
            return routes.after_verify(self.state), ""
        except (Stop, ValueError, OSError, RuntimeError, KeyError, TypeError) as error:
            self.check()
            if self.local.get("grilling"):
                return self.attention()
            reason = str(error) if isinstance(error, Stop) else "unavailable"
            self.local["disabled"] = True
            self.trace("fallback", reason)
            self.state.setdefault("history", []).append(f"Coordinator {reason}. Continuing on the Python route")
            return self.route, ""

    def attention(self):
        self.state["review_unavailable"] = "design critique incomplete or rejected"
        return ("escalate" if self.state.get("auto_gate") else "human_gate"), ""


class Metered:
    def __init__(self, runtime, provider, schema):
        self.runtime, self.provider, self.schema = runtime, provider, schema

    def turn(self, prompt, *, compact_state, timeout):
        rt = self.runtime
        coordinator = self.schema in (Choice, Decision, Dispositions)
        if coordinator:
            rt.charge("decisions")
        seconds = min(timeout, rt.timeout())
        try:
            turn = self.provider.turn(prompt, compact_state=compact_state, timeout=seconds)
        except (SetupError, Stop):
            raise
        except (ValueError, TypeError, OSError, RuntimeError) as e:
            if coordinator:
                raise Stop("provider failure") from e
            raise
        finally:
            rt.check()
        if turn.error and coordinator and not turn.malformed:
            reason = {agents.USAGE_LIMIT: "usage limit", "timeout": "timeout"}.get(turn.error, "provider failure")
            raise Stop(reason)
        return turn
