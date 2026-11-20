"""Edge routing. Pure functions of state, so the control flow is testable without LangGraph."""
from __future__ import annotations

from .repo_ops import has_blocking

DEFAULT_MAX_FIX_ATTEMPTS = 3


def _attempts_left(state) -> bool:
    return state.get("attempts", 0) < state.get("max_fix_attempts", DEFAULT_MAX_FIX_ATTEMPTS)


def after_detect(state) -> str:
    return "done" if state.get("status") == "already_handled" else "prepare_worktree"


def after_verify(state) -> str:
    if state.get("build_ok") and not has_blocking(state.get("problems", [])):
        return "review" if state.get("has_changes", True) else "no_changes"
    return "fix" if _attempts_left(state) else "escalate"


def after_review(state) -> str:
    review = state.get("review") or {}
    if review.get("verdict") == "request_changes" and _attempts_left(state):
        return "fix"
    if state.get("auto_gate"):
        # No interactive gate: the PR is opened as a draft and its review is the gate.
        return "open_pr" if review.get("verdict") == "approve" else "escalate"
    return "human_gate"


def after_gate(state) -> str:
    action = (state.get("decision") or {}).get("action", "reject")
    return {"approve": "open_pr", "revise": "fix"}.get(action, "done")
