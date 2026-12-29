"""Offline coordinator boundary. Nothing here calls a node or advances the runner."""
from __future__ import annotations

import json
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from typing import Literal, Self

from pydantic import BaseModel, model_validator

from .. import routes
from ..repo_ops import has_blocking
from ..state import FactoryState
from .sessions import Session

Action = Literal["inspect", "consult", "grill", "implement", "review", "revise", "finish", "escalate"]
ESCALATION_REASONS = ("insufficient_evidence", "conflicting_advice", "unsafe_change", "needs_human_judgment")


class Decision(BaseModel, extra="forbid", strict=True, frozen=True, revalidate_instances="always"):
    action: Action
    reason: str
    view: Literal["", "verification", "review"]

    @model_validator(mode="after")
    def validate_fields(self) -> Self:
        # Keep length and conditional constraints out of the providers' schema subset.
        if len(self.reason) > 500 or not self.reason.strip():
            raise ValueError("invalid reason")
        if self.action == "escalate" and self.reason not in ESCALATION_REASONS:
            raise ValueError("invalid escalation reason")
        if (self.action == "inspect") != bool(self.view):
            raise ValueError("only inspect requires a view")
        return self


@dataclass(frozen=True)
class Boundary:
    completed: Literal["verify", "review"]
    head: str
    state: FactoryState


@dataclass(frozen=True)
class Intent:
    action: Literal["inspect", "implement", "review", "revise", "finish", "escalate"]
    evidence: str = ""


def _eligible(at: Boundary) -> tuple[Action, ...]:
    state = at.state
    if (state.get("verify_only") or state.get("out_of_time") or not at.head
            or state.get("verified_sha") != at.head or "build_ok" not in state or "problems" not in state):
        return ()
    if at.completed == "verify":
        route = routes.after_verify(state)
    elif at.completed == "review":
        route = routes.after_review(state)
    else:
        return ()

    choices: tuple[Action, ...] = ("inspect", "escalate")
    if route == "fix":
        return (*choices, "revise" if routes.owes_answer(state) else "implement")
    if state["build_ok"] is not True or has_blocking(state["problems"]) or state.get("review_unavailable"):
        return ()
    if route == "review":
        return (*choices, "review")
    if route in ("human_gate", "open_pr") and (routes.round_done(state) or state.get("revised")):
        return (*choices, "finish")
    return ()


def _view(state: FactoryState, view: str) -> str:
    # No free text, filenames, arbitrary keys or raw reports cross the boundary.
    if view == "verification":
        problems = state["problems"]
        return json.dumps({"problems": len(problems), "blocking": has_blocking(problems),
                           "guards": sum(p["kind"] == "guard" for p in problems)})
    if view == "review":
        concerns = (state.get("review") or {}).get("concerns") or []
        return json.dumps({"completed": routes.round_done(state), "unavailable": bool(state.get("review_unavailable")),
                           "concerns": len(concerns), "owes_answer": routes.owes_answer(state)})
    raise ValueError("unknown view")


def authorize(at: Boundary, decision: Decision, *, record: Callable[[str], None] | None = None) -> Intent:
    """Finish yields to the existing gate. Escalate requests attention only."""
    decision = Decision.model_validate(decision)
    if decision.action in ("consult", "grill"):
        raise ValueError("consultation unavailable")
    if decision.action not in _eligible(at):
        raise ValueError("unavailable decision")
    if record:
        detail = decision.reason if decision.action == "escalate" else decision.view
        record(f"{decision.action} {detail}".rstrip())
    if decision.action == "inspect":
        return Intent("inspect", _view(at.state, decision.view))
    return Intent(decision.action)


def _choose(session, checked_boundary: Callable[[], Boundary], before: Boundary,
            choices: tuple[Action, ...], timeout: int, context: str = "") -> Decision:
    if not choices:
        raise ValueError("no decision at this boundary")
    summary = json.dumps({"after": before.completed, "allowed": choices,
                          "build_ok": before.state["build_ok"] is True,
                          "blocking": has_blocking(before.state["problems"])})
    if before.state.get("exception"):
        summary += " Investigate a runtime exception even when baseline verification is clean."
    # Session.turn prepends compact_state only on a fresh start. Resumes need current facts too.
    turn = session.turn("Choose one allowed action. For escalate, set reason to exactly one of "
                        + ", ".join(ESCALATION_REASONS) + ". Otherwise give a short reason (1-500 characters). "
                        "Use a verification or review view for inspect, otherwise an empty string. "
                        "Current facts: " + summary + context,
                        compact_state="You advise the compatibility runner. Never use tools.", timeout=timeout)
    after = checked_boundary()
    if before != after:
        raise ValueError("stale decision")
    if turn.error or turn.answer is None:
        raise ValueError("failed decision turn")
    return turn.answer


def decide(session: Session[Decision], checked_boundary: Callable[[], Boundary], *, timeout: int) -> Intent:
    """The trusted reader checks checkout identity, branch, base, HEAD and cleanliness or raises."""
    before = deepcopy(checked_boundary())
    return authorize(before, _choose(session, checked_boundary, before, _eligible(before), timeout))
