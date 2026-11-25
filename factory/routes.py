"""Edge routing. Pure functions of state, so the control flow is testable without LangGraph."""
from __future__ import annotations

from .repo_ops import goal_texts, has_blocking

DEFAULT_MAX_FIX_ATTEMPTS = 3


def _attempts_left(state) -> bool:
    return state.get("attempts", 0) < state.get("max_fix_attempts", DEFAULT_MAX_FIX_ATTEMPTS)


def _codex_phase(state) -> bool:
    """After the PR is open, verify/fix/review re-run on the Codex fixes and end in the reply."""
    return state.get("phase") == "codex_review"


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
        if _codex_phase(state):  # goal usages are checked in reply_codex_review, not fixed here
            return "review"
        if state.get("also_fix"):
            return _after_clean_cleanup_verify(state)
        return "review" if state.get("has_changes", True) else "no_changes"
    # The verifier config doesn't cover the target: the agent can't fix that (guards keep it out of
    # verifier settings), so don't spend fix attempts on it.
    unverified = any(p["kind"] == "unverified" for p in problems)
    if not unverified and _attempts_left(state):
        return "fix"
    return "reply_codex_review" if _codex_phase(state) else "escalate"


def after_review(state) -> str:
    review = state.get("review") or {}
    if review.get("verdict") == "request_changes" and _attempts_left(state):
        return "fix"
    if _codex_phase(state):
        return "reply_codex_review"
    if state.get("auto_gate"):
        # No interactive gate: merging the PR is the maintainer's gate.
        return "open_pr" if review.get("verdict") == "approve" else "escalate"
    return "human_gate"


def after_gate(state) -> str:
    action = (state.get("decision") or {}).get("action", "reject")
    return {"approve": "open_pr", "revise": "fix"}.get(action, "done")


def after_open_pr(state) -> str:
    return "wait_codex_review" if state.get("codex_review_wait", 0) > 0 else "done"


def after_wait_codex(state) -> str:
    return "address_codex_review" if state.get("codex_findings") else "done"


def after_address_codex(state) -> str:
    return "verify" if state.get("codex_changed") else "reply_codex_review"
