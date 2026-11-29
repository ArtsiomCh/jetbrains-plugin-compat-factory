"""Edge routing. Pure functions of state, so the control flow is testable without LangGraph."""
from __future__ import annotations

from .repo_ops import goal_texts, has_blocking

DEFAULT_MAX_FIX_ATTEMPTS = 3


def _attempts_left(state) -> bool:
    # A coder at its usage limit would fail every attempt the same way: the run ships what it has.
    return (not state.get("agent_unavailable")
            and state.get("attempts", 0) < state.get("max_fix_attempts", DEFAULT_MAX_FIX_ATTEMPTS))


def after_fix(state) -> str:
    """The coder at its usage limit with nothing worth a PR (nodes._work_to_ship): no verify, no draft."""
    if state.get("agent_unavailable") and not state.get("work_to_ship"):
        return "agent_unavailable"
    return "verify"


def after_detect(state) -> str:
    return "done" if state.get("status") == "already_handled" else "prepare_worktree"


def _after_clean_cleanup_verify(state) -> str:
    """--also-fix: keep fixing only while each attempt removes usages and some left have no reason
    from the coder; ship only real progress. Zero left isn't required: a replacement may be missing
    in the oldest supported build."""
    baseline, count, prev = state.get("goal_baseline", 0), state.get("goal_count", 0), state.get("goal_prev")
    # Usages the coder explained leaving stay as they are in another attempt, which then only uses
    # up one the review could need (TerminaLinker PR 1 CI replay, 2026-11-25: attempt 2 changed nothing).
    reasons = state.get("leftover_reasons") or {}
    left = goal_texts(state.get("problems", []), state.get("also_fix", []))
    explained = bool(left) and all(reasons.get(t) for t in left)
    if count and not explained and _attempts_left(state) and (prev is None or count < prev):
        return "fix"
    return "review" if count < baseline else "cleanup_done"


def after_verify(state) -> str:
    problems = state.get("problems", [])
    if state.get("build_ok") and not has_blocking(problems):
        if state.get("also_fix"):
            return _after_clean_cleanup_verify(state)
        return "review" if state.get("has_changes", True) else "no_changes"
    # The verifier config doesn't cover the target: that's the maintainer's setup, not the agent's to
    # change, so don't spend fix attempts on it.
    unverified = any(p["kind"] == "unverified" for p in problems)
    if not unverified and _attempts_left(state):
        return "fix"
    return "escalate"


def after_review(state) -> str:
    if state.get("review_unavailable"):
        # Never fix: nothing would check the result. The maintainer can retry_review at the gate.
        return "escalate" if state.get("auto_gate") else "human_gate"
    review = state.get("review") or {}
    if review.get("verdict") == "request_changes" and _attempts_left(state):
        return "fix"
    if state.get("auto_gate"):
        # No interactive gate: merging the PR is the maintainer's gate.
        return "open_pr" if review.get("verdict") == "approve" else "escalate"
    return "human_gate"


def after_gate(state) -> str:
    action = (state.get("decision") or {}).get("action", "reject")
    return {"approve": "open_pr", "revise": "fix", "retry_review": "review"}.get(action, "done")
