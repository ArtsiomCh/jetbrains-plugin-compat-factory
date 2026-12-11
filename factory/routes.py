"""Edge routing. Pure functions of state, so the control flow is testable without LangGraph."""
from __future__ import annotations

from .repo_ops import goal_texts, has_blocking, reason_for

# 3 ran out on a deprecated cleanup with real concerns left (2026-11-29); the job's
# time guard (budget.py) keeps 5 within its 6 hours by pausing what doesn't fit.
DEFAULT_MAX_FIX_ATTEMPTS = 5


STALL_REVIEWS = 3


def stalled(state) -> str:
    """The reviews stopped converging: the last two re-reviews raised no fewer concerns than the review
    before each. A cleanup's reviews (2026-11-28..30) raised 3, 3, 3, 4 as the coder rewrote the same
    searcher each round, mostly new concerns each time, and used all 5 attempts and as many Astra reviews.
    Counts, not concern identity: a reviewer rewords what it repeats. Returns the counts for the
    maintainer ("3, 3, 3"), "" while the reviews converge."""
    counts = state.get("concern_counts") or []
    last = counts[-STALL_REVIEWS:]
    if len(last) == STALL_REVIEWS and all(b >= a for a, b in zip(last, last[1:])):
        return ", ".join(map(str, last))
    return ""


def _within_budget(state) -> bool:
    return state.get("attempts", 0) < state.get("max_fix_attempts", DEFAULT_MAX_FIX_ATTEMPTS)


def attempts_left(state) -> bool:
    # A coder at its usage limit would fail every attempt the same way: the run ships what it has.
    return not state.get("agent_unavailable") and not state.get("out_of_time") and _within_budget(state)


def _time_up(state) -> str | None:
    """The job's time ran out before a phase (budget.py): park the work for the next run, or end
    when there is none. Before the other checks: no phase may start."""
    if not state.get("out_of_time"):
        return None
    # Attempts spent on a branch with any commit (even just the bump) pause too: starting over each night
    # would repeat a build too hard for one job forever, at the maintainer's quota.
    spent = state.get("attempts", 0) and state.get("has_changes")
    if state.get("auto_gate") and (state.get("work_to_ship") or spent):
        return "pause"
    return _ends(state, "out_of_time")


def _can_pause(state) -> bool:
    """CI only (an interactive run has a human at the gate), and only for a usage limit, which resets:
    a reviewer that couldn't run, or a coder with attempts left for the resumed run."""
    if not state.get("auto_gate"):
        return False
    if state.get("review_unavailable"):
        return bool(state.get("reviewer_limit"))
    return bool(state.get("coder_limit")) and _within_budget(state)


def _ends(state, node: str) -> str:
    """A resumed run that would end without a PR (its draft exists) hands the draft over instead, so no
    labelled draft is left behind."""
    return "hand_over" if state.get("resume") else node


def after_detect(state) -> str:
    if state.get("status") == "already_handled":
        return "done"
    return "hand_over" if state.get("hand_over") else "prepare_worktree"


def after_prepare(state) -> str:
    """A resumed PR whose head someone else pushed, or whose base doesn't merge."""
    return "hand_over" if state.get("hand_over") else "bump_versions"


def after_fix(state) -> str:
    """The coder at its usage limit with nothing worth a PR (nodes._work_to_ship): no verify, no draft."""
    if stop := _time_up(state):
        return stop
    if state.get("agent_unavailable") and not state.get("work_to_ship"):
        return _ends(state, "agent_unavailable")
    return "verify"


def _after_clean_cleanup_verify(state) -> str:
    """--also-fix: keep fixing only while each attempt removes usages and some left have no reason
    from the coder; ship only real progress. Zero left isn't required: a replacement may be missing
    in the oldest supported build."""
    baseline, count, prev = state.get("goal_baseline", 0), state.get("goal_count", 0), state.get("goal_prev")
    # Usages the coder explained leaving stay as they are in another attempt, which then only uses
    # up one the review could need (a CI replay, 2026-11-25: attempt 2 changed nothing).
    reasons = state.get("leftover_reasons") or {}
    left = goal_texts(state.get("problems", []), state.get("also_fix", []))
    explained = bool(left) and all(reason_for(reasons, t) for t in left)
    if count and not explained and attempts_left(state) and (prev is None or count < prev):
        return "fix"
    if count < baseline:
        return "review"
    return "pause" if _can_pause(state) else _ends(state, "cleanup_done")


def after_verify(state) -> str:
    if stop := _time_up(state):
        return stop
    problems = state.get("problems", [])
    if state.get("build_ok") and not has_blocking(problems):
        if state.get("also_fix"):
            return _after_clean_cleanup_verify(state)
        return "review" if state.get("has_changes", True) else _ends(state, "no_changes")
    # The verifier config doesn't cover the target: that's the maintainer's setup, not the agent's to
    # change, so don't spend fix attempts on it.
    if any(p["kind"] == "unverified" for p in problems):
        return "escalate"
    if attempts_left(state):
        return "fix"
    return "pause" if _can_pause(state) else "escalate"


def after_review(state) -> str:
    if stop := _time_up(state):
        return stop
    if state.get("review_unavailable"):
        # Never fix: nothing would check the result. The maintainer can retry_review at the gate.
        if not state.get("auto_gate"):
            return "human_gate"
        return "pause" if _can_pause(state) else "escalate"
    review = state.get("review") or {}
    # A stalled loop goes to the maintainer like spent attempts: more rounds only buy new concerns.
    if review.get("verdict") == "request_changes" and attempts_left(state) and not stalled(state):
        return "fix"
    if state.get("auto_gate"):
        # No interactive gate: merging the PR is the maintainer's gate.
        if review.get("verdict") == "approve":
            return "open_pr"
        return "pause" if _can_pause(state) else "escalate"
    return "human_gate"


def after_gate(state) -> str:
    action = (state.get("decision") or {}).get("action", "reject")
    return {"approve": "open_pr", "revise": "fix", "retry_review": "review"}.get(action, "done")


def after_open_pr(state) -> str:
    """A local ready PR the guards refused goes back to the maintainer (nodes._publish)."""
    return "human_gate" if state.get("status") == "publish_refused" else "end"
